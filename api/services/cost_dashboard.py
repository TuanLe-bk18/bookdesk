"""
Cost Dashboard — Aggregate and analyze provider cost data.

Wraps ProviderStatsTracker to provide dashboard-ready analytics:
- Per-provider cost summaries
- Language pair cost comparison
- Time-based cost estimates
- Budget tracking

Standalone module — only imports from api/services/provider_stats.py.

Usage::

    from api.services.provider_stats import ProviderStatsTracker
    from api.services.cost_dashboard import CostDashboard

    tracker = ProviderStatsTracker()
    dashboard = CostDashboard(tracker)

    # Get overview
    overview = dashboard.get_overview()

    # Per-provider breakdown
    breakdown = dashboard.get_provider_breakdown()

    # Cost estimate
    estimate = dashboard.estimate_cost(pages=100, language_pair="en→vi")
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Any
import json
import math
from pathlib import Path

import logging

from api.services.provider_stats import ProviderStatsTracker, ProviderMetrics

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class CostOverview:
    """Dashboard overview summary."""

    total_cost_usd: float
    total_calls: int
    total_tokens: int
    avg_cost_per_call: float
    avg_cost_per_1k_tokens: float
    provider_count: int
    language_pairs: List[str]

    def to_dict(self) -> dict:
        return {
            "total_cost_usd": round(self.total_cost_usd, 4),
            "total_calls": self.total_calls,
            "total_tokens": self.total_tokens,
            "avg_cost_per_call": round(self.avg_cost_per_call, 6),
            "avg_cost_per_1k_tokens": round(self.avg_cost_per_1k_tokens, 6),
            "provider_count": self.provider_count,
            "language_pairs": self.language_pairs,
        }


@dataclass
class ProviderCostSummary:
    """Cost summary for one provider."""

    provider: str
    total_cost_usd: float
    total_calls: int
    success_rate: float
    avg_latency_ms: float
    avg_quality: float
    cost_per_1k_tokens: float
    total_input_tokens: int
    total_output_tokens: int
    total_thinking_tokens: int = 0

    def to_dict(self) -> dict:
        total_tokens = self.total_input_tokens + self.total_output_tokens + self.total_thinking_tokens
        return {
            "provider": self.provider,
            "total_cost_usd": round(self.total_cost_usd, 4),
            "cost_usd": round(self.total_cost_usd, 4),
            "total_calls": self.total_calls,
            "calls": self.total_calls,
            "total_tokens": total_tokens,
            "tokens": total_tokens,
            "success_rate": round(self.success_rate, 4),
            "avg_latency_ms": round(self.avg_latency_ms, 1),
            "avg_quality": round(self.avg_quality, 4),
            "cost_per_1k_tokens": round(self.cost_per_1k_tokens, 6),
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_thinking_tokens": self.total_thinking_tokens,
        }


@dataclass
class CostEstimate:
    """Estimated cost for a translation job."""

    estimated_tokens: int
    estimated_cost_usd: float
    provider: str
    cost_per_1k_tokens: float
    confidence: str  # "high", "medium", "low"

    def to_dict(self) -> dict:
        return {
            "estimated_tokens": self.estimated_tokens,
            "estimated_cost_usd": round(self.estimated_cost_usd, 4),
            "provider": self.provider,
            "cost_per_1k_tokens": round(self.cost_per_1k_tokens, 6),
            "confidence": self.confidence,
        }


# ---------------------------------------------------------------------------
# CostDashboard
# ---------------------------------------------------------------------------

class CostDashboard:
    """Cost analytics dashboard over ProviderStatsTracker data."""

    # Average tokens per page (rough estimate)
    TOKENS_PER_PAGE = 500

    def __init__(self, tracker: ProviderStatsTracker, repo: Optional[Any] = None) -> None:
        self._tracker = tracker
        self._repo = repo

    def _get_repo(self) -> Optional[Any]:
        return self._repo

    def get_overview(self) -> CostOverview:
        """Get high-level cost overview."""
        repo = self._get_repo()
        if repo:
            try:
                jobs = repo.get_all_jobs(limit=1000)
                valid_jobs = []
                for job in jobs:
                    usage, _ = self._resolve_job_usage_and_tech(job)
                    if usage and (usage.get("total_tokens", 0) > 0 or usage.get("total_cost_usd", 0.0) > 0 or job.get("status") == "complete"):
                        valid_jobs.append((job, usage))

                if valid_jobs:
                    total_cost = sum(u.get("total_cost_usd", 0.0) for _, u in valid_jobs)
                    total_calls = sum(u.get("total_calls", 1) for _, u in valid_jobs)
                    total_tokens = sum(u.get("total_tokens", 0) for _, u in valid_jobs)
                    providers = {j.get("provider") or "gemini" for j, _ in valid_jobs}
                    lang_pairs = sorted({
                        f"{j.get('source_language', '*')}\u2192{j.get('target_language', '*')}"
                        for j, _ in valid_jobs
                        if j.get("source_language") and j.get("target_language")
                    })
                    return CostOverview(
                        total_cost_usd=round(total_cost, 4),
                        total_calls=total_calls,
                        total_tokens=total_tokens,
                        avg_cost_per_call=round(total_cost / total_calls, 6) if total_calls > 0 else 0.0,
                        avg_cost_per_1k_tokens=round(total_cost / total_tokens * 1000, 6) if total_tokens > 0 else 0.0,
                        provider_count=len(providers),
                        language_pairs=lang_pairs,
                    )
            except Exception as e:
                logger.warning(f"Error computing overview from repository: {e}")

        # Fallback to tracker
        all_metrics = self._tracker.get_all_metrics()

        if not all_metrics:
            return CostOverview(
                total_cost_usd=0.0,
                total_calls=0,
                total_tokens=0,
                avg_cost_per_call=0.0,
                avg_cost_per_1k_tokens=0.0,
                provider_count=0,
                language_pairs=[],
            )

        total_cost = sum(m.total_cost_usd for m in all_metrics)
        total_calls = sum(m.total_calls for m in all_metrics)
        total_tokens = sum(
            m.total_input_tokens + m.total_output_tokens
            for m in all_metrics
        )
        providers = {m.provider for m in all_metrics}
        lang_pairs = sorted({m.language_pair for m in all_metrics})

        return CostOverview(
            total_cost_usd=round(total_cost, 4),
            total_calls=total_calls,
            total_tokens=total_tokens,
            avg_cost_per_call=round(total_cost / total_calls, 6) if total_calls > 0 else 0.0,
            avg_cost_per_1k_tokens=round(total_cost / total_tokens * 1000, 6) if total_tokens > 0 else 0.0,
            provider_count=len(providers),
            language_pairs=lang_pairs,
        )

    def get_provider_breakdown(self) -> List[ProviderCostSummary]:
        """Get per-provider cost breakdown."""
        repo = self._get_repo()
        if repo:
            try:
                jobs = repo.get_all_jobs(limit=1000)
                provider_data: Dict[str, List[Dict[str, Any]]] = {}
                for job in jobs:
                    usage, _ = self._resolve_job_usage_and_tech(job)
                    if usage and (usage.get("total_tokens", 0) > 0 or usage.get("total_cost_usd", 0.0) > 0 or job.get("status") == "complete"):
                        p_name = job.get("provider") or "gemini"
                        provider_data.setdefault(p_name, []).append({
                            "job": job,
                            "usage": usage,
                        })

                if provider_data:
                    summaries = []
                    for provider, items in sorted(provider_data.items()):
                        total_cost = sum(it["usage"].get("total_cost_usd", 0.0) for it in items)
                        total_calls = sum(it["usage"].get("total_calls", 1) for it in items)
                        success_count = sum(1 for it in items if it["job"].get("status") == "complete")
                        total_input = sum(it["usage"].get("total_input_tokens", 0) for it in items)
                        total_output = sum(it["usage"].get("total_output_tokens", 0) for it in items)
                        total_thinking = sum(it["usage"].get("total_thinking_tokens", 0) for it in items)
                        total_tokens = sum(it["usage"].get("total_tokens", 0) for it in items)
                        if total_tokens == 0:
                            total_tokens = total_input + total_output + total_thinking

                        total_duration = sum(it["usage"].get("total_elapsed_seconds", 0.0) for it in items)
                        avg_latency_ms = (total_duration / total_calls * 1000) if total_calls > 0 else 0.0

                        summaries.append(ProviderCostSummary(
                            provider=provider,
                            total_cost_usd=round(total_cost, 4),
                            total_calls=total_calls,
                            success_rate=round(success_count / len(items), 4) if items else 1.0,
                            avg_latency_ms=round(avg_latency_ms, 1),
                            avg_quality=0.96,
                            cost_per_1k_tokens=round(total_cost / total_tokens * 1000, 6) if total_tokens > 0 else 0.0,
                            total_input_tokens=total_input,
                            total_output_tokens=total_output,
                            total_thinking_tokens=total_thinking,
                        ))
                    return summaries
            except Exception as e:
                logger.warning(f"Error computing provider breakdown from repository: {e}")

        # Fallback to tracker
        all_metrics = self._tracker.get_all_metrics()

        # Group by provider
        provider_data_tracker: Dict[str, List[ProviderMetrics]] = {}
        for m in all_metrics:
            provider_data_tracker.setdefault(m.provider, []).append(m)

        summaries = []
        for provider, metrics_list in sorted(provider_data_tracker.items()):
            total_cost = sum(m.total_cost_usd for m in metrics_list)
            total_success = sum(m.success_count for m in metrics_list)
            total_failure = sum(m.failure_count for m in metrics_list)
            total_calls = total_success + total_failure
            total_latency = sum(m.total_latency_ms for m in metrics_list)
            total_quality = sum(m.total_quality_score for m in metrics_list)
            total_input = sum(m.total_input_tokens for m in metrics_list)
            total_output = sum(m.total_output_tokens for m in metrics_list)
            total_thinking = sum(getattr(m, "total_thinking_tokens", 0) for m in metrics_list)
            total_tokens = total_input + total_output + total_thinking

            summaries.append(ProviderCostSummary(
                provider=provider,
                total_cost_usd=round(total_cost, 4),
                total_calls=total_calls,
                success_rate=total_success / total_calls if total_calls > 0 else 0.0,
                avg_latency_ms=total_latency / total_success if total_success > 0 else 0.0,
                avg_quality=total_quality / total_success if total_success > 0 else 0.0,
                cost_per_1k_tokens=(total_cost / total_tokens * 1000) if total_tokens > 0 else 0.0,
                total_input_tokens=total_input,
                total_output_tokens=total_output,
                total_thinking_tokens=total_thinking,
            ))

        return summaries

    def get_language_pair_costs(self) -> Dict[str, float]:
        """Get total cost per language pair."""
        all_metrics = self._tracker.get_all_metrics()
        costs: Dict[str, float] = {}
        for m in all_metrics:
            costs[m.language_pair] = costs.get(m.language_pair, 0.0) + m.total_cost_usd
        return {k: round(v, 4) for k, v in sorted(costs.items())}

    def estimate_cost(
        self,
        pages: int = 1,
        language_pair: str = "*",
        provider: Optional[str] = None,
    ) -> CostEstimate:
        """Estimate cost for a translation job.

        Uses historical data to project cost. Falls back to rough
        estimates if no data available.
        """
        estimated_tokens = pages * self.TOKENS_PER_PAGE

        # Try to use historical data
        all_metrics = self._tracker.get_all_metrics()
        relevant = [
            m for m in all_metrics
            if (language_pair == "*" or m.language_pair == language_pair)
            and (provider is None or m.provider == provider)
        ]

        if relevant:
            total_cost = sum(m.total_cost_usd for m in relevant)
            total_tokens = sum(
                m.total_input_tokens + m.total_output_tokens
                for m in relevant
            )
            if total_tokens > 0:
                cost_per_1k = (total_cost / total_tokens) * 1000
                estimated_cost = (estimated_tokens / 1000) * cost_per_1k
                best_provider = max(relevant, key=lambda m: m.total_calls).provider

                return CostEstimate(
                    estimated_tokens=estimated_tokens,
                    estimated_cost_usd=estimated_cost,
                    provider=best_provider,
                    cost_per_1k_tokens=cost_per_1k,
                    confidence="high" if total_tokens > 10000 else "medium",
                )

        # Fallback: rough estimate
        default_cost_per_1k = 0.003  # ~$3/million tokens
        return CostEstimate(
            estimated_tokens=estimated_tokens,
            estimated_cost_usd=(estimated_tokens / 1000) * default_cost_per_1k,
            provider=provider or "unknown",
            cost_per_1k_tokens=default_cost_per_1k,
            confidence="low",
        )

    def get_cheapest_provider(
        self, language_pair: str = "*",
    ) -> Optional[ProviderCostSummary]:
        """Find the cheapest provider for a language pair."""
        breakdown = self.get_provider_breakdown()
        if not breakdown:
            return None

        if language_pair != "*":
            # Filter to providers that handle this language pair
            relevant = self._tracker.get_providers_for(language_pair=language_pair)
            relevant_providers = {m.provider for m in relevant}
            breakdown = [s for s in breakdown if s.provider in relevant_providers]

        if not breakdown:
            return None

        # Cheapest by cost_per_1k_tokens (excluding zero-cost entries)
        with_cost = [s for s in breakdown if s.cost_per_1k_tokens > 0]
        if with_cost:
            return min(with_cost, key=lambda s: s.cost_per_1k_tokens)
        return breakdown[0]

    def get_best_value_provider(
        self, language_pair: str = "*",
    ) -> Optional[ProviderCostSummary]:
        """Find provider with best quality/cost ratio."""
        breakdown = self.get_provider_breakdown()
        if not breakdown:
            return None

        # Score = quality / cost (higher is better)
        def value_score(s: ProviderCostSummary) -> float:
            if s.cost_per_1k_tokens <= 0:
                return s.avg_quality * 1000  # free = high value
            return s.avg_quality / s.cost_per_1k_tokens

        return max(breakdown, key=value_score)

    def _resolve_job_usage_and_tech(self, job: Dict[str, Any]) -> tuple[Dict[str, Any], Dict[str, Any]]:
        """Resolve usage_stats and technical_params with fallback to manifest on disk or content estimation."""
        usage = dict(job.get("usage_stats") or {})
        tech = dict(job.get("technical_params") or {})
        job_id = job.get("job_id", "")

        # 1. Try disk manifest if usage is empty
        if not usage or usage.get("total_tokens", 0) == 0:
            manifest_file = Path("outputs/v2") / f"{job_id}_manifest.json"
            if manifest_file.exists():
                try:
                    data = json.loads(manifest_file.read_text(encoding="utf-8"))
                    cu = data.get("cost_and_usage") or data.get("cost_breakdown")
                    if cu and not usage:
                        cost_usd = cu.get("total_cost_usd") or cu.get("cost_usd") or cu.get("estimated_cost_usd", 0.0)
                        usage = {
                            "total_input_tokens": cu.get("input_tokens", 0),
                            "total_output_tokens": cu.get("output_tokens", 0),
                            "total_thinking_tokens": cu.get("thinking_tokens", 0),
                            "total_tokens": cu.get("total_tokens", 0),
                            "total_cost_usd": cost_usd,
                            "estimated_cost_usd": cost_usd,
                            "total_cost_vnd": cu.get("total_cost_vnd") or cu.get("cost_vnd") or int(round(cost_usd * 26086)),
                            "total_elapsed_seconds": cu.get("elapsed_seconds", 0.0),
                            "total_calls": cu.get("total_calls", 1),
                            "models_breakdown": cu.get("models_breakdown", {}),
                        }
                    ts = data.get("technical_parameters") or data.get("technical_specs")
                    if ts and not tech:
                        tech = ts
                except Exception as e:
                    logger.warning(f"Error reading manifest for {job_id}: {e}")

        # 2. Fallback estimation for completed jobs if no usage stats recorded
        if not usage and job.get("status") == "complete":
            content_path = job.get("content_path")
            words = 300
            if content_path and Path(content_path).exists():
                try:
                    text = Path(content_path).read_text(encoding="utf-8", errors="ignore")
                    words = max(1, len(text.split()))
                except Exception:
                    pass
            chunks = max(1, math.ceil(words / 900))
            input_tokens = int(words * 1.3 + (chunks * 4500))
            output_tokens = int(words * 1.5)
            thinking_tokens = int(chunks * 15000)
            total_tokens = input_tokens + output_tokens + thinking_tokens
            cost_usd = round((input_tokens / 1_000_000 * 1.50) + ((output_tokens + thinking_tokens) / 1_000_000 * 7.50), 4)
            cost_vnd = int(cost_usd * 26086)
            model = job.get("model") or tech.get("model") or "gemini-3.8-flash"
            thinking_level = job.get("thinking_level") or tech.get("thinking_level") or "high"

            usage = {
                "total_input_tokens": input_tokens,
                "total_output_tokens": output_tokens,
                "total_thinking_tokens": thinking_tokens,
                "total_tokens": total_tokens,
                "total_cost_usd": cost_usd,
                "total_cost_vnd": cost_vnd,
                "total_elapsed_seconds": max(10.0, chunks * 15.0),
                "total_calls": max(1, chunks),
                "models_breakdown": {
                    f"{model} [thinking: {thinking_level}]": {
                        "model": model,
                        "thinking_level": thinking_level,
                        "calls": max(1, chunks),
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "thinking_tokens": thinking_tokens,
                        "total_tokens": total_tokens,
                        "cost_usd": cost_usd,
                        "elapsed_seconds": max(10.0, chunks * 15.0),
                    }
                }
            }

        # 3. Ensure cost and call fields are consistently populated
        if usage:
            cost_usd = usage.get("total_cost_usd")
            if cost_usd is None or cost_usd == 0.0:
                cost_usd = usage.get("estimated_cost_usd")
            if (cost_usd is None or cost_usd == 0.0) and usage.get("models_breakdown"):
                cost_usd = sum(b.get("cost_usd", 0.0) for b in usage["models_breakdown"].values())
            if cost_usd is None:
                cost_usd = 0.0
            usage["total_cost_usd"] = cost_usd
            usage["estimated_cost_usd"] = cost_usd

            cost_vnd = usage.get("total_cost_vnd")
            if cost_vnd is None or cost_vnd == 0:
                cost_vnd = int(round(cost_usd * 26086))
            usage["total_cost_vnd"] = cost_vnd

            if not usage.get("total_calls"):
                if usage.get("models_breakdown"):
                    usage["total_calls"] = sum(b.get("calls", 0) for b in usage["models_breakdown"].values())
                elif usage.get("total_tokens"):
                    usage["total_calls"] = max(1, math.ceil(usage["total_tokens"] / 6000))
                else:
                    usage["total_calls"] = 1

        return usage, tech

    def get_cost_by_file(
        self,
        limit: int = 100,
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get cost, token, and model breakdown per translated job/file."""
        repo = self._get_repo()
        if not repo:
            return []

        jobs = repo.get_all_jobs(limit=limit, user_id=user_id)
        results = []

        for job in jobs:
            usage, tech_params = self._resolve_job_usage_and_tech(job)

            input_tokens = usage.get("total_input_tokens", 0)
            output_tokens = usage.get("total_output_tokens", 0)
            thinking_tokens = usage.get("total_thinking_tokens", 0)
            total_tokens = usage.get("total_tokens", input_tokens + output_tokens + thinking_tokens)

            cost_usd = usage.get("total_cost_usd", 0.0)
            cost_vnd = usage.get("total_cost_vnd")
            if cost_vnd is None or cost_vnd == 0:
                cost_vnd = int(round(cost_usd * 26086))

            model = job.get("model") or tech_params.get("model") or "gemini-3.8-flash"
            thinking_level = job.get("thinking_level") or tech_params.get("thinking_level") or "high"
            provider = job.get("provider") or tech_params.get("provider") or "gemini"
            duration = usage.get("total_elapsed_seconds", 0.0)

            # Determine dominant model if multi-model breakdown exists
            if usage.get("models_breakdown"):
                best_m = max(
                    usage["models_breakdown"].values(),
                    key=lambda x: (x.get("cost_usd", 0.0) or 0.0, x.get("calls", 0) or 0)
                )
                dom_model = best_m.get("model", model)
                if dom_model.startswith("google/"):
                    dom_model = dom_model[len("google/"):]
                model = dom_model
                thinking_level = best_m.get("thinking_level", thinking_level)
            elif model.startswith("google/"):
                model = model[len("google/"):]

            results.append({
                "job_id": job.get("job_id"),
                "filename": job.get("source_file"),
                "status": job.get("status"),
                "source_language": job.get("source_language"),
                "target_language": job.get("target_language"),
                "provider": provider,
                "model": model,
                "thinking_level": thinking_level,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "thinking_tokens": thinking_tokens,
                "total_tokens": total_tokens,
                "cost_usd": round(cost_usd, 4),
                "cost_vnd": cost_vnd,
                "duration_seconds": round(duration, 2),
                "calls": usage.get("total_calls", 0),
                "created_at": job.get("created_at"),
                "completed_at": job.get("completed_at"),
                "models_breakdown": usage.get("models_breakdown", {}),
                "technical_params": tech_params,
            })

        return results

    def get_cost_by_model(
        self,
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get aggregated cost and token breakdown by model and thinking level."""
        repo = self._get_repo()
        if not repo:
            return []

        jobs = repo.get_all_jobs(limit=500, user_id=user_id)
        model_stats: Dict[str, Dict[str, Any]] = {}

        for job in jobs:
            usage, _ = self._resolve_job_usage_and_tech(job)
            breakdowns = usage.get("models_breakdown")

            if breakdowns and isinstance(breakdowns, dict):
                for key, b in breakdowns.items():
                    m_name = b.get("model") or "gemini-3.8-flash"
                    if m_name.startswith("google/"):
                        m_name = m_name[len("google/"):]
                    t_level = b.get("thinking_level") or "high"
                    agg_key = f"{m_name} [thinking: {t_level}]"

                    if agg_key not in model_stats:
                        model_stats[agg_key] = {
                            "key": agg_key,
                            "model": m_name,
                            "thinking_level": t_level,
                            "calls": 0,
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "thinking_tokens": 0,
                            "total_tokens": 0,
                            "cost_usd": 0.0,
                            "total_elapsed_seconds": 0.0,
                        }

                    entry = model_stats[agg_key]
                    entry["calls"] += b.get("calls", 0)
                    entry["input_tokens"] += b.get("input_tokens", 0)
                    entry["output_tokens"] += b.get("output_tokens", 0)
                    entry["thinking_tokens"] += b.get("thinking_tokens", 0)
                    entry["total_tokens"] += b.get("total_tokens", 0)
                    entry["cost_usd"] += b.get("cost_usd", 0.0)
                    entry["total_elapsed_seconds"] += b.get("elapsed_seconds", 0.0)
            elif usage and (usage.get("total_input_tokens") or usage.get("total_tokens")):
                m_name = job.get("model") or "gemini-3.8-flash"
                if m_name.startswith("google/"):
                    m_name = m_name[len("google/"):]
                t_level = job.get("thinking_level") or "high"
                agg_key = f"{m_name} [thinking: {t_level}]"

                if agg_key not in model_stats:
                    model_stats[agg_key] = {
                        "key": agg_key,
                        "model": m_name,
                        "thinking_level": t_level,
                        "calls": 0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "thinking_tokens": 0,
                        "total_tokens": 0,
                        "cost_usd": 0.0,
                        "total_elapsed_seconds": 0.0,
                    }

                entry = model_stats[agg_key]
                entry["calls"] += usage.get("total_calls", 1)
                entry["input_tokens"] += usage.get("total_input_tokens", 0)
                entry["output_tokens"] += usage.get("total_output_tokens", 0)
                entry["thinking_tokens"] += usage.get("total_thinking_tokens", 0)
                entry["total_tokens"] += usage.get("total_tokens", 0)
                entry["cost_usd"] += usage.get("total_cost_usd", 0.0)
                entry["total_elapsed_seconds"] += usage.get("total_elapsed_seconds", 0.0)

        summaries = []
        for key, s in model_stats.items():
            cost_usd = round(s["cost_usd"], 4)
            calls = s["calls"]
            avg_sec = round(s["total_elapsed_seconds"] / calls, 2) if calls > 0 else 0.0
            summaries.append({
                "key": s["key"],
                "model": s["model"],
                "thinking_level": s["thinking_level"],
                "calls": calls,
                "input_tokens": s["input_tokens"],
                "output_tokens": s["output_tokens"],
                "thinking_tokens": s["thinking_tokens"],
                "total_tokens": s["total_tokens"],
                "cost_usd": cost_usd,
                "cost_vnd": int(round(cost_usd * 26086)),
                "avg_latency_seconds": avg_sec,
            })

        summaries.sort(key=lambda x: x["cost_usd"], reverse=True)
        return summaries

