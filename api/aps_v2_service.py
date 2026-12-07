"""
APS V2 Service

Service layer connecting API to core_v2 UniversalPublisher.
"""

import asyncio
import json
import logging
import os
import uuid
import shutil
import time
from pathlib import Path
from typing import Dict, Optional, List, Any
from datetime import datetime

from api.services.eqs import ExtractionQualityScorer
from api.services.extraction_feedback import (
    ExtractionFeedbackLoop,
    ExtractionStrategy as EQSStrategy,
    FeedbackAction,
)
from api.services.provider_stats import ProviderStatsTracker, CallRecord
from api.services.provider_router import ProviderRouter, RoutingMode
from api.services.consistency_checker import ConsistencyChecker
from api.services.layout_analyzer import LayoutAnalyzer
from api.services.editorial_import import EditorialImportError, validate_editorial_revision
from api.coordination import JobCoordinator
from core_v2.aio_utils import run_blocking
from api.services.epub_renderer import EpubRenderer, is_available as epub_available

from .job_repository import get_job_repository, JobRepository

from core_v2 import (
    UniversalPublisher,
    PublishingJob,
    DocumentDNA,
    PROFILES,
    SemanticChunk,
)
from core_v2.publishing_profiles import get_profile, list_profiles
from core_v2.orchestrator import JobStatus as CoreJobStatus

from .aps_v2_models import (
    JobStatusV2,
    JobResponseV2,
    DocumentDNAResponse,
    PublishingProfileResponse,
    UsageStatsResponse,
)

# Import unified client for auto-fallback
from ai_providers.unified_client import (
    UnifiedLLMClient,
    get_unified_client,
    validate_providers_before_job,
    AllProvidersUnavailableError,
    ProviderStatus,
)

logger = logging.getLogger(__name__)


class LLMClientAdapter:
    """
    Adapter that delegates to UnifiedLLMClient for auto-fallback support.

    core_v2 expects an llm_client with async chat() method.
    This adapter provides that interface while using the unified
    fallback logic from ai_providers.unified_client.
    """

    def __init__(
        self,
        provider: str = "openai",
        api_key: Optional[str] = None,
        thinking_level: Optional[str] = None,
        model: Optional[str] = None,
        fallback_approval_callback: Optional[Any] = None,
        quota_wait_callback: Optional[Any] = None,
        usage_callback: Optional[Any] = None,
    ):
        from contextvars import ContextVar
        self._response_model = ContextVar("bookdesk_response_model", default=None)
        self._unified_client = UnifiedLLMClient(
            preferred_provider=provider,
            api_key=api_key,
            thinking_level=thinking_level,
            model=model,
            fallback_approval_callback=fallback_approval_callback,
            quota_wait_callback=quota_wait_callback,
            usage_callback=usage_callback,
        )

    def translation_cache_identity(self):
        client = self._unified_client
        provider = client._current_provider or client.preferred_provider
        return provider, self._response_model.get() or client.PROVIDER_CONFIG[provider]["text_model"]

    def translation_cache_settings(self):
        result = {"thinking_level": self._unified_client.thinking_level}
        access = self._unified_client._gemini_access
        if access:
            result["access_mode"] = access.config.mode
            # Cache keys distinguish a configured fallback policy from one fixed model.
            if access.config.mode == "free":
                result["fallback_models"] = access.config.fallback_models
        return result

    async def chat(
        self,
        messages: List[Dict],
        response_format: Optional[Dict] = None,
        max_tokens: int = 65536,
        temperature: Optional[float] = None,
        cache_system: bool = False,
        **kwargs
    ) -> Any:
        """
        Send chat request to LLM with automatic fallback.
        Delegates to UnifiedLLMClient which handles all fallback logic.

        temperature/cache_system are forwarded so the translation orchestrator
        can request low-variance output and Anthropic prompt caching.
        """
        try:
            response = await self._unified_client.chat(
                messages=messages,
                max_tokens=max_tokens,
                response_format=response_format,
                temperature=temperature,
                cache_system=cache_system,
                **kwargs
            )
            if self._unified_client._gemini_access and getattr(response, "usage", None):
                self._response_model.set(response.usage.model)
            return response
        except AllProvidersUnavailableError as e:
            # Re-raise with clear message
            raise RuntimeError(str(e))

    async def validate_provider(self, provider: str) -> tuple:
        """Test if a provider's API key is valid."""
        health = await self._unified_client.validate_provider(provider)
        if health.status == ProviderStatus.AVAILABLE:
            return True, ""
        return False, f"{health.status.value}: {health.error}"

    async def auto_select_provider(self) -> str:
        """Automatically select the best available provider."""
        return await self._unified_client.auto_select_provider()

    def get_current_provider(self) -> str:
        """Get the currently active provider."""
        return self._unified_client.get_current_provider() or "none"

    def get_failed_providers(self) -> list:
        """Get list of providers that have failed."""
        return self._unified_client.get_failed_providers()

    async def get_status(self) -> Dict:
        """Get detailed status of all providers."""
        return await self._unified_client.get_status_summary()

    def get_usage_stats(self) -> Dict:
        """Get usage statistics."""
        return self._unified_client.get_usage_dict()

    def restore_usage_stats(self, data: Dict):
        self._unified_client.restore_usage_stats(data)

    def reset_usage_stats(self):
        """Reset usage statistics (call at job start)."""
        self._unified_client.reset_usage_stats()

    # Keep property for backward compatibility
    @property
    def provider(self) -> str:
        return self._unified_client.get_current_provider() or "openai"

    @property
    def PROVIDER_ORDER(self) -> List[str]:
        return self._unified_client.PROVIDER_ORDER


