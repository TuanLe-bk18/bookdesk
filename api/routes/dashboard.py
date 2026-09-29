"""
Cost Dashboard API Routes.

Exposes cost analytics and provider statistics via REST endpoints.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, UploadFile, File, Form
from typing import Optional
import io
import math
import re
from pathlib import Path

try:
    import pymupdf
except ImportError:
    pymupdf = None

try:
    import docx
except ImportError:
    docx = None

from config.logging_config import get_logger
logger = get_logger(__name__)

from api.services.provider_stats import ProviderStatsTracker
from api.services.cost_dashboard import CostDashboard

router = APIRouter(prefix="/api/dashboard", tags=["Cost Dashboard"])

# Module-level tracker (shared with the rest of the app)
_tracker: Optional[ProviderStatsTracker] = None
_dashboard: Optional[CostDashboard] = None
_repo: Optional[Any] = None


def get_dashboard() -> CostDashboard:
    """Get or create the cost dashboard singleton."""
    global _tracker, _dashboard, _repo
    if _dashboard is None:
        _tracker = ProviderStatsTracker(persist_path="data/provider_stats.json")
        if _repo is None:
            try:
                from api.job_repository import get_job_repository
                _repo = get_job_repository()
            except Exception as e:
                logger.warning(f"Could not load JobRepository: {e}")
        _dashboard = CostDashboard(_tracker, repo=_repo)
    elif _tracker:
        _tracker._load()
    return _dashboard


def set_tracker(tracker: ProviderStatsTracker, repo: Optional[Any] = None) -> None:
    """Set the tracker instance (for app startup wiring)."""
    global _tracker, _dashboard, _repo
    _tracker = tracker
    if repo is not None:
        _repo = repo
    _dashboard = CostDashboard(tracker, repo=_repo)


def set_dashboard(dashboard: CostDashboard) -> None:
    """Explicitly set dashboard instance (useful for testing)."""
    global _dashboard
    _dashboard = dashboard


@router.get("/cost-by-file")
async def get_cost_by_file(
    limit: int = Query(default=50, ge=1, le=500),
    user_id: Optional[str] = Query(default=None),
):
    """Get cost, token, and model breakdown per translated file/job."""
    dashboard = get_dashboard()
    return dashboard.get_cost_by_file(limit=limit, user_id=user_id)


@router.get("/cost-by-model")
async def get_cost_by_model(
    user_id: Optional[str] = Query(default=None),
):
    """Get aggregated cost and token breakdown by model and thinking level."""
    dashboard = get_dashboard()
    return dashboard.get_cost_by_model(user_id=user_id)


@router.get("/overview")
async def get_overview():
    """Get cost overview summary."""
    dashboard = get_dashboard()
    return dashboard.get_overview().to_dict()


@router.get("/providers")
async def get_provider_breakdown():
    """Get per-provider cost breakdown."""
    dashboard = get_dashboard()
    breakdown = dashboard.get_provider_breakdown()
    return [s.to_dict() for s in breakdown]


@router.get("/language-pairs")
async def get_language_pair_costs():
    """Get cost per language pair."""
    dashboard = get_dashboard()
    return dashboard.get_language_pair_costs()


@router.get("/estimate")
async def estimate_cost(
    pages: int = Query(default=1, ge=1, le=10000),
    language_pair: str = Query(default="*"),
    provider: Optional[str] = Query(default=None),
):
    """Estimate cost for a translation job."""
    dashboard = get_dashboard()
    estimate = dashboard.estimate_cost(
        pages=pages,
        language_pair=language_pair,
        provider=provider,
    )
    return estimate.to_dict()


@router.post("/estimate-file")
async def estimate_file(
    file: UploadFile = File(...),
    source_lang: str = Form(default="en"),
    target_lang: str = Form(default="vi"),
    thinking_level: str = Form(default="high"),
    model: str = Form(default="gemini-3.8-flash"),
):
    """Estimate translation cost, token counts, and duration for an uploaded file."""
    content = await file.read()
    filename = file.filename or "document"
    ext = Path(filename).suffix.lower()

    pages = 1
    words = 0

    if ext == ".pdf" and pymupdf:
        try:
            doc = pymupdf.open(stream=content, filetype="pdf")
            pages = max(1, len(doc))
            text = "".join(page.get_text() for page in doc)
            words = len(text.split())
        except Exception as e:
            logger.warning(f"PDF extraction error during estimate: {e}")
            words = max(1, len(content) // 6)
            pages = max(1, math.ceil(words / 300))
    elif ext in [".docx", ".doc"] and docx:
        try:
            doc = docx.Document(io.BytesIO(content))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            text = "\n".join(paragraphs)
            words = len(text.split())
            pages = max(1, math.ceil(words / 300))
        except Exception as e:
            logger.warning(f"DOCX extraction error during estimate: {e}")
            words = max(1, len(content) // 6)
            pages = max(1, math.ceil(words / 300))
    elif ext in [".txt", ".md", ".markdown", ".html", ".htm", ".json"]:
        try:
            text = content.decode("utf-8", errors="ignore")
            words = len(text.split())
            pages = max(1, math.ceil(words / 300))
        except Exception:
            words = max(1, len(content) // 6)
            pages = max(1, math.ceil(words / 300))
    elif ext == ".epub":
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                text_parts = []
                for name in zf.namelist():
                    if name.endswith((".html", ".xhtml", ".htm")):
                        raw = zf.read(name).decode("utf-8", errors="ignore")
                        clean = re.sub(r"<[^>]+>", " ", raw)
                        text_parts.append(clean)
                text = " ".join(text_parts)
                words = len(text.split())
                pages = max(1, math.ceil(words / 300))
        except Exception:
            words = max(1, len(content) // 6)
            pages = max(1, math.ceil(words / 300))
    else:
        words = max(1, len(content) // 6)
        pages = max(1, math.ceil(words / 300))

    words = max(1, words)
    pages = max(1, pages)
    chunks = max(1, math.ceil(words / 900))

    # Auxiliary pipeline calls factor: accounts for Document DNA extraction,
    # Terminology ledger extraction, Quality Verification checks, and ~10% retries.
    aux_factor = 1.22

    # Input tokens: source words * 1.3 + prompt context per chunk
    # (system instructions, terminology ledger, rolling context window of 3 chunks ~ 4,500 tokens/chunk)
    input_tokens = int((words * 1.3 + (chunks * 4500)) * aux_factor)

    # Output tokens: ~1.5x expansion for Vietnamese target
    output_tokens = int(words * 1.5 * aux_factor)

    # Thinking tokens based on reasoning depth (Gemini 3.8 Flash Thinking: High)
    if thinking_level == "high":
        thinking_tokens = int(chunks * 20000 * aux_factor)
    elif thinking_level == "low":
        thinking_tokens = int(chunks * 3000 * aux_factor)
    else:
        thinking_tokens = 0

    billed_output_tokens = thinking_tokens + output_tokens
    total_tokens = input_tokens + billed_output_tokens

    from ai_providers.cost_accounting import price_usage, exchange_rate
    # Per-request tier selection: a book spans many requests, not one long prompt.
    quote = price_usage(model, input_tokens / max(1, chunks), billed_output_tokens / max(1, chunks))
    cost_usd = quote["cost_usd"] * max(1, chunks)
    snapshot = quote["pricing_snapshot"]
    factor = 1 - snapshot["model_discount_fraction"]
    input_rate, output_rate = snapshot["input_per_million"] * factor, snapshot["output_per_million"] * factor
    exchange_rate_value, rate_source = exchange_rate()
    cost_vnd = int(round(cost_usd * exchange_rate_value))

    estimated_calls = max(1, int(chunks * aux_factor))
    estimated_seconds = max(10, int(math.ceil(chunks / 5) * 18))
    estimated_minutes = round(estimated_seconds / 60, 1)

    return {
        "filename": filename,
        "file_size_bytes": len(content),
        "pages": pages,
        "words": words,
        "chunks": chunks,
        "estimated_calls": estimated_calls,
        "input_tokens": input_tokens,
        "thinking_tokens": thinking_tokens,
        "output_tokens": output_tokens,
        "billed_output_tokens": billed_output_tokens,
        "total_tokens": total_tokens,
        "model": model,
        "provider": "gemini-3.8-flash (Vertex AI)",
        "thinking_level": thinking_level,
        "input_rate_per_1m": input_rate,
        "output_rate_per_1m": output_rate,
        "cost_usd": cost_usd,
        "pricing_unknown": quote["pricing_unknown"],
        "cost_basis": quote["cost_basis"],
        "usd_to_vnd_rate": exchange_rate_value,
        "usd_to_vnd_rate_source": rate_source,
        "cost_vnd": cost_vnd,
        "estimated_duration_seconds": estimated_seconds,
        "estimated_duration_minutes": estimated_minutes,
    }


@router.get("/cheapest")
async def get_cheapest_provider(
    language_pair: str = Query(default="*"),
):
    """Find the cheapest provider."""
    dashboard = get_dashboard()
    cheapest = dashboard.get_cheapest_provider(language_pair=language_pair)
    if not cheapest:
        return {"provider": None, "message": "No provider data available"}
    return cheapest.to_dict()


@router.get("/best-value")
async def get_best_value_provider(
    language_pair: str = Query(default="*"),
):
    """Find the best value (quality/cost ratio) provider."""
    dashboard = get_dashboard()
    best = dashboard.get_best_value_provider(language_pair=language_pair)
    if not best:
        return {"provider": None, "message": "No provider data available"}
    return best.to_dict()