class APSV2Service:
    """
    APS V2 Service

    Manages publishing jobs using the Claude-Native pipeline.
    """

    def __init__(
        self,
        output_dir: str = "outputs/v2",
        upload_dir: str = "uploads/v2",
        provider: str = "openai",
        base_dir: str = None,
    ):
        # Base directory for resolving relative paths
        self.base_dir = Path(base_dir) if base_dir else Path(__file__).parent.parent

        self.output_dir = Path(output_dir)
        self.upload_dir = Path(upload_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        default_provider = "gemini"
        try:
            from core.settings.service import SettingsService
            saved_gen = SettingsService().load().general
            if saved_gen.provider and saved_gen.provider != "auto":
                default_provider = saved_gen.provider
        except Exception:
            pass
        self.provider = provider if provider != "openai" else (os.environ.get("PROVIDER") or default_provider)

        # Global concurrency limit — prevents API rate limit saturation
        try:
            from config.settings import get_settings
            max_jobs = get_settings().max_concurrent_jobs
        except (ImportError, AttributeError):
            max_jobs = 10
        # Cross-worker coordination: global concurrency limit + cancel. Falls
        # back to a local asyncio.Semaphore(max_jobs) until start_redis() is
        # called with a Redis URL (see startup_job_coordinator in api/main.py).
        self._coordinator = JobCoordinator(max_jobs)
        self._coordinator.set_cancel_handler(self._cancel_local_task)

        # Job storage - now backed by SQLite
        self._jobs: Dict[str, Dict] = {}
        self._job_tasks: Dict[str, asyncio.Task] = {}
        self._last_db_update: Dict[str, float] = {}  # Throttle DB writes
        self._db_update_interval = 2.0  # Min seconds between DB updates per job

        # Database repository
        self._repo: JobRepository = get_job_repository()

        # Approval events and decisions for fallback models
        self._approval_events: Dict[str, asyncio.Event] = {}
        self._approval_decisions: Dict[str, Dict[str, Any]] = {}

        # Load existing jobs from database
        self._load_jobs_from_db()

        # LLM client
        self._llm_client: Optional[LLMClientAdapter] = None
        self._publisher: Optional[UniversalPublisher] = None

        # EQS — Extraction Quality Scoring (Sprint 9)
        self._eqs_scorer = ExtractionQualityScorer()
        self._eqs_feedback = ExtractionFeedbackLoop(
            min_score=0.7, max_retries=3, scorer=self._eqs_scorer,
        )
        self._last_eqs_report: Optional[Dict] = None  # per-extraction metadata

        # QAPR — Quality-Aware Provider Routing (Sprint 10)
        self._provider_stats = ProviderStatsTracker(
            persist_path=str(self.base_dir / "data" / "provider_stats.json"),
        )
        self._provider_router = ProviderRouter(
            stats_tracker=self._provider_stats,
            mode=RoutingMode.BALANCED,
        )
        self._last_routing_decision: Optional[Dict] = None

        # Consistency Checker (Sprint 11)
        self._consistency_checker = ConsistencyChecker()

        # Layout Analyzer (Sprint 12)
        self._layout_analyzer = LayoutAnalyzer()

        logger.info(f"APSV2Service initialized: output={self.output_dir}, jobs loaded: {len(self._jobs)}")

    def _load_jobs_from_db(self):
        """Load jobs from database on startup."""
        try:
            all_jobs = self._repo.get_all_jobs(limit=100)
            for job in all_jobs:
                self._jobs[job["job_id"]] = job
                logger.debug(f"Loaded job from DB: {job['job_id']} ({job['status']})")

            logger.info(f"Loaded {len(all_jobs)} jobs from database")
        except Exception as e:
            logger.error(f"Failed to load jobs from database: {e}")

    def _ensure_publisher(self):
        """Ensure publisher is initialized."""
        if self._publisher is None:
            self._llm_client = LLMClientAdapter(self.provider)
            concurrency = int(os.environ.get("PUBLISHER_CONCURRENCY", "3"))
            self._publisher = UniversalPublisher(
                llm_client=self._llm_client,
                output_dir=self.output_dir,
                concurrency=concurrency,  # Tunable concurrency (default 3 for thinking models)
            )

    # ==================== JOB MANAGEMENT ====================

    async def create_job(
        self,
        source_file: str,
        content: str,
        source_language: str,
        target_language: str,
        profile_id: str,
        output_formats: List[str],
        use_vision: bool = True,  # NEW: Use Claude Vision for PDF reading
        api_key: Optional[str] = None,  # User-provided API key
        docx_template: str = "auto",  # DOCX template (ebook/academic/business/auto)
        pdf_template: str = "auto",  # PDF template (ebook/academic/business/auto)
        provider: Optional[str] = None,  # AI provider: 'openai', 'anthropic'
        model: Optional[str] = None,  # Model name (e.g., 'gpt-4o', 'claude-sonnet-4-20250514')
        user_id: str = "default_user",  # Multi-tenancy: owner user
        cover_template: Optional[str] = None,  # Pre-built cover template id (see cover_templates)
        cover_image: Optional[str] = None,  # Path to a user-supplied cover image (wins over template)
        thinking_level: Optional[str] = None,  # Thinking level: 'high', 'medium', 'low', 'off'
        glossary_ids: Optional[List[str]] = None,  # Explicit glossary IDs to inject
    ) -> Dict:
        """Create and start a new publishing job."""
        UnifiedLLMClient.resolve_text_provider(provider, model, self.provider)

        # Security: only accept a cover_image that lives under our uploads dir,
        # so a caller can't point it at an arbitrary server file.
        if cover_image:
            try:
                uploads_root = (Path(__file__).resolve().parents[1] / "uploads").resolve()
                cp = Path(cover_image).resolve()
                if cp != uploads_root and uploads_root not in cp.parents:
                    logger.warning(f"Rejecting cover_image outside uploads dir: {cover_image}")
                    cover_image = None
            except Exception:
                cover_image = None

        # QA-15: Queue overflow protection
        max_queued = int(os.getenv("MAX_QUEUED_JOBS", "100"))
        active_jobs = await run_blocking(self._repo.get_pending_jobs)
        if len(active_jobs) >= max_queued:
            raise ValueError(
                f"Queue limit reached ({max_queued} active jobs). "
                "Please wait for current jobs to complete."
            )

        self._ensure_publisher()

        # Generate job ID (full UUID4 for sufficient entropy)
        job_id = str(uuid.uuid4())

        # Save content to file for resume capability
        content_path = self.upload_dir / f"{job_id}_content.txt"
        content_path.write_text(content, encoding='utf-8')

        active_thinking_level = thinking_level or os.environ.get("GEMINI_THINKING_LEVEL", "high")

        # Create job record
        job_record = {
            "job_id": job_id,
            "source_file": source_file,
            "source_language": source_language,
            "target_language": target_language,
            "profile_id": profile_id,
            "output_formats": output_formats,
            "use_vision": use_vision,
            "docx_template": docx_template,  # DOCX template (ebook/academic/business/auto)
            "pdf_template": pdf_template,  # PDF template (ebook/academic/business/auto)
            "cover_template": cover_template,  # Pre-built cover template id
            "cover_image": cover_image,  # User-supplied cover image path
            "provider": provider,  # AI provider selection
            "model": model,  # Model name
            "thinking_level": active_thinking_level,
            "status": JobStatusV2.PENDING,
            "progress": 0.0,
            "current_stage": "",
            "error": None,
            "dna": None,
            "chunks": [],
            "translated_chunks": [],
            "output_paths": {},
            "output_errors": {},  # per-format failure messages (surfaced to the UI)
            "verification": None,
            "content_path": str(content_path),  # For resume
            "created_at": datetime.now(),
            "completed_at": None,
            # Usage tracking
            "usage_stats": {
                "total_input_tokens": 0,
                "total_output_tokens": 0,
                "total_thinking_tokens": 0,
                "total_tokens": 0,
                "total_elapsed_seconds": 0.0,
                "total_calls": 0,
                "estimated_cost_usd": 0.0,
                "calls_by_provider": {},
                "models_breakdown": {},
            },
            "technical_params": {},
            "job_start_time": time.time(),
            # NOTE: api_key intentionally NOT stored in job record (security)
            "eqs": self._last_eqs_report,  # EQS extraction quality (Sprint 9)
            "glossary_ids": glossary_ids or [],
            "user_id": user_id,
        }

        # Pin the billing route before queueing, including jobs waiting for a slot.
        from ai_providers.gemini_access import load_access_config
        if UnifiedLLMClient.resolve_text_provider(provider, model, self.provider) == "gemini":
            job_record["technical_params"]["gemini_access_mode"] = load_access_config().mode

        # Save to database FIRST
        await run_blocking(self._repo.save, job_record)
        self._jobs[job_id] = job_record

        # Start processing in background with Vision mode (respects global concurrency limit)
        task = asyncio.create_task(self._process_job_with_limit(
            job_id, content, use_vision=use_vision, api_key=api_key,
            docx_template=docx_template, pdf_template=pdf_template,
            cover_template=cover_template, cover_image=cover_image,
            provider=provider, model=model, thinking_level=active_thinking_level,
            glossary_ids=glossary_ids,
        ))
        self._job_tasks[job_id] = task

        logger.info(f"[{job_id}] Job created: {source_file} ({profile_id}) vision={use_vision} provider={provider} model={model} thinking={active_thinking_level}")

        return job_record

    async def _process_job_with_limit(self, job_id: str, content: str, **kwargs):
        """Wrapper that enforces the (cross-worker) concurrency limit before processing."""
        try:
            async with self._coordinator.acquire_slot(job_id):
                await self._process_job(job_id, content, **kwargs)
        except asyncio.CancelledError:
            job = self._jobs.get(job_id)
            if job is not None and job.get("status") not in (JobStatusV2.FAILED, JobStatusV2.COMPLETE):
                job["status"] = JobStatusV2.CANCELLED
                job["error"] = job.get("error") or "Job cancelled"
                try:
                    await run_blocking(
                        self._repo.mark_failed,
                        job_id,
                        "Job cancelled by user",
                        job.get("usage_stats"),
                    )
                except Exception:
                    pass
            raise

    async def _process_job(
        self,
        job_id: str,
        content: str,
        use_vision: bool = True,
        api_key: Optional[str] = None,
        docx_template: str = "auto",
        pdf_template: str = "auto",
        provider: Optional[str] = None,
        model: Optional[str] = None,
        cover_template: Optional[str] = None,
        cover_image: Optional[str] = None,
        thinking_level: Optional[str] = None,
        glossary_ids: Optional[List[str]] = None,
    ):
        """Process job in background."""
        job = self._jobs.get(job_id)
        if not job:
            return

        # Determine provider to use
        use_provider = UnifiedLLMClient.resolve_text_provider(provider, model, self.provider)

        # QAPR: data-driven provider routing when no explicit provider given
        routing_decision = None
        from ai_providers.gemini_access import load_access_config
        access_mode = load_access_config().mode
        technical = dict(job.get("technical_params") or {})
        saved_mode = technical.get("gemini_access_mode")
        if saved_mode and saved_mode != access_mode:
            job["status"] = JobStatusV2.FAILED
            job["error"] = "Gemini access mode changed since this job started. Restore its mode before restarting the job."
            await run_blocking(self._repo.save, job)
            return
        if use_provider == "gemini":
            technical["gemini_access_mode"] = access_mode
            job["technical_params"] = technical
            await run_blocking(self._repo.save, job)
        if not provider and not model and access_mode == "existing":
            try:
                lang_pair = f"{job.get('source_language', '*')}→{job.get('target_language', '*')}"
                doc_type = job.get("profile_id", "general")
                routing_decision = self._provider_router.select(
                    language_pair=lang_pair,
                    document_type=doc_type,
                )
                use_provider = routing_decision.provider
                self._last_routing_decision = routing_decision.to_dict()
                logger.info(
                    f"[{job_id}] QAPR selected provider={use_provider} "
                    f"(score={routing_decision.score:.3f}, mode={routing_decision.mode.value})"
                )
            except Exception as exc:
                logger.warning(f"[{job_id}] QAPR routing failed, using default: {exc}")
                self._last_routing_decision = None

        # Create a dedicated client and publisher for this job with fallback approval
        async def _job_fallback_approval(current_provider: str, current_model: str, candidate_model: str, reason: str):
            return await self._request_fallback_approval(job_id, current_provider, current_model, candidate_model, reason)

        async def _quota_wait(until, reason):
            if until is not None:
                pending = {"retry_at": until, "reason": reason}
                if job.get("pending_quota") == pending:
                    return
                job["pending_quota"] = pending
                job["current_stage"] = "Đang chờ quota; sẽ tự tiếp tục khi có hạn mức."
            elif job.get("pending_quota"):
                job["pending_quota"] = None
                job["current_stage"] = "Quota đã sẵn sàng; đang tiếp tục xử lý."
            else:
                return
            technical = dict(job.get("technical_params") or {})
            technical["pending_quota"] = job.get("pending_quota")
            job["technical_params"] = technical
            await run_blocking(self._repo.save, job)

        # Restore durable consumption, including earlier failed/resumed attempts.
        previous_usage = self._repo.initialize_usage(job_id, job.get("usage_stats") or {})

        def _persist_usage(event, cumulative):
            self._repo.record_usage(job_id, event.to_dict(), cumulative)
            job["usage_stats"] = cumulative

        effective_thinking = thinking_level or job.get("thinking_level") or os.environ.get("GEMINI_THINKING_LEVEL", "high")
        logger.info(f"[{job_id}] Using provider={use_provider}, model={model or 'default'}, thinking_level={effective_thinking}")
        llm_client = LLMClientAdapter(
            use_provider,
            api_key=api_key,
            thinking_level=effective_thinking,
            model=model,
            fallback_approval_callback=_job_fallback_approval,
            quota_wait_callback=_quota_wait,
            usage_callback=_persist_usage,
        )
        publisher = UniversalPublisher(
            llm_client=llm_client,
            output_dir=self.output_dir,
            concurrency=int(os.environ.get("PUBLISHER_CONCURRENCY", "3")),
            glossary_ids=glossary_ids if glossary_ids is not None else (job.get("glossary_ids") or None),
        )

        llm_client.restore_usage_stats(previous_usage)
        job["usage_stats"] = previous_usage

        try:
            # Captured once in async context: the callback may fire from worker
            # threads, where asyncio.get_event_loop() is gone on Python 3.12+.
            _loop = asyncio.get_running_loop()

            def progress_callback(progress: float, stage: str):
                job["progress"] = progress * 100  # Convert to percentage
                # Preserve WAITING_APPROVAL state if a sibling chunk is awaiting approval
                if job.get("status") != JobStatusV2.WAITING_APPROVAL and not job.get("pending_fallback") and not job.get("pending_quota"):
                    job["current_stage"] = stage
                    job["status"] = "running"
                logger.debug(f"[{job_id}] {progress*100:.1f}% - {stage}")

                # Sync usage stats from LLM client
                if llm_client:
                    job["usage_stats"] = llm_client.get_usage_stats()

                # Throttled DB update (every 2 seconds max)
                now = time.time()
                last_update = self._last_db_update.get(job_id, 0)
                if now - last_update >= self._db_update_interval:
                    if job.get("status") != JobStatusV2.WAITING_APPROVAL and not job.get("pending_fallback") and not job.get("pending_quota"):
                        self._repo.update_progress(job_id, job["progress"], stage)
                    self._last_db_update[job_id] = now

                    # Broadcast progress via WebSocket
                    try:
                        from api.deps import manager
                        loop = _loop
                        loop.call_soon_threadsafe(
                            asyncio.ensure_future,
                            manager.broadcast({
                                "event": "job_progress",
                                "job_id": job_id,
                                "progress": job["progress"],
                                "stage": stage,
                                "status": "running",
                            })
                        )
                    except Exception:
                        pass  # WebSocket broadcast is best-effort

            # Run the publisher pipeline (first format for main processing)
            first_format = job["output_formats"][0] if job["output_formats"] else "docx"
            # Use source filename (without extension) as title fallback
            source_file = job.get("source_file", "")
            title_fallback = source_file.rsplit(".", 1)[0] if source_file else ""
            result = await publisher.publish(
                source_text=content,
                source_lang=job["source_language"],
                target_lang=job["target_language"],
                profile_id=job["profile_id"],
                output_format=first_format,
                source_format=Path(source_file).suffix,
                progress_callback=progress_callback,
                use_vision=use_vision,  # NEW: Pass Vision mode flag
                docx_template=docx_template,  # Professional DOCX template
                pdf_template=pdf_template,  # Professional PDF template
                cover_template=cover_template,  # Pre-built cover template id
                cover_image=cover_image,  # User-supplied cover image path
                title_fallback=title_fallback,
            )

            # Update job with results
            job["status"] = JobStatusV2.COMPLETE if result.status == CoreJobStatus.COMPLETE else JobStatusV2.FAILED
            job["progress"] = 100.0
            job["current_stage"] = "Complete"
            job["completed_at"] = datetime.now()

            # Final sync of usage stats
            if llm_client:
                job["usage_stats"] = llm_client.get_usage_stats()

            if result.dna:
                job["dna"] = result.dna

            if getattr(result, "profile_id", None):
                job["profile_id"] = result.profile_id

            if result.chunks:
                job["chunks"] = result.chunks

            # Handle first output format
            if result.output_path:
                job["output_paths"][first_format] = str(result.output_path)

            editorial_path = getattr(result, "editorial_path", None)
            if editorial_path:
                try:
                    archive = await run_blocking(
                        shutil.make_archive, str(editorial_path), "zip", str(editorial_path),
                    )
                    job["output_paths"]["editorial"] = archive
                except Exception:
                    logger.exception("[%s] Editorial archive failed", job_id)
                    job.setdefault("output_errors", {})["editorial"] = "Could not package the editorial files"

            # tripped its formula sniffer onto the xelatex road, which fails on
            # machines without LaTeX — and the failure was logged then swallowed,
            # so a "docx+pdf" job completed quietly with the PDF missing.
            if len(job["output_formats"]) > 1 and result.assembled_content:
                from core_v2.output_converter import OutputConverter, OutputFormat
                converter = OutputConverter()

                doc_title = result.dna.title if result.dna and getattr(result.dna, "title", None) else (title_fallback or "Document")
                doc_author = result.dna.author if result.dna and getattr(result.dna, "author", None) else ""
                target_lang = job.get("target_language", "en")

                for fmt in job["output_formats"][1:]:
                    base_name = f"{job_id}_translated"
                    output_path = self.output_dir / f"{base_name}.{fmt}"
                    try:
                        # Sprint 13: LayoutDNA-aware EPUB renderer when available
                        if fmt == "epub" and epub_available() and job.get("layout_dna"):
                            from api.services.layout_dna import LayoutDNA
                            output_path = self.output_dir / f"{base_name}.epub"
                            dna = LayoutDNA.from_dict(job["layout_dna"])
                            epub_renderer = EpubRenderer()
                            epub_renderer.render(
                                layout_dna=dna,
                                output_path=str(output_path),
                                title=doc_title,
                                author=doc_author,
                                language=target_lang,
                            )
                            job["output_paths"]["epub"] = str(output_path)
                            logger.info(f"[{job_id}] EPUB created via LayoutDNA renderer")
                            continue

                        if fmt == "docx":
                            produced = await converter.convert_markdown_to_docx_professional(
                                result.assembled_content, output_path,
                                template=(docx_template if docx_template != "auto" else "ebook"),
                                title=doc_title, author=doc_author, language=target_lang,
                                cover_template=cover_template, cover_image=cover_image,
                            )
                            job["output_paths"][fmt] = str(produced)
                        elif fmt == "pdf":
                            produced = await converter.convert_markdown_to_pdf_professional(
                                result.assembled_content, output_path,
                                template=(pdf_template if pdf_template != "auto" else "ebook"),
                                title=doc_title, author=doc_author, language=target_lang,
                                cover_template=cover_template, cover_image=cover_image,
                            )
                            job["output_paths"][fmt] = str(produced)
                        elif fmt == "epub":
                            produced = await converter.convert_markdown_to_epub_professional(
                                result.assembled_content, output_path,
                                title=doc_title, author=doc_author, language=target_lang,
                                cover_template=cover_template, cover_image=cover_image,
                            )
                            job["output_paths"][fmt] = str(produced)
                        else:
                            # md / txt / html — plain text-ish targets, no cover concept
                            fmt_norm = "md" if fmt == "markdown" else fmt
                            if fmt_norm == "txt":
                                output_path.write_text(result.assembled_content, encoding="utf-8")
                                job["output_paths"][fmt] = str(output_path)
                            else:
                                format_enum = OutputFormat(fmt_norm)
                                success = await converter.convert(
                                    content=result.assembled_content,
                                    output_format=format_enum,
                                    output_path=output_path,
                                    title=doc_title,
                                    author=doc_author,
                                )
                                if success:
                                    job["output_paths"][fmt] = str(output_path)
                                else:
                                    raise RuntimeError("converter returned failure (see server log)")
                        logger.info(f"[{job_id}] Additional format created: {fmt}")
                    except Exception as e:
                        # NEVER swallow: the job stays usable, but the miss is
                        # recorded, persisted, and shown to the user.
                        job["output_errors"][fmt] = str(e) or e.__class__.__name__
                        logger.error(f"[{job_id}] Failed to create {fmt}: {e}")

            if result.verification:
                job["verification"] = result.verification

            # Consistency check (Sprint 11) — read-only analysis, non-blocking
            try:
                if (result.chunks and result.translated_chunks
                        and len(result.translated_chunks) >= 2):
                    source_texts = [
                        c.content if hasattr(c, 'content') else str(c)
                        for c in result.chunks
                    ]
                    consistency_report = self._consistency_checker.check(
                        source_chunks=source_texts,
                        translated_chunks=result.translated_chunks,
                        source_language=job.get("source_language", "en"),
                        target_language=job.get("target_language", "vi"),
                    )
                    job["consistency"] = consistency_report.to_dict()
                    logger.info(
                        f"[{job_id}] Consistency: score={consistency_report.score:.3f} "
                        f"issues={consistency_report.issues_found} "
                        f"passed={consistency_report.passed}"
                    )
            except Exception as exc:
                logger.warning(f"[{job_id}] Consistency check failed: {exc}")

            # Layout DNA analysis (Sprint 12) — read-only, non-blocking
            try:
                source_text = result.full_content if hasattr(result, 'full_content') else None
                if not source_text and result.chunks:
                    source_text = "\n\n".join(
                        c.content if hasattr(c, 'content') else str(c)
                        for c in result.chunks
                    )
                if source_text and len(source_text) > 50:
                    layout_dna = self._layout_analyzer.analyze(source_text)
                    job["layout_dna"] = layout_dna.to_dict()
                    logger.info(f"[{job_id}] {layout_dna.summary()}")
            except Exception as exc:
                logger.warning(f"[{job_id}] Layout DNA analysis failed: {exc}")

            # Build full technical parameters and configuration manifest
            job_elapsed_seconds = round(time.time() - job.get("job_start_time", time.time()), 2)
            usage = job.get("usage_stats", {})
            chosen_model = model or getattr(llm_client, "model", None) or os.environ.get("GEMINI_TEXT_MODEL", "gemini-3.8-flash")
            eqs_score = 0.0
            if self._last_eqs_report:
                eqs_score = self._last_eqs_report.get("eqs_score", 0.0)

            technical_params = {
                **(job.get("technical_params") or {}),
                "pending_quota": None,
                "provider": use_provider,
                "model": chosen_model,
                "thinking_level": effective_thinking,
                "source_file": job.get("source_file", ""),
                "source_language": job.get("source_language", "en"),
                "target_language": job.get("target_language", "vi"),
                "profile_id": job.get("profile_id", "essay"),
                "output_formats": job.get("output_formats", []),
                "docx_template": docx_template,
                "pdf_template": pdf_template,
                "cover_template": cover_template or "",
                "use_vision": use_vision,
                "chunks_count": len(job.get("chunks", [])),
                "elapsed_time_seconds": job_elapsed_seconds,
                "quality_score": eqs_score,
                "total_tokens": usage.get("total_tokens", 0),
                "input_tokens": usage.get("total_input_tokens", 0),
                "output_tokens": usage.get("total_output_tokens", 0),
                "thinking_tokens": usage.get("total_thinking_tokens", 0),
                "total_calls": usage.get("total_calls", 0),
                "estimated_cost_usd": usage.get("estimated_cost_usd", 0.0),
                "models_breakdown": usage.get("models_breakdown", {}),
                "completed_at": datetime.now().isoformat(),
            }
            job["technical_params"] = technical_params
            job["provider"] = use_provider
            job["model"] = chosen_model

            # Save manifest file on disk
            try:
                manifest_path = self.output_dir / f"{job_id}_manifest.json"
                manifest_data = {
                    "job_id": job_id,
                    "status": job["status"],
                    "source_file": job.get("source_file", ""),
                    "created_at": str(job.get("created_at")),
                    "completed_at": datetime.now().isoformat(),
                    "output_paths": job.get("output_paths", {}),
                    "output_errors": job.get("output_errors", {}),
                    "configuration": {
                        "provider": use_provider,
                        "model": chosen_model,
                        "thinking_level": effective_thinking,
                        "source_language": job.get("source_language", "en"),
                        "target_language": job.get("target_language", "vi"),
                        "profile_id": job.get("profile_id", "essay"),
                        "output_formats": job.get("output_formats", []),
                        "docx_template": docx_template,
                        "pdf_template": pdf_template,
                        "cover_template": cover_template or "",
                        "use_vision": use_vision,
                    },
                    "technical_specs": technical_params,
                    "cost_breakdown": {
                        **usage,
                        "total_cost_usd": usage.get("estimated_cost_usd", 0.0),
                        "total_cost_vnd": usage.get("total_cost_vnd"),
                        "total_tokens": usage.get("total_tokens", 0),
                        "input_tokens": usage.get("total_input_tokens", 0),
                        "output_tokens": usage.get("total_output_tokens", 0),
                        "thinking_tokens": usage.get("total_thinking_tokens", 0),
                        "total_calls": usage.get("total_calls", 0),
                        "calls_by_provider": usage.get("calls_by_provider", {}),
                        "models_breakdown": usage.get("models_breakdown", {}),
                    }
                }
                manifest_path.write_text(json.dumps(manifest_data, indent=2, ensure_ascii=False), encoding="utf-8")
                job["output_paths"]["manifest"] = str(manifest_path)
                logger.info(f"[{job_id}] Saved translation manifest to {manifest_path}")
            except Exception as e:
                logger.warning(f"[{job_id}] Failed to write manifest file: {e}")

            if result.error:
                job["error"] = result.error
                job["status"] = JobStatusV2.FAILED
                await run_blocking(self._repo.mark_failed, job_id, result.error)
            else:
                # Save completion to database
                await run_blocking(
                    self._repo.mark_complete,
                    job_id,
                    job["output_paths"],
                    job.get("output_errors") or {},
                    job.get("usage_stats"),
                    technical_params,
                )
                try:
                    await run_blocking(self._repo.save, job)
                except Exception as save_err:
                    logger.warning(f"[{job_id}] Non-fatal error saving final job state: {save_err}")

            # QAPR: record call outcome for future routing decisions
            try:
                job_elapsed = (time.time() - job.get("job_start_time", time.time())) * 1000
                usage = job.get("usage_stats", {})
                eqs_score = 0.0
                if self._last_eqs_report:
                    eqs_score = self._last_eqs_report.get("eqs_score", 0.0)
                lang_pair = f"{job.get('source_language', '*')}→{job.get('target_language', '*')}"
                doc_type = job.get("profile_id", "general")

                calls = max(0, (usage.get("total_calls", 0) or 0) - previous_usage.get("total_calls", 0))
                thinking = max(0, usage.get("total_thinking_tokens", 0) - previous_usage.get("total_thinking_tokens", 0))
                raw_output = max(0, usage.get("total_output_tokens", 0) - previous_usage.get("total_output_tokens", 0))
                input_toks = max(0, usage.get("total_input_tokens", 0) - previous_usage.get("total_input_tokens", 0))
                actual_cost = usage.get("total_cost_usd")
                if actual_cost is None or actual_cost == 0.0:
                    actual_cost = usage.get("estimated_cost_usd", 0.0)

                self._provider_stats.record(CallRecord(
                    provider=use_provider,
                    language_pair=lang_pair,
                    document_type=doc_type,
                    success=result.error is None,
                    latency_ms=job_elapsed,
                    quality_score=eqs_score,
                    cost_usd=max(0.0, actual_cost - previous_usage.get("total_cost_usd", 0.0)),
                    input_tokens=input_toks,
                    output_tokens=raw_output,
                    thinking_tokens=thinking,
                    calls_count=calls,
                ))

                # Save routing metadata to job
                job["qapr"] = self._last_routing_decision
            except Exception as exc:
                logger.warning(f"[{job_id}] QAPR recording failed: {exc}")

            logger.info(f"[{job_id}] Job completed: {job['status']}")

        except asyncio.CancelledError:
            # Preserve timeout failure if watchdog already marked this job as FAILED
            if job.get("status") != JobStatusV2.FAILED:
                job["status"] = JobStatusV2.CANCELLED
                job["error"] = "Job cancelled"
            if llm_client:
                job["usage_stats"] = llm_client.get_usage_stats()
            await run_blocking(
                self._repo.mark_failed,
                job_id,
                "Job cancelled by user",
                job.get("usage_stats"),
            )
            logger.info(f"[{job_id}] Job cancelled")

            # QAPR: record cancelled job's real consumed tokens and cost
            try:
                usage = job.get("usage_stats", {})
                if hasattr(usage, "to_dict"):
                    usage = usage.to_dict()
                calls = max(0, (usage.get("total_calls", 0) or 0) - previous_usage.get("total_calls", 0))
                thinking = max(0, usage.get("total_thinking_tokens", 0) - previous_usage.get("total_thinking_tokens", 0))
                raw_output = max(0, usage.get("total_output_tokens", 0) - previous_usage.get("total_output_tokens", 0))
                input_toks = max(0, usage.get("total_input_tokens", 0) - previous_usage.get("total_input_tokens", 0))
                actual_cost = usage.get("total_cost_usd", usage.get("estimated_cost_usd", 0.0))
                lang_pair = f"{job.get('source_language', '*')}→{job.get('target_language', '*')}"
                doc_type = job.get("profile_id", "general")
                if calls > 0:
                    self._provider_stats.record(CallRecord(
                        provider=use_provider,
                        language_pair=lang_pair,
                        document_type=doc_type,
                        success=False,
                        latency_ms=0,
                        cost_usd=max(0.0, actual_cost - previous_usage.get("total_cost_usd", 0.0)),
                        input_tokens=input_toks,
                        output_tokens=raw_output,
                        thinking_tokens=thinking,
                        calls_count=calls,
                    ))
            except Exception as rec_err:
                logger.warning(f"[{job_id}] Cancelled job QAPR recording failed: {rec_err}")
        except (FileNotFoundError, ValueError, OSError, RuntimeError) as e:
            job["status"] = JobStatusV2.FAILED
            job["error"] = str(e)
            if llm_client:
                job["usage_stats"] = llm_client.get_usage_stats()
            await run_blocking(self._repo.mark_failed, job_id, str(e), job.get("usage_stats"))
            logger.error(f"[{job_id}] Job failed: {e}")
        except Exception as e:
            job["status"] = JobStatusV2.FAILED
            job["error"] = str(e)
            if llm_client:
                job["usage_stats"] = llm_client.get_usage_stats()
            await run_blocking(self._repo.mark_failed, job_id, str(e), job.get("usage_stats"))
            logger.error(f"[{job_id}] Job failed (unexpected): {e}", exc_info=True)

            # QAPR: record failure with consumed tokens
            try:
                usage = job.get("usage_stats", {})
                if hasattr(usage, "to_dict"):
                    usage = usage.to_dict()
                calls = max(0, (usage.get("total_calls", 0) or 0) - previous_usage.get("total_calls", 0))
                thinking = max(0, usage.get("total_thinking_tokens", 0) - previous_usage.get("total_thinking_tokens", 0))
                raw_output = max(0, usage.get("total_output_tokens", 0) - previous_usage.get("total_output_tokens", 0))
                input_toks = max(0, usage.get("total_input_tokens", 0) - previous_usage.get("total_input_tokens", 0))
                actual_cost = usage.get("total_cost_usd", usage.get("estimated_cost_usd", 0.0))
                lang_pair = f"{job.get('source_language', '*')}→{job.get('target_language', '*')}"
                doc_type = job.get("profile_id", "general")
                self._provider_stats.record(CallRecord(
                    provider=use_provider,
                    language_pair=lang_pair,
                    document_type=doc_type,
                    success=False,
                    latency_ms=0,
                    cost_usd=max(0.0, actual_cost - previous_usage.get("total_cost_usd", 0.0)),
                    input_tokens=input_toks,
                    output_tokens=raw_output,
                    thinking_tokens=thinking,
                    calls_count=max(1, calls),
                ))
            except Exception:
                pass

    def get_job(self, job_id: str) -> Optional[Dict]:
        """Get job by ID. If THIS worker is actively running the job, the
        in-memory record is freshest; otherwise the durable store (SQLite) is
        authoritative, because another worker may own it and this worker's
        cached copy can be stale (multi-worker correctness)."""
        task = self._job_tasks.get(job_id)
        if task is not None and not task.done():
            return self._jobs.get(job_id) or self._repo.get(job_id)

        # Not running locally -> trust the store over any stale local cache.
        job = self._repo.get(job_id)
        if job:
            cached = self._jobs.get(job_id)
            if cached:
                if not job.get("usage_stats") and cached.get("usage_stats"):
                    job["usage_stats"] = cached["usage_stats"]
                if not job.get("technical_params") and cached.get("technical_params"):
                    job["technical_params"] = cached["technical_params"]
            self._jobs[job_id] = job
            return job

        return self._jobs.get(job_id)

    async def resume_pending_jobs(self):
        """Resume any pending/running jobs after server restart."""
        pending_jobs = await run_blocking(self._repo.get_pending_jobs)
        resumed = 0

        for job in pending_jobs:
            job_id = job["job_id"]

            # Skip if already running
            if job_id in self._job_tasks and not self._job_tasks[job_id].done():
                continue

            # Check if content file exists
            content_path = job.get("content_path")
            if not content_path or not Path(content_path).exists():
                logger.warning(f"[{job_id}] Cannot resume: content file missing")
                await run_blocking(self._repo.mark_failed, job_id, "Content file missing after restart")
                continue

            # Ensure publisher is initialized
            self._ensure_publisher()

            # Read content
            content = Path(content_path).read_text(encoding='utf-8')

            # Resume processing (Vision mode preserved from job record)
            use_vision = job.get("use_vision", True)
            self._jobs[job_id] = job
            task = asyncio.create_task(self._process_job_with_limit(
                job_id, content, use_vision=use_vision,
                provider=job.get("provider"), model=job.get("model"),
                thinking_level=job.get("thinking_level"),
                docx_template=job.get("docx_template", "auto"),
                pdf_template=job.get("pdf_template", "auto"),
                cover_template=job.get("cover_template") or None,
                cover_image=job.get("cover_image") or None,
            ))
            self._job_tasks[job_id] = task
            resumed += 1
            logger.info(f"[{job_id}] Resumed job: {job['source_file']} (vision={use_vision})")

        if resumed > 0:
            logger.info(f"Resumed {resumed} pending jobs")

        return resumed

    def get_job_response(self, job: Dict) -> JobResponseV2:
        """Convert job dict to API response model."""
        dna_response = None
        if job.get("dna"):
            dna = job["dna"]
            if isinstance(dna, dict):
                dna_response = DocumentDNAResponse(
                    document_id=dna.get("document_id", ""),
                    title=dna.get("title", ""),
                    author=dna.get("author", ""),
                    language=dna.get("language", ""),
                    genre=dna.get("genre", ""),
                    sub_genre=dna.get("sub_genre", ""),
                    tone=dna.get("tone", ""),
                    voice=dna.get("voice", ""),
                    reading_level=dna.get("reading_level", ""),
                    has_chapters=dna.get("has_chapters", False),
                    has_sections=dna.get("has_sections", False),
                    has_footnotes=dna.get("has_footnotes", False),
                    has_citations=dna.get("has_citations", False),
                    has_formulas=dna.get("has_formulas", False),
                    has_code=dna.get("has_code", False),
                    has_tables=dna.get("has_tables", False),
                    characters=dna.get("characters", []),
                    locations=dna.get("locations", []),
                    key_terms=dna.get("key_terms", []),
                    proper_nouns=dna.get("proper_nouns", []),
                    word_count=dna.get("word_count", 0),
                )
            elif hasattr(dna, "document_id"):
                dna_response = DocumentDNAResponse(
                    document_id=dna.document_id,
                    title=dna.title,
                    author=dna.author,
                    language=dna.language,
                    genre=dna.genre,
                    sub_genre=dna.sub_genre,
                    tone=dna.tone,
                    voice=dna.voice,
                    reading_level=dna.reading_level,
                    has_chapters=dna.has_chapters,
                    has_sections=dna.has_sections,
                    has_footnotes=dna.has_footnotes,
                    has_citations=dna.has_citations,
                    has_formulas=dna.has_formulas,
                    has_code=dna.has_code,
                    has_tables=dna.has_tables,
                    characters=dna.characters,
                    locations=dna.locations,
                    key_terms=dna.key_terms,
                    proper_nouns=dna.proper_nouns,
                    word_count=dna.word_count,
                )

        # Get quality info from verification
        quality_score = None
        quality_level = None
        if job.get("verification"):
            v = job["verification"]
            quality_score = v.score if hasattr(v, "score") else None
            quality_level = v.overall_quality.value if hasattr(v, "overall_quality") else None

        # Get usage stats
        usage_stats_response = None
        if job.get("usage_stats"):
            stats = job["usage_stats"]
            from ai_providers.cost_accounting import exchange_rate
            rate, rate_source = exchange_rate()
            values = dict(stats)
            cost = float(stats.get("total_cost_usd", stats.get("estimated_cost_usd", 0)) or 0)
            values.update(total_cost_usd=cost, estimated_cost_usd=cost,
                          total_cost_vnd=int(round(cost * rate)),
                          usd_to_vnd_rate=rate, usd_to_vnd_rate_source=rate_source,
                          historical_cost_unverified=bool(stats.get("historical_cost_unverified") or not stats.get("pricing_version")))
            usage_stats_response = UsageStatsResponse(**values)

        # Calculate elapsed time
        job_start = job.get("job_start_time", 0)
        elapsed = time.time() - job_start if job_start else 0.0

        return JobResponseV2(
            job_id=job["job_id"],
            status=job["status"],
            progress=job["progress"],
            current_stage=job["current_stage"],
            error=job.get("error"),
            source_file=job["source_file"],
            source_language=job["source_language"],
            target_language=job["target_language"],
            profile_id=job["profile_id"],
            output_formats=job["output_formats"],
            provider=job.get("provider", ""),
            model=job.get("model", ""),
            thinking_level=job.get("thinking_level", ""),
            dna=dna_response,
            chunks_count=len(job.get("chunks", [])),
            output_paths=job.get("output_paths", {}),
            output_errors=job.get("output_errors", {}) or {},
            cover_template=job.get("cover_template") or "",
            quality_score=quality_score,
            quality_level=quality_level,
            usage_stats=usage_stats_response,
            technical_params=job.get("technical_params"),
            elapsed_time_seconds=round(elapsed, 1),
            created_at=job["created_at"],
            completed_at=job.get("completed_at"),
            pending_fallback=job.get("pending_fallback"),
            pending_quota=job.get("pending_quota"),
        )

    def _cancel_local_task(self, job_id: str) -> None:
        """Cancel the asyncio task for a job IF it runs on THIS worker (no-op
        otherwise). Registered as the coordinator's cancel handler, so both the
        local fast path and cross-worker cancel signals reach it. The task's
        CancelledError handler persists the CANCELLED status."""
        task = self._job_tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()

    async def cancel_job(self, job_id: str) -> bool:
        """Request cancellation of a job wherever it runs — this worker or
        another. The owning worker cancels its task; that task's CancelledError
        handler persists CANCELLED. Returns True if the job exists."""
        job = self.get_job(job_id)
        if not job:
            return False
        await self._coordinator.request_cancel(job_id)
        return True

    async def _request_fallback_approval(
        self,
        job_id: str,
        current_provider: str,
        current_model: str,
        candidate_model: str,
        reason: str,
    ) -> Optional[str]:
        """Pause a job and wait for user approval to switch to a fallback model.

        Supports concurrent chunks: If multiple chunks in the same job hit rate limits
        at the same time, they share the same approval event rather than overwriting
        each other. If the job was already approved to switch models, later chunks
        adopt the new model immediately without prompting again.
        """
        job = self._jobs.get(job_id)
        if not job:
            return None

        # If job was already approved to use another model by user, return it directly
        active_model = job.get("model")
        if active_model and active_model != current_model:
            logger.info(
                f"[{job_id}] Model already switched to {active_model}, adopting without new approval prompt"
            )
            return active_model

        is_initiator = False
        if job_id not in self._approval_events:
            is_initiator = True
            event = asyncio.Event()
            self._approval_events[job_id] = event
            self._approval_decisions.pop(job_id, None)

            job["status"] = JobStatusV2.WAITING_APPROVAL
            job["pending_fallback"] = {
                "current_provider": current_provider,
                "current_model": current_model,
                "candidate_model": candidate_model,
                "reason": reason,
                "created_at": datetime.now().isoformat(),
            }
            job["current_stage"] = f"Cần duyệt chuyển sang model {candidate_model}"

            # Persist so polling UI sees it immediately
            try:
                await run_blocking(self._repo.save, job)
            except Exception as e:
                logger.warning(f"[{job_id}] Error saving waiting_approval state: {e}")

            logger.warning(
                f"[{job_id}] Job paused awaiting user approval to switch from {current_model} to {candidate_model}"
            )
        else:
            logger.info(f"[{job_id}] Sibling chunk joining existing fallback approval wait")
            event = self._approval_events[job_id]

        try:
            # Wait up to 30 minutes for user decision
            await asyncio.wait_for(event.wait(), timeout=1800.0)
        except asyncio.TimeoutError:
            logger.error(f"[{job_id}] Fallback approval timed out after 30 minutes")
            if is_initiator:
                self._approval_events.pop(job_id, None)
                self._approval_decisions.pop(job_id, None)
            return None

        decision = self._approval_decisions.get(job_id, {})
        action = decision.get("action")

        # Cleanup in background once all sibling waiters have had an opportunity to read
        if is_initiator:
            async def _cleanup():
                await asyncio.sleep(1.0)
                self._approval_events.pop(job_id, None)
                self._approval_decisions.pop(job_id, None)
            asyncio.create_task(_cleanup())

        if action == "retry":
            return "RETRY_PRIMARY"
        elif action == "approve":
            chosen = decision.get("model") or candidate_model
            return chosen
        else:
            return None

    async def submit_fallback_decision(
        self,
        job_id: str,
        action: str,
        model: Optional[str] = None,
    ) -> bool:
        """Process user decision from UI: 'approve', 'retry', or 'cancel'."""
        event = self._approval_events.get(job_id)
        if not event:
            return False

        job = self._jobs.get(job_id)
        chosen_model = model
        if job:
            pending = job.get("pending_fallback") or {}
            chosen_model = model or pending.get("candidate_model") or job.get("model")
            job["pending_fallback"] = None
            if action == "approve":
                job["status"] = JobStatusV2.TRANSLATING
                job["model"] = chosen_model
                job["current_stage"] = f"Tiếp tục dịch với {chosen_model}"
            elif action == "retry":
                job["status"] = JobStatusV2.TRANSLATING
                job["current_stage"] = "Đang thử lại với model chính..."
            elif action == "cancel":
                job["status"] = JobStatusV2.CANCELLED
                job["current_stage"] = "Đã hủy bởi người dùng"
            try:
                await run_blocking(self._repo.save, job)
            except Exception as e:
                logger.warning(f"[{job_id}] Error saving post-decision state: {e}")

        self._approval_decisions[job_id] = {"action": action, "model": chosen_model}
        event.set()
        return True

    async def restart_job(self, job_id: str) -> Optional[Dict]:
        """Restart a failed job by re-processing from saved content."""
        job = self.get_job(job_id)
        if not job:
            return None

        status = job.get("status")
        status_val = status.value if hasattr(status, "value") else str(status)
        if status_val not in ("failed", "cancelled"):
            return None

        # Read saved content
        content_path = job.get("content_path")
        if not content_path or not Path(content_path).exists():
            return None

        content = Path(content_path).read_text(encoding="utf-8")

        # Reset job state
        job["status"] = JobStatusV2.PENDING
        job["progress"] = 0.0
        job["current_stage"] = ""
        job["error"] = None
        job["completed_at"] = None
        await run_blocking(self._repo.save, job)

        # Re-process in background
        task = asyncio.create_task(self._process_job_with_limit(
            job_id, content,
            use_vision=job.get("use_vision", True),
            docx_template=job.get("docx_template", "auto"),
            pdf_template=job.get("pdf_template", "auto"),
            provider=job.get("provider"),
            model=job.get("model"),
            cover_template=job.get("cover_template") or None,
            cover_image=job.get("cover_image") or None,
        ))
        self._job_tasks[job_id] = task

        logger.info(f"[{job_id}] Job restarted")
        return job

    # ==================== FILE HANDLING ====================

    async def save_upload(self, filename: str, content: bytes) -> Path:
        """Save uploaded file."""
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename).name  # Sanitize
        file_path = self.upload_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        file_path.write_bytes(content)
        return file_path

    async def read_upload(
        self,
        file_path: Path,
        use_vision: bool = True,
        source_lang: str = None
    ) -> str:
        """
        Read uploaded file content.

        For PDFs:
        - use_vision=True: Uses Smart Extraction Router (auto-detect strategy)
        - use_vision=False: Forces fast PyMuPDF extraction
        - source_lang='ja': Uses PaddleOCR for Japanese scanned docs (FREE)

        Smart Extraction analyzes the PDF and chooses:
        - FAST_TEXT for text-only (novels, articles) → FREE, 0.1s/page
        - HYBRID for mixed content → Text + Vision for complex pages
        - OCR for scanned docs with known language → FREE (PaddleOCR)
        - FULL_VISION for scanned/complex → Full Vision API
        """
        suffix = file_path.suffix.lower()

        if suffix == '.txt':
            return file_path.read_text(encoding='utf-8')

        elif suffix == '.md':
            return file_path.read_text(encoding='utf-8')

        elif suffix == '.docx':
            try:
                from docx import Document
                doc = Document(str(file_path))
                paragraphs = [p.text for p in doc.paragraphs]
                return '\n\n'.join(paragraphs)
            except ImportError:
                raise RuntimeError("python-docx required for .docx files")

        elif suffix == '.epub':
            from api.services.epub_text import extract_epub_text
            return await run_blocking(extract_epub_text, file_path)

        elif suffix == '.pdf':
            from ai_providers.gemini_access import load_access_config
            if load_access_config().mode in {"free", "antigravity"}:
                # Never pass a PDF path to the orchestrator's paid Vision fallback.
                text = await self._extract_pdf_text_legacy(file_path)
                if not text.strip():
                    raise ValueError("Free/Antigravity requires a PDF text layer; OCR the scanned PDF locally first")
                return text
            return await self._smart_extract_pdf(file_path, use_vision, source_lang)

        else:
            # Try reading as text
            return file_path.read_text(encoding='utf-8', errors='ignore')

    def _eqs_score_text(
        self, text: str, total_pages: int, strategy: str, source_lang: str = None
    ) -> None:
        """Score extracted text quality and store result. Never raises."""
        try:
            report = self._eqs_scorer.score(
                text=text,
                total_pages=total_pages,
                expected_language=source_lang,
            )
            self._last_eqs_report = {
                "eqs_score": round(report.overall_score, 4),
                "eqs_grade": report.grade,
                "eqs_strategy_used": strategy,
                "eqs_recommendation": report.recommendation,
                "eqs_passed": report.passed,
            }
            logger.info(
                "EQS: strategy=%s score=%.3f grade=%s recommendation=%s",
                strategy, report.overall_score, report.grade, report.recommendation,
            )
        except (ValueError, RuntimeError, TypeError) as exc:
            logger.warning("EQS scoring failed (non-blocking): %s", exc)
            self._last_eqs_report = None

    async def _smart_extract_pdf(
        self,
        file_path: Path,
        use_vision: bool = True,
        source_lang: str = None
    ) -> str:
        """
        Smart PDF extraction with automatic strategy selection.

        Analyzes PDF and routes to optimal extraction:
        - FAST_TEXT: Novel, articles (text-only) → PyMuPDF, FREE
        - HYBRID: Text + some tables/images → PyMuPDF + selective Vision
        - OCR: Scanned docs with known language → PaddleOCR, FREE
        - FULL_VISION: Scanned, complex layouts → Full Vision API

        After extraction, runs EQS quality scoring and auto-retries
        with the next fallback strategy if score < 0.7.

        Args:
            file_path: Path to PDF file
            use_vision: Enable Vision API fallback
            source_lang: Source language for OCR routing ('ja', 'zh', 'ko', etc.)
        """
        self._last_eqs_report = None

        try:
            from core.smart_extraction import (
                SmartExtractionRouter,
                ExtractionStrategy,
                analyze_document,
                smart_extract,
            )

            # First, analyze the document
            analysis = analyze_document(str(file_path))

            logger.info(f"📊 Document Analysis:")
            logger.info(f"   Pages: {analysis.total_pages}")
            logger.info(f"   Text coverage: {analysis.text_coverage:.0%}")
            logger.info(f"   Scanned pages: {analysis.scanned_pages}")
            logger.info(f"   Strategy: {analysis.strategy.value}")
            logger.info(f"   Reason: {analysis.strategy_reason}")
            if source_lang:
                logger.info(f"   Source language: {source_lang}")

            # If use_vision=False, force FAST_TEXT
            if not use_vision:
                logger.info(f"   Vision disabled, forcing FAST_TEXT")
                analysis.strategy = ExtractionStrategy.FAST_TEXT

            # === Extraction with EQS feedback loop (Sprint 9) ===
            async def _try_extract(strategy: ExtractionStrategy):
                """Extract text using a specific strategy. Returns (text, pages)."""
                if strategy == ExtractionStrategy.FAST_TEXT:
                    from core.smart_extraction import fast_extract
                    result = await fast_extract(str(file_path))
                    logger.info(f"   ⚡ Fast extracted {result.total_pages} pages in {result.extraction_time:.1f}s")
                    return result.full_content, result.total_pages

                elif strategy == ExtractionStrategy.HYBRID:
                    from core.smart_extraction import fast_extract
                    result = await fast_extract(str(file_path))
                    logger.info(f"   📖 Hybrid extraction (fast for most pages)")
                    logger.info(f"   Complex pages that could use Vision: {len(analysis.complex_page_numbers)}")
                    return result.full_content, result.total_pages

                elif strategy == ExtractionStrategy.FULL_VISION:
                    ocr_supported = {'ja', 'zh', 'zh-Hans', 'zh-Hant', 'ko', 'en', 'fr', 'de', 'es', 'vi'}
                    if source_lang and source_lang in ocr_supported and analysis.scanned_pages > 0:
                        logger.info(f"   🔤 Using PaddleOCR for {source_lang} scanned document (FREE)")
                        result = await smart_extract(
                            str(file_path),
                            source_lang=source_lang,
                            use_vision=False
                        )
                        logger.info(f"   ✅ OCR extracted {result.total_pages} pages")
                        logger.info(f"   📊 OCR confidence: {result.ocr_confidence:.1%}")
                        return result.content, result.total_pages
                    else:
                        # Vision path: return file path for orchestrator
                        logger.info(f"   🔍 Document requires Vision API (scanned/complex)")
                        return None, analysis.total_pages  # None signals "pass to orchestrator"

                else:  # OCR strategy
                    logger.info(f"   🔤 Using PaddleOCR extraction")
                    result = await smart_extract(
                        str(file_path),
                        source_lang=source_lang or 'en',
                        use_vision=False
                    )
                    logger.info(f"   ✅ OCR extracted {result.total_pages} pages")
                    logger.info(f"   📊 OCR confidence: {result.ocr_confidence:.1%}")
                    return result.content, result.total_pages

            # Map core ExtractionStrategy to EQS strategy names
            _STRATEGY_TO_EQS = {
                ExtractionStrategy.FAST_TEXT: EQSStrategy.TEXT,
                ExtractionStrategy.HYBRID: EQSStrategy.TEXT,  # hybrid uses text extraction
                ExtractionStrategy.FULL_VISION: EQSStrategy.VISION,
                ExtractionStrategy.OCR: EQSStrategy.OCR,
            }
            # Reverse: EQS strategy → core strategy for retry
            _EQS_TO_STRATEGY = {
                EQSStrategy.TEXT: ExtractionStrategy.FAST_TEXT,
                EQSStrategy.OCR: ExtractionStrategy.OCR,
                EQSStrategy.VISION: ExtractionStrategy.FULL_VISION,
            }

            # --- First extraction attempt ---
            text, total_pages = await _try_extract(analysis.strategy)

            if text is None:
                # FULL_VISION pass-through — can't score, return file path
                logger.info(f"   💰 Estimated savings: ${analysis.estimated_cost_vision:.2f}")
                return str(file_path)

            # --- EQS scoring + feedback loop ---
            try:
                eqs_strategy = _STRATEGY_TO_EQS.get(analysis.strategy, EQSStrategy.TEXT)
                fb = self._eqs_feedback.evaluate(
                    text=text,
                    strategy=eqs_strategy,
                    total_pages=total_pages,
                    expected_language=source_lang,
                    iteration=1,
                )
                logger.info(
                    "EQS: strategy=%s score=%.3f grade=%s action=%s",
                    eqs_strategy.value, fb.eqs_report.overall_score,
                    fb.eqs_report.grade, fb.action.value,
                )

                # Retry if score below threshold and there's a next strategy
                if fb.action == FeedbackAction.RETRY and fb.next_strategy:
                    retry_core = _EQS_TO_STRATEGY.get(fb.next_strategy)
                    if retry_core and retry_core != analysis.strategy:
                        logger.info(
                            "EQS retry: %s → %s (score %.3f < %.1f)",
                            getattr(analysis.strategy, 'value', analysis.strategy),
                            getattr(retry_core, 'value', retry_core),
                            fb.eqs_report.overall_score, self._eqs_feedback.min_score,
                        )
                        try:
                            retry_text, retry_pages = await _try_extract(retry_core)
                            if retry_text is not None:
                                fb2 = self._eqs_feedback.evaluate(
                                    text=retry_text,
                                    strategy=fb.next_strategy,
                                    total_pages=retry_pages,
                                    expected_language=source_lang,
                                    iteration=2,
                                )
                                logger.info(
                                    "EQS retry result: score=%.3f grade=%s",
                                    fb2.eqs_report.overall_score, fb2.eqs_report.grade,
                                )
                                # Use retry text if it scored better
                                if fb2.eqs_report.overall_score > fb.eqs_report.overall_score:
                                    text = retry_text
                                    fb = fb2
                                    logger.info("EQS: using retry result (better score)")
                                else:
                                    logger.info("EQS: keeping original (retry not better)")
                        except Exception as retry_exc:
                            logger.warning("EQS retry extraction failed: %s", retry_exc)

                # Store final EQS metadata
                self._last_eqs_report = {
                    "eqs_score": round(fb.eqs_report.overall_score, 4),
                    "eqs_grade": fb.eqs_report.grade,
                    "eqs_strategy_used": fb.strategy_used.value,
                    "eqs_recommendation": fb.eqs_report.recommendation,
                    "eqs_passed": fb.eqs_report.passed,
                    "eqs_retried": fb.iteration > 1,
                    "eqs_attempts": fb.iteration,
                }
            except Exception as eqs_exc:
                logger.warning("EQS scoring failed (non-blocking): %s", eqs_exc)
                self._last_eqs_report = None

            return text

        except ImportError as e:
            logger.warning(f"Smart extraction not available: {e}, using legacy")
            if use_vision:
                return str(file_path)
            else:
                return await self._extract_pdf_text_legacy(file_path)
        except (FileNotFoundError, OSError, ValueError, RuntimeError) as e:
            logger.error(f"Smart extraction failed: {e}, falling back")
            if use_vision:
                return str(file_path)
            else:
                return await self._extract_pdf_text_legacy(file_path)

    async def _extract_pdf_text_legacy(self, file_path: Path) -> str:
        """Legacy PDF text extraction (not recommended)."""
        try:
            import pymupdf as fitz  # PyMuPDF
            doc = fitz.open(str(file_path))
            text = ""
            for page in doc:
                text += page.get_text()
            doc.close()
            return text
        except ImportError:
            try:
                import pdfplumber
                with pdfplumber.open(str(file_path)) as pdf:
                    text = ""
                    for page in pdf.pages:
                        text += page.extract_text() or ""
                    return text
            except ImportError:
                raise RuntimeError("PyMuPDF or pdfplumber required for .pdf files")

    def get_output_path(self, job_id: str, format_type: str) -> Optional[Path]:
        """Get output file path."""
        job = self._jobs.get(job_id)
        if not job or not job.get("output_paths"):
            return None

        path_str = job["output_paths"].get(format_type)
        if path_str:
            path = Path(path_str)
            # Handle relative paths - resolve from project root
            if not path.is_absolute():
                path = self.base_dir / path
            if path.exists():
                return path

        return None

    async def import_editorial_revision(self, job_id: str, uploaded_zip: bytes) -> Dict[str, Any]:
        """Render a reviewed editorial bundle without invoking a language model.

        The downloaded archive stored on this job is the immutable provenance
        reference.  The uploaded ZIP may only replace its manuscript files;
        original outputs stay in place and every accepted import gets a fresh
        revision directory and output keys.
        """
        job = self._jobs.get(job_id)
        if not job:
            raise EditorialImportError("Job not found")
        if job.get("status") != JobStatusV2.COMPLETE:
            raise EditorialImportError("Only completed jobs can receive an editorial revision")

        reference_path = self.get_output_path(job_id, "editorial")
        if not reference_path or reference_path.suffix.lower() != ".zip":
            raise EditorialImportError("This job has no server editorial bundle to validate against")
        server_zip = await run_blocking(reference_path.read_bytes)
        revision = await run_blocking(validate_editorial_revision, server_zip, uploaded_zip)

        revision_token = f"{datetime.now().strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:8]}"
        revision_dir = self.output_dir / job_id / "editorial-revisions" / revision_token
        await run_blocking(revision_dir.mkdir, parents=True, exist_ok=False)
        base_name = f"{job_id}_editorial_{revision_token}"
        markdown_path = revision_dir / f"{base_name}.md"
        await run_blocking(markdown_path.write_text, revision.markdown, encoding="utf-8")

        dna = job.get("dna")
        title = getattr(dna, "title", "") if dna is not None else ""
        author = getattr(dna, "author", "") if dna is not None else ""
        if isinstance(dna, dict):
            title = dna.get("title", title)
            author = dna.get("author", author)
        title = title or Path(job.get("source_file", "Document")).stem or "Document"
        author = author or "Unknown"
        language = job.get("target_language") or "vi"
        docx_template = job.get("docx_template") or "ebook"
        if docx_template == "auto":
            docx_template = "ebook"
        cover_template = job.get("cover_template") or None
        cover_image = job.get("cover_image") or None

        from core_v2.output_converter import OutputConverter

        converter = OutputConverter(temp_dir=revision_dir / "converter-tmp")
        epub_path = revision_dir / f"{base_name}.epub"
        try:
            produced_epub = await converter.convert_markdown_to_epub_professional(
                revision.markdown, epub_path, title=title, author=author,
                language=language, cover_template=cover_template, cover_image=cover_image,
            )
            if not Path(produced_epub).is_file():
                raise RuntimeError("EPUB renderer did not create an output file")
        except Exception:
            # The immutable original output paths are deliberately not changed
            # when a revision cannot be rendered.
            raise

        result_paths: Dict[str, str] = {
            f"editorial_revision_{revision_token}_md": str(markdown_path),
            f"editorial_revision_{revision_token}_epub": str(epub_path),
        }
        report_path = revision_dir / f"{base_name}_review.json"
        await run_blocking(report_path.write_text,
                          json.dumps(revision.consistency, ensure_ascii=False, indent=2), encoding="utf-8")
        result_paths[f"editorial_revision_{revision_token}_json"] = str(report_path)
        warnings = list(revision.warnings)
        try:
            docx_path = revision_dir / f"{base_name}.docx"
            produced_docx = await converter.convert_markdown_to_docx_professional(
                revision.markdown, docx_path, template=docx_template,
                title=title, author=author, language=language,
                cover_template=cover_template, cover_image=cover_image,
            )
            if Path(produced_docx).is_file():
                result_paths[f"editorial_revision_{revision_token}_docx"] = str(produced_docx)
            else:
                warnings.append("DOCX revision was not produced; EPUB and Markdown are available.")
        except Exception as exc:
            logger.warning("[%s] Editorial revision DOCX render failed: %s", job_id, exc)
            warnings.append("DOCX revision could not be rendered; EPUB and Markdown are available.")

        revision_metadata = {
            "id": revision_token,
            "imported_at": datetime.now().isoformat(),
            "segments": len(revision.segment_ids),
            "paths": result_paths,
            "warnings": warnings,
        }
        persisted = await run_blocking(self._repo.append_editorial_revision, job_id, result_paths, revision_metadata)
        job.update(persisted)

        return {
            "revision_id": revision_token,
            "output_paths": result_paths,
            "warnings": warnings,
            "segments": len(revision.segment_ids),
        }

    # ==================== PROFILES ====================

    def get_profiles(self) -> List[PublishingProfileResponse]:
        """Get all publishing profiles."""
        profiles = []
        for profile_id in list_profiles():
            profile = get_profile(profile_id)
            if profile:
                profiles.append(PublishingProfileResponse(
                    id=profile.id,
                    name=profile.name,
                    description=profile.description,
                    output_format=profile.output_format,
                    style_guide=profile.style_guide,
                    special_instructions=profile.special_instructions,
                ))
        return profiles

    def get_profile_by_id(self, profile_id: str) -> Optional[PublishingProfileResponse]:
        """Get specific profile."""
        profile = get_profile(profile_id)
        if not profile:
            return None

        return PublishingProfileResponse(
            id=profile.id,
            name=profile.name,
            description=profile.description,
            output_format=profile.output_format,
            style_guide=profile.style_guide,
            special_instructions=profile.special_instructions,
        )

    # ==================== CACHE MANAGEMENT ====================

    def clear_cache(self) -> int:
        """
        Clear all cached jobs.

        Returns number of jobs cleared.
        """
        count = len(self._jobs)

        # Cancel running tasks
        for job_id, task in list(self._job_tasks.items()):
            if not task.done():
                task.cancel()
                logger.info(f"Cancelled task for job {job_id}")

        # Delete from database
        for job_id in list(self._jobs.keys()):
            self._repo.delete(job_id)

        # Clear storage
        self._jobs.clear()
        self._job_tasks.clear()
        self._last_db_update.clear()

        # Clear output files
        if self.output_dir.exists():
            for item in self.output_dir.iterdir():
                try:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
                except OSError as e:
                    logger.warning(f"Failed to delete {item}: {e}")

        # Clear upload files
        if self.upload_dir.exists():
            for item in self.upload_dir.iterdir():
                try:
                    item.unlink(missing_ok=True)
                except OSError as e:
                    logger.warning(f"Failed to delete {item}: {e}")

        logger.info(f"Cache cleared: {count} jobs removed")
        return count

    def clear_job(self, job_id: str) -> bool:
        """Clear specific job from cache and database."""
        # Cancel task if running
        if job_id in self._job_tasks:
            task = self._job_tasks[job_id]
            if not task.done():
                task.cancel()
            del self._job_tasks[job_id]

        # Remove from database
        deleted = self._repo.delete(job_id)

        # Remove from memory
        if job_id in self._jobs:
            del self._jobs[job_id]

        if job_id in self._last_db_update:
            del self._last_db_update[job_id]

        if deleted:
            logger.info(f"Job {job_id} cleared from cache and database")
            return True

        return False

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        running = 0
        completed = 0
        failed = 0

        for job in self._jobs.values():
            status = job.get("status")
            if status:
                status_val = status.value if hasattr(status, 'value') else str(status)
                if status_val == "complete":
                    completed += 1
                elif status_val == "failed":
                    failed += 1
                elif status_val not in ["complete", "failed", "cancelled"]:
                    running += 1

        return {
            "total_jobs": len(self._jobs),
            "running_jobs": running,
            "completed_jobs": completed,
            "failed_jobs": failed,
            "output_dir": str(self.output_dir),
            "upload_dir": str(self.upload_dir),
        }

    # ==================== JOB CLEANUP ====================

    MAX_MEMORY_JOBS = 200  # Max jobs kept in memory
    JOB_TTL_HOURS = 72  # Jobs older than this are evicted from memory

    def cleanup_old_jobs(self) -> int:
        """
        Evict completed/failed jobs older than TTL from memory.
        Jobs remain in the database for historical queries.
        Returns number of jobs evicted.
        """
        now = time.time()
        ttl_seconds = self.JOB_TTL_HOURS * 3600
        evicted = 0

        for job_id in list(self._jobs.keys()):
            job = self._jobs[job_id]
            status = job.get("status")
            status_val = status.value if hasattr(status, "value") else str(status)

            # Only evict completed/failed/cancelled jobs
            if status_val not in ("complete", "failed", "cancelled"):
                continue

            job_start = job.get("job_start_time", 0)
            if job_start and (now - job_start) > ttl_seconds:
                del self._jobs[job_id]
                self._job_tasks.pop(job_id, None)
                self._last_db_update.pop(job_id, None)
                evicted += 1

        # If still over capacity, evict oldest completed jobs
        if len(self._jobs) > self.MAX_MEMORY_JOBS:
            completed_jobs = [
                (jid, j.get("job_start_time", 0))
                for jid, j in self._jobs.items()
                if (j.get("status", "").value if hasattr(j.get("status", ""), "value") else str(j.get("status", "")))
                in ("complete", "failed", "cancelled")
            ]
            completed_jobs.sort(key=lambda x: x[1])  # oldest first
            excess = len(self._jobs) - self.MAX_MEMORY_JOBS
            for jid, _ in completed_jobs[:excess]:
                del self._jobs[jid]
                self._job_tasks.pop(jid, None)
                self._last_db_update.pop(jid, None)
                evicted += 1

        if evicted > 0:
            logger.info(f"Job cleanup: evicted {evicted} old jobs from memory (remaining: {len(self._jobs)})")

        return evicted

    # ==================== HEALTH ====================

    def health_check(self) -> Dict[str, Any]:
        """Check service health."""
        return {
            "status": "healthy",
            "version": "2.0.0",
            "dependencies": {
                "pandoc": shutil.which("pandoc") is not None,
                "pdflatex": shutil.which("pdflatex") is not None,
                "anthropic": True,  # Will init on first use
            }
        }


# ==================== SINGLETON ====================

_service: Optional[APSV2Service] = None


def get_v2_service() -> APSV2Service:
    """Get or create service singleton."""
    global _service
    if _service is None:
        _service = APSV2Service()
    return _service
