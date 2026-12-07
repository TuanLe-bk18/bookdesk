"""
Unified LLM Client with Auto-Fallback
BookDesk

Features:
- Auto-fallback: If one provider fails, automatically switches to another
- Billing detection: Detects credit/billing errors
- Pre-validation: Tests API before starting jobs
- Vision support: Converts between Anthropic and OpenAI vision formats
- Unified interface: Works with all pipelines
"""

import os
import logging
import asyncio
import time
from datetime import datetime, timezone
from uuid import uuid4
from .cost_accounting import COST_BASIS, PRICING_VERSION, exchange_rate, normalize_usage, price_usage
from typing import Optional, Dict, List, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum

logger = logging.getLogger(__name__)


class ProviderStatus(Enum):
    """Provider availability status"""
    AVAILABLE = "available"
    NO_CREDIT = "no_credit"
    INVALID_KEY = "invalid_key"
    RATE_LIMITED = "rate_limited"
    ERROR = "error"
    NOT_CONFIGURED = "not_configured"


@dataclass
class ProviderHealth:
    """Health status of a provider"""
    provider: str
    status: ProviderStatus
    error: Optional[str] = None
    model: Optional[str] = None


@dataclass
class UsageStats:
    """Token and time usage statistics"""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    elapsed_seconds: float = 0.0
    provider: str = ""
    model: str = ""
    thinking_level: str = ""
    thinking_tokens: int = 0
    billing_mode: str = "api"
    project_id: str = ""
    cached_input_tokens: int = 0
    cache_write_input_tokens: int = 0
    region: str = "global"
    usage_missing: bool = False
    priced_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    recorded_price: Optional[Dict] = None
    call_id: str = field(default_factory=lambda: str(uuid4()))

    # Legacy/non-Google estimates. Current Gemini pricing is centralized in
    # cost_accounting.py, including caching, tiers and dated model discounts.
    COST_RATES = {
        "gpt-4o": (2.50, 10.00),
        "gpt-4o-mini": (0.15, 0.60),
        "claude-sonnet-4-20250514": (3.00, 15.00),
        "claude-sonnet-4-5-20250929": (3.00, 15.00),
        "claude-opus-4-6": (15.00, 75.00),
        "claude-haiku-4-5-20251001": (1.00, 5.00),
        "claude-3.5-sonnet": (3.00, 15.00),
        "deepseek-chat": (0.14, 0.28),
        "gemini-2.0-flash": (0.10, 0.40),
        "gemini-2.0-flash-exp": (0.10, 0.40),
        "gemini-1.5-pro": (1.25, 5.00),
        "gemini-1.5-flash": (0.075, 0.30),
    }

    @property
    def price(self) -> Dict:
        if self.recorded_price is not None:
            return self.recorded_price
        return price_usage(self.model, self.input_tokens,
            self.output_tokens + self.thinking_tokens, self.cached_input_tokens,
            self.billing_mode, self.region, self.priced_at, self.COST_RATES,
            cache_write_tokens=self.cache_write_input_tokens)

    @property
    def cost_usd(self) -> float:
        return self.price["cost_usd"]

    def to_dict(self) -> Dict:
        return {
            **self.price,
            "call_id": self.call_id,
            "priced_at": self.priced_at,
            "usage_missing": self.usage_missing,
            "cached_input_tokens": self.cached_input_tokens,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "total_tokens": self.total_tokens,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "cost_usd": self.cost_usd,
            "provider": self.provider,
            "model": self.model,
            "thinking_level": self.thinking_level,
            "billing_mode": self.billing_mode,
            "project_id": self.project_id,
        }


@dataclass
class CumulativeStats:
    """Cumulative statistics across multiple API calls"""
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_thinking_tokens: int = 0
    total_tokens: int = 0
    total_elapsed_seconds: float = 0.0
    total_calls: int = 0
    calls_by_provider: Dict[str, int] = field(default_factory=dict)
    models_breakdown: Dict[str, Dict] = field(default_factory=dict)

    total_cached_input_tokens: int = 0
    gross_cost_usd: float = 0.0
    model_discount_usd: float = 0.0
    recorded_cost_usd: float = 0.0
    historical_cost_unverified: bool = False
    pricing_unknown: bool = False

    @classmethod
    def from_dict(cls, data):
        from copy import deepcopy
        result = cls()
        for key in cls.__dataclass_fields__:
            if key in data:
                setattr(result, key, deepcopy(data[key]))
        result.recorded_cost_usd = float(data.get("total_cost_usd", data.get("estimated_cost_usd", 0)) or 0)
        result.historical_cost_unverified = bool(data.get("historical_cost_unverified") or (data and not data.get("pricing_version")))
        return result

    def get(self, key: str, default: Any = None) -> Any:
        """Dict compatibility fallback for legacy callers."""
        return self.to_dict().get(key, default)

    def __getitem__(self, key: str) -> Any:
        """Dict compatibility fallback for legacy callers."""
        return self.to_dict()[key]

    def add(self, stats: UsageStats):
        """Add stats from a single call"""
        price = stats.price
        self.recorded_cost_usd += price["cost_usd"]
        self.gross_cost_usd += price["gross_cost_usd"]
        self.model_discount_usd += price["model_discount_usd"]
        self.pricing_unknown |= price["pricing_unknown"] or stats.usage_missing
        self.total_cached_input_tokens += stats.cached_input_tokens
        self.total_input_tokens += stats.input_tokens
        self.total_output_tokens += stats.output_tokens
        self.total_thinking_tokens += stats.thinking_tokens
        self.total_tokens += stats.total_tokens
        self.total_elapsed_seconds += stats.elapsed_seconds
        self.total_calls += 1
        self.calls_by_provider[stats.provider] = self.calls_by_provider.get(stats.provider, 0) + 1

        # Per-model breakdown (including thinking level)
        m_key = stats.model or stats.provider or "unknown"
        if stats.thinking_level:
            m_key = f"{m_key} [thinking: {stats.thinking_level}]"
        if stats.billing_mode != "api":
            m_key += f" [{stats.billing_mode}]"
        if m_key not in self.models_breakdown:
            self.models_breakdown[m_key] = {
                "model": stats.model or "unknown",
                "provider": stats.provider,
                "thinking_level": stats.thinking_level,
                "billing_mode": stats.billing_mode,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "elapsed_seconds": 0.0,
            }
        mb = self.models_breakdown[m_key]
        mb["calls"] += 1
        mb["input_tokens"] += stats.input_tokens
        mb["output_tokens"] += stats.output_tokens
        mb["thinking_tokens"] += stats.thinking_tokens
        mb["total_tokens"] += stats.total_tokens
        mb["cost_usd"] += stats.cost_usd
        mb["cached_input_tokens"] = mb.get("cached_input_tokens", 0) + stats.cached_input_tokens
        mb["elapsed_seconds"] = round(mb["elapsed_seconds"] + stats.elapsed_seconds, 2)

    def estimate_cost(self, model: Optional[str] = None) -> float:
        """Sum original per-call prices, never reprice old requests on resume."""
        return self.recorded_cost_usd

    def to_dict(self) -> Dict:
        est_cost = self.estimate_cost()
        rate, rate_source = exchange_rate()
        return {
            "pricing_version": PRICING_VERSION,
            "cost_basis": COST_BASIS,
            "historical_cost_unverified": self.historical_cost_unverified,
            "pricing_unknown": self.pricing_unknown,
            "gross_cost_usd": self.gross_cost_usd,
            "model_discount_usd": self.model_discount_usd,
            "usd_to_vnd_rate": rate,
            "usd_to_vnd_rate_source": rate_source,
            "total_cached_input_tokens": self.total_cached_input_tokens,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "total_thinking_tokens": self.total_thinking_tokens,
            "total_tokens": self.total_tokens,
            "total_elapsed_seconds": round(self.total_elapsed_seconds, 2),
            "total_calls": self.total_calls,
            "calls_by_provider": self.calls_by_provider,
            "models_breakdown": self.models_breakdown,
            "estimated_cost_usd": est_cost,
            "total_cost_usd": est_cost,
            "total_cost_vnd": int(round(est_cost * rate)),
        }


class UsagePersistenceError(RuntimeError):
    """A local accounting failure must not trigger another paid provider call."""


class AllProvidersUnavailableError(Exception):
    """Raised when all providers are unavailable"""
    def __init__(self, statuses: Dict[str, ProviderHealth]):
        self.statuses = statuses
        messages = []
        for name, health in statuses.items():
            messages.append(f"{name}: {health.status.value}" + (f" - {health.error}" if health.error else ""))
        super().__init__(
            "All AI providers are unavailable!\n" +
            "\n".join(messages) +
            "\n\nPlease check your API keys and billing status."
        )


class _BenchedProviders:
    """A set-like *live view* over a client's TTL-benched providers.

    Preserves the historic ``_failed_providers`` contract — ``.add(p)``,
    ``p in ...``, iteration, ``len()`` — while routing everything through the
    TTL-aware bench so a transient failure no longer benches a provider for
    the whole process lifetime.
    """

    def __init__(self, client: "UnifiedLLMClient"):
        self._client = client

    def add(self, provider: str) -> None:
        self._client._bench_provider(provider)

    def discard(self, provider: str) -> None:
        self._client._benched_until.pop(provider, None)

    def __contains__(self, provider: object) -> bool:
        return isinstance(provider, str) and self._client._is_benched(provider)

    def __iter__(self):
        return iter([p for p in list(self._client._benched_until)
                     if self._client._is_benched(p)])

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __repr__(self) -> str:
        return f"_BenchedProviders({list(self)!r})"


class UnifiedLLMClient:
    """
    Unified LLM Client with automatic fallback between providers.

    Usage:
        client = UnifiedLLMClient()

        # Auto-selects best available provider
        response = await client.chat([{"role": "user", "content": "Hello"}])

        # Check provider status
        status = await client.get_provider_status()
    """

    # Billing/credit error patterns
    BILLING_ERROR_PATTERNS = [
        "credit balance is too low",
        "insufficient_quota",
        "billing",
        "exceeded your current quota",
        "account is not active",
        "payment required",
        "insufficient funds",
        "billing_hard_limit_reached",
    ]

    RATE_LIMIT_PATTERNS = [
        "rate_limit",
        "rate limit",
        "too many requests",
        "resource_exhausted",
        "quota_exceeded",
    ]

    INVALID_KEY_PATTERNS = [
        "invalid api key",
        "invalid_api_key",
        "authentication",
        "unauthorized",
        "api key not found",
        "incorrect api key",
    ]

    # Provider priority order (will try in this order)
    PROVIDER_ORDER = ["openai", "anthropic", "deepseek", "gemini"]

    # Vision provider priority (Claude Vision first, then OpenAI, then Gemini)
    VISION_PROVIDER_ORDER = ["anthropic", "openai", "gemini"]

    # Provider configurations (DEFAULTS).
    # Model IDs are overridable per-provider via environment variables so they
    # can be refreshed without code changes — see _build_provider_config().
    # Env vars: {ANTHROPIC,OPENAI,DEEPSEEK,GEMINI}_{TEXT,VISION}_MODEL
    PROVIDER_CONFIG = {
        "openai": {
            "env_key": "OPENAI_API_KEY",
            "text_model": "gpt-4o-mini",
            "vision_model": "gpt-4o",
            "text_model_env": "OPENAI_TEXT_MODEL",
            "vision_model_env": "OPENAI_VISION_MODEL",
        },
        "anthropic": {
            "env_key": "ANTHROPIC_API_KEY",
            # Refreshed from stale claude-sonnet-4-20250514 to the current
            # family the repo already uses in core/book_writer/prompts.py.
            "text_model": "claude-sonnet-4-5-20250929",
            "vision_model": "claude-sonnet-4-5-20250929",
            "text_model_env": "ANTHROPIC_TEXT_MODEL",
            "vision_model_env": "ANTHROPIC_VISION_MODEL",
        },
        "deepseek": {
            "env_key": "DEEPSEEK_API_KEY",
            "text_model": "deepseek-chat",
            "vision_model": None,  # DeepSeek doesn't support vision
            "text_model_env": "DEEPSEEK_TEXT_MODEL",
            "vision_model_env": None,
        },
        "gemini": {
            "env_key": "GOOGLE_API_KEY",
            # Stable GA baseline; overridden by GEMINI_TEXT_MODEL in .env (e.g. gemini-2.5-pro)
            "text_model": "gemini-2.0-flash",
            "vision_model": "gemini-2.0-flash",
            "text_model_env": "GEMINI_TEXT_MODEL",
            "vision_model_env": "GEMINI_VISION_MODEL",
            "fallback_models_env": "GEMINI_FALLBACK_MODELS",
        },
    }

    def __init__(
        self,
        preferred_provider: Optional[str] = None,
        api_key: Optional[str] = None,
        thinking_level: Optional[str] = None,
        model: Optional[str] = None,
        fallback_approval_callback: Optional[Any] = None,
        quota_wait_callback: Optional[Any] = None,
        usage_callback: Optional[Any] = None,
    ):
        """
        Initialize the unified client.

        Args:
            preferred_provider: Preferred provider to try first (optional)
            api_key: User-provided API key (overrides environment variable)
            thinking_level: Thinking level for reasoning models (e.g. 'high', 'medium', 'low', 'off')
            model: Model name override for the preferred provider (optional)
            fallback_approval_callback: Optional async callback when fallback model is needed
        """
        self._usage_persistence_failed = False
        self.usage_callback = usage_callback
        self.preferred_provider = preferred_provider or os.environ.get("PROVIDER")
        self._user_api_key = api_key  # User-provided key
        self.thinking_level = thinking_level or os.environ.get("GEMINI_THINKING_LEVEL", "high")
        self.fallback_approval_callback = fallback_approval_callback
        self._clients: Dict[str, Any] = {}
        self._provider_status: Dict[str, ProviderHealth] = {}
        self._current_provider: Optional[str] = None
        self._validated = False
        # Vertex AI configuration for Gemini provider
        self._use_vertex_ai = os.environ.get("USE_VERTEX_AI", "false").lower() in ("true", "1", "yes")
        self._vertex_project_id = os.environ.get("VERTEX_PROJECT_ID", "vipassana-1-497714")
        self._vertex_location = os.environ.get("VERTEX_LOCATION", "global")
        self._vertex_creds = None
        # Provider orders (env-overridable)
        env_order = [p.strip() for p in os.environ.get("PROVIDER_ORDER", "").split(",") if p.strip()]
        self.PROVIDER_ORDER = env_order if env_order else list(self.PROVIDER_ORDER)
        env_vision_order = [p.strip() for p in os.environ.get("VISION_PROVIDER_ORDER", "").split(",") if p.strip()]
        self.VISION_PROVIDER_ORDER = env_vision_order if env_vision_order else list(self.VISION_PROVIDER_ORDER)
        # Provider health with TTL: {provider: benched_until_epoch}.
        # A provider that hit a transient error is only skipped until the TTL
        # expires, instead of being benched for the whole process lifetime.
        self._benched_until: Dict[str, float] = {}
        # Back-compat set-like view (supports .add()/in/iter) over the TTL bench.
        self._failed_providers = _BenchedProviders(self)
        # Per-instance model registry (env-overridable). Falls back to the
        # class-level PROVIDER_CONFIG defaults.
        self.PROVIDER_CONFIG = self._build_provider_config()
        # Usage tracking
        self._cumulative_stats = CumulativeStats()
        self._job_start_time: Optional[float] = None
        from .gemini_access import GeminiAccessClient, load_access_config
        access = load_access_config()
        self._gemini_access = None
        if access.mode != "existing":
            self._gemini_access = GeminiAccessClient(access, api_key=api_key, on_wait=quota_wait_callback)
            if preferred_provider in (None, "auto"):
                self.preferred_provider = "gemini"
        if model:
            if self.preferred_provider in (None, "auto"):
                try:
                    target_prov = self.resolve_text_provider(
                        self.preferred_provider,
                        model,
                        os.environ.get("PROVIDER") or self.PROVIDER_ORDER[0],
                    )
                except ValueError:
                    target_prov = os.environ.get("PROVIDER") or self.PROVIDER_ORDER[0]
                if self.preferred_provider == "auto":
                    self.preferred_provider = target_prov
            else:
                target_prov = self.preferred_provider
            if target_prov in self.PROVIDER_CONFIG:
                self.PROVIDER_CONFIG[target_prov]["text_model"] = model
                if self.PROVIDER_CONFIG[target_prov].get("vision_model"):
                    self.PROVIDER_CONFIG[target_prov]["vision_model"] = model
        if self._gemini_access:
            if not model:
                self.PROVIDER_CONFIG["gemini"]["text_model"] = access.fallback_models[0]
            if access.mode == "antigravity":
                self.PROVIDER_CONFIG["gemini"]["text_model"] = access.antigravity_model

    @staticmethod
    def resolve_text_provider(provider=None, model=None, default="openai"):
        """Resolve explicit model selection consistently in preflight and jobs."""
        inferred = None
        for prefix, candidate in (("gemini-", "gemini"), ("claude-", "anthropic"),
                                  ("gpt-", "openai"), ("deepseek-", "deepseek")):
            if model and model.lower().startswith(prefix):
                inferred = candidate
                break
        explicit = provider if provider and provider != "auto" else None
        if explicit and inferred and explicit != inferred:
            raise ValueError("Selected model does not belong to selected provider")
        from .gemini_access import load_access_config
        managed = load_access_config().mode != "existing"
        resolved = explicit or inferred or ("gemini" if managed else default)
        if resolved not in UnifiedLLMClient.PROVIDER_CONFIG:
            raise ValueError("Unsupported translation provider")
        return resolved

    @classmethod
    def _build_provider_config(cls) -> Dict[str, Dict[str, Any]]:
        """Build the provider/model registry, applying env-var overrides.

        Each provider's text/vision model can be overridden via the env var
        named in its ``*_model_env`` entry (e.g. ``ANTHROPIC_TEXT_MODEL``),
        so operators can refresh model IDs without editing code.
        """
        config: Dict[str, Dict[str, Any]] = {}
        for provider, base in cls.PROVIDER_CONFIG.items():
            entry = dict(base)
            text_env = base.get("text_model_env")
            vision_env = base.get("vision_model_env")
            fallback_env = base.get("fallback_models_env")
            if text_env and os.environ.get(text_env):
                entry["text_model"] = os.environ[text_env].strip()
            if vision_env and os.environ.get(vision_env) and base.get("vision_model") is not None:
                entry["vision_model"] = os.environ[vision_env].strip()
            if fallback_env and os.environ.get(fallback_env):
                entry["fallback_models"] = [m.strip() for m in os.environ[fallback_env].split(",") if m.strip()]
            else:
                entry["fallback_models"] = []
            config[provider] = entry
        return config

    # --- Provider health TTL helpers -------------------------------------
    def _bench_provider(self, provider: Optional[str]) -> None:
        """Mark a provider as temporarily unavailable (TTL-based)."""
        if not provider:
            return
        ttl = float(os.environ.get("PROVIDER_HEALTH_TTL_SECONDS", "300"))
        self._benched_until[provider] = time.time() + ttl

    def _is_benched(self, provider: str) -> bool:
        """True if the provider is currently benched (TTL not yet expired)."""
        until = self._benched_until.get(provider)
        if until is None:
            return False
        if time.time() >= until:
            # TTL expired — give the provider another chance.
            self._benched_until.pop(provider, None)
            return False
        return True

    def _get_vertex_token(self) -> Optional[str]:
        """Get or refresh OAuth2 bearer token for Vertex AI from ADC."""
        try:
            # If GOOGLE_APPLICATION_CREDENTIALS points to a non-existent file, ignore it
            gac = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
            if gac and not os.path.exists(gac):
                del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]

            import google.auth
            import google.auth.transport.requests
            if not self._vertex_creds:
                creds, project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                self._vertex_creds = creds
                if not self._vertex_project_id and project:
                    self._vertex_project_id = project
            if not self._vertex_creds.valid or self._vertex_creds.expired:
                auth_req = google.auth.transport.requests.Request()
                self._vertex_creds.refresh(auth_req)
            return self._vertex_creds.token
        except Exception as e:
            logger.error(f"Failed to obtain Vertex AI credentials via ADC: {e}")
            return None

    def _get_api_key(self, provider: str) -> Optional[str]:
        """Get API key for a provider. User-provided key takes priority."""
        # If user provided an API key, use it for the preferred provider
        if self._user_api_key and provider == self.preferred_provider:
            return self._user_api_key

        if provider == "gemini" and self._use_vertex_ai:
            return self._get_vertex_token()

        # Otherwise, fall back to environment variable
        config = self.PROVIDER_CONFIG.get(provider)
        if not config:
            return None
        return os.environ.get(config["env_key"])

    def _classify_error(self, error: Exception) -> ProviderStatus:
        """Classify an error into a status type."""
        import re
        error_str = str(error).lower()

        if any(p in error_str for p in self.BILLING_ERROR_PATTERNS):
            return ProviderStatus.NO_CREDIT
        if bool(re.search(r"\b429\b", error_str)) or any(p in error_str for p in self.RATE_LIMIT_PATTERNS):
            return ProviderStatus.RATE_LIMITED
        if any(p in error_str for p in self.INVALID_KEY_PATTERNS):
            return ProviderStatus.INVALID_KEY
        return ProviderStatus.ERROR

    def _is_retryable_error(self, status: ProviderStatus) -> bool:
        """Check if we should FAIL OVER to another provider for this error.

        Note: RATE_LIMITED is handled separately with in-place backoff before
        (eventually) failing over, so it is intentionally excluded here.
        """
        return status in (
            ProviderStatus.NO_CREDIT,
            ProviderStatus.INVALID_KEY,
            ProviderStatus.ERROR,
        )

    @staticmethod
    def _backoff_delay(attempt: int, base: float = 2.0, cap: float = 60.0, min_delay: float = 1.5) -> float:
        """Exponential backoff with jitter and a minimum floor (seconds).

        attempt is 0-indexed. delay = random(floor, min(cap, base * 2**attempt)).
        The minimum floor prevents sub-second retries from immediately re-hitting
        rate limit windows, while jitter avoids thundering herds.
        """
        import random
        ceiling = min(cap, base * (2 ** attempt))
        floor = min(ceiling, max(min_delay, base / 2))
        return round(random.uniform(floor, ceiling), 3)

    async def _get_client(self, provider: str):
        """Get or create async client for a provider."""
        if provider == "gemini" and self._use_vertex_ai:
            token = self._get_vertex_token()
            if not token:
                raise ValueError("Could not acquire Vertex AI credentials from ADC")
            if provider in self._clients:
                self._clients[provider].api_key = token
                return self._clients[provider]

            from openai import AsyncOpenAI
            if self._vertex_location == "global":
                base_url = f"https://aiplatform.googleapis.com/v1beta1/projects/{self._vertex_project_id}/locations/global/endpoints/openapi"
            else:
                base_url = f"https://{self._vertex_location}-aiplatform.googleapis.com/v1beta1/projects/{self._vertex_project_id}/locations/{self._vertex_location}/endpoints/openapi"
            self._clients[provider] = AsyncOpenAI(
                api_key=token,
                max_retries=0,
                base_url=base_url
            )
            return self._clients[provider]

        if provider in self._clients:
            return self._clients[provider]

        api_key = self._get_api_key(provider)
        if not api_key:
            raise ValueError(f"API key not configured for {provider}")

        if provider == "openai":
            from openai import AsyncOpenAI
            self._clients[provider] = AsyncOpenAI(api_key=api_key)
        elif provider == "anthropic":
            from anthropic import AsyncAnthropic
            self._clients[provider] = AsyncAnthropic(api_key=api_key)
        elif provider == "deepseek":
            from openai import AsyncOpenAI
            self._clients[provider] = AsyncOpenAI(
                api_key=api_key,
                base_url="https://api.deepseek.com/v1"
            )
        elif provider == "gemini":
            from openai import AsyncOpenAI
            self._clients[provider] = AsyncOpenAI(
                api_key=api_key,
                max_retries=0,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
            )
        else:
            raise ValueError(f"Unknown provider: {provider}")

        return self._clients[provider]

    async def validate_provider(self, provider: str) -> ProviderHealth:
        """
        Test if a provider is available and working.

        Returns:
            ProviderHealth with status and any error message
        """
        if self._usage_persistence_failed:
            raise UsagePersistenceError("API consumption could not be persisted")
        start_time = time.time()
        if provider == "gemini" and self._gemini_access:
            error = self._gemini_access.readiness()
            if self._gemini_access.config.mode == "free" and self.PROVIDER_CONFIG["gemini"]["text_model"] not in self._gemini_access.config.fallback_models:
                error = "Choose one of the approved Free Tier Flash models"
            return ProviderHealth(provider=provider,
                status=ProviderStatus.NOT_CONFIGURED if error else ProviderStatus.AVAILABLE,
                error=error, model=self.PROVIDER_CONFIG["gemini"]["text_model"])

        # Check if API key is configured
        api_key = self._get_api_key(provider)
        if not api_key:
            return ProviderHealth(
                provider=provider,
                status=ProviderStatus.NOT_CONFIGURED,
                error="API key not set"
            )

        config = self.PROVIDER_CONFIG[provider]

        try:
            client = await self._get_client(provider)

            if provider == "anthropic":
                response = await client.messages.create(
                    model=config["text_model"],
                    max_tokens=10,
                    messages=[{"role": "user", "content": "Hi"}]
                )
                self._record_usage(UsageStats(
                    input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens,
                    total_tokens=response.usage.input_tokens + response.usage.output_tokens,
                    provider=provider, model=config["text_model"], elapsed_seconds=time.time()-start_time))
                return ProviderHealth(
                    provider=provider,
                    status=ProviderStatus.AVAILABLE,
                    model=config["text_model"]
                )
            else:  # openai, deepseek, or gemini (OpenAI-compatible)
                model = config["text_model"]
                if provider == "gemini" and self._use_vertex_ai and not model.startswith("google/"):
                    model = f"google/{model}"
                call_kwargs = {
                    "model": model,
                    "messages": [{"role": "user", "content": "Hi"}],
                    "max_tokens": 150,
                }
                if provider == "gemini":
                    thinking_level = getattr(self, "thinking_level", None) or os.environ.get("GEMINI_THINKING_LEVEL", "high")
                    if thinking_level and str(thinking_level).lower() != "off":
                        call_kwargs["extra_body"] = {
                            "google": {
                                "thinking_config": {
                                    "thinking_level": thinking_level
                                }
                            }
                        }
                response = await client.chat.completions.create(**call_kwargs)
                self._record_usage(UsageStats(**normalize_usage(response.usage),
                    provider=provider, model=model, elapsed_seconds=time.time()-start_time,
                    region=self._vertex_location if provider == "gemini" and self._use_vertex_ai else "global"))
                return ProviderHealth(
                    provider=provider,
                    status=ProviderStatus.AVAILABLE,
                    model=config["text_model"]
                )

        except UsagePersistenceError:
            raise
        except Exception as e:
            status = self._classify_error(e)
            return ProviderHealth(
                provider=provider,
                status=status,
                error=str(e)[:200]
            )

    async def validate_all_providers(self) -> Dict[str, ProviderHealth]:
        """
        Validate all configured providers.

        Returns:
            Dict mapping provider names to their health status
        """
        if self._gemini_access and self.preferred_provider in (None, "auto", "gemini"):
            health = await self.validate_provider("gemini")
            self._provider_status["gemini"] = health
            return {"gemini": health}
        results = {}
        for provider in self.PROVIDER_ORDER:
            results[provider] = await self.validate_provider(provider)
            self._provider_status[provider] = results[provider]
        return results

    async def auto_select_provider(self) -> str:
        """
        Automatically select the best available provider.

        Returns:
            Name of the selected provider

        Raises:
            AllProvidersUnavailableError if no providers are available
        """
        logger.info("Auto-selecting LLM provider...")

        if self._gemini_access and self.preferred_provider in (None, "auto", "gemini"):
            health = await self.validate_provider("gemini")
            self._provider_status["gemini"] = health
            if health.status != ProviderStatus.AVAILABLE:
                raise AllProvidersUnavailableError(self._provider_status)
            self._current_provider, self._validated = "gemini", True
            return "gemini"

        # If preferred provider is set and available, use it
        if self.preferred_provider:
            health = await self.validate_provider(self.preferred_provider)
            if health.status == ProviderStatus.AVAILABLE:
                logger.info(f"  Using preferred provider: {self.preferred_provider}")
                self._current_provider = self.preferred_provider
                self._validated = True
                return self.preferred_provider

        # Try providers in order
        env_order = [p.strip() for p in os.environ.get("PROVIDER_ORDER", "").split(",") if p.strip()]
        for provider in (env_order or self.PROVIDER_ORDER):
            if provider in self._failed_providers:
                continue

            logger.info(f"  Testing {provider}...")
            health = await self.validate_provider(provider)
            self._provider_status[provider] = health

            if health.status == ProviderStatus.AVAILABLE:
                logger.info(f"  ✅ {provider} is available (model: {health.model})")
                self._current_provider = provider
                self._validated = True
                return provider
            else:
                logger.warning(f"  ❌ {provider}: {health.status.value} - {health.error}")
                if self._is_retryable_error(health.status):
                    self._bench_provider(provider)

        # No providers available
        raise AllProvidersUnavailableError(self._provider_status)

    def _convert_vision_to_openai(self, content: List[Dict]) -> List[Dict]:
        """Convert Anthropic vision format to OpenAI format."""
        converted = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "image":
                source = item.get("source", {})
                if source.get("type") == "base64":
                    media_type = source.get("media_type", "image/png")
                    data = source.get("data", "")
                    converted.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{media_type};base64,{data}"}
                    })
                else:
                    converted.append(item)
            else:
                converted.append(item)
        return converted

    def _convert_vision_to_anthropic(self, content: List[Dict]) -> List[Dict]:
        """Convert OpenAI vision format to Anthropic format."""
        converted = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "image_url":
                url = item.get("image_url", {}).get("url", "")
                if url.startswith("data:"):
                    # Parse data URL
                    parts = url.split(",", 1)
                    if len(parts) == 2:
                        media_part = parts[0]  # data:image/png;base64
                        data = parts[1]
                        media_type = media_part.split(":")[1].split(";")[0]
                        converted.append({
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": media_type,
                                "data": data
                            }
                        })
                    else:
                        converted.append(item)
                else:
                    converted.append(item)
            else:
                converted.append(item)
        return converted

    def _has_vision_content(self, messages: List[Dict]) -> bool:
        """Check if messages contain vision content."""
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") in ("image", "image_url"):
                        return True
        return False

    async def chat(
        self,
        messages: List[Dict],
        max_tokens: int = 65536,
        response_format: Optional[Dict] = None,
        temperature: Optional[float] = None,
        cache_system: bool = False,
        **kwargs
    ) -> Any:
        """
        Send a chat request with automatic fallback.

        Args:
            messages: List of message dicts (OpenAI or Anthropic format)
            max_tokens: Maximum tokens in response
            response_format: Optional response format (OpenAI only)
            temperature: Sampling temperature. ``None`` (default) preserves the
                previous behaviour (provider default) for existing callers; the
                translation path passes a low value for faithful output.
            cache_system: When True, mark the system prompt as cacheable
                (Anthropic prompt caching). No-op for other providers.

        Returns:
            Response object with .content attribute
        """
        if self._usage_persistence_failed:
            raise UsagePersistenceError("API consumption could not be persisted; restart only after fixing storage")
        if self._gemini_access and self.preferred_provider in (None, "auto", "gemini"):
            from types import SimpleNamespace
            self._current_provider, self._validated = "gemini", True
            start = time.time()
            result = await self._gemini_access.chat(messages,
                model=self.PROVIDER_CONFIG["gemini"]["text_model"], max_tokens=max_tokens,
                response_format=response_format, temperature=temperature,
                thinking_level=kwargs.get("thinking_level") or self.thinking_level)
            usage = UsageStats(input_tokens=result["input_tokens"], output_tokens=result["output_tokens"],
                thinking_tokens=result["thinking_tokens"], total_tokens=result["total_tokens"],
                provider="gemini", model=result["model"], elapsed_seconds=time.time() - start,
                thinking_level=kwargs.get("thinking_level") or self.thinking_level,
                billing_mode=result["billing_mode"], project_id=result.get("project_id", ""),
                cached_input_tokens=result.get("cached_input_tokens", 0),
                usage_missing=result.get("usage_missing", False))
            self._record_usage(usage)
            return SimpleNamespace(content=result["content"], usage=usage,
                truncated=result["finish_reason"] == "length", finish_reason=result["finish_reason"])

        has_vision = self._has_vision_content(messages)

        env_provider_order = [p.strip() for p in os.environ.get("PROVIDER_ORDER", "").split(",") if p.strip()]
        env_vision_order = [p.strip() for p in os.environ.get("VISION_PROVIDER_ORDER", "").split(",") if p.strip()]

        # For vision requests, use VISION_PROVIDER_ORDER (Claude first, then OpenAI)
        provider: Optional[str] = None
        if has_vision:
            provider_order = env_vision_order or self.VISION_PROVIDER_ORDER
            curr = self._current_provider
            if (
                curr
                and curr in provider_order
                and not self._is_benched(curr)
                and self._get_api_key(curr)
                and self.PROVIDER_CONFIG.get(curr, {}).get("vision_model")
            ):
                provider = curr
            else:
                for p in provider_order:
                    if not self._is_benched(p):
                        api_key = self._get_api_key(p)
                        if api_key and self.PROVIDER_CONFIG[p].get("vision_model"):
                            provider = p
                            logger.info(f"🔍 Vision request: using {p} (priority: {' → '.join(provider_order)})")
                            break
            if not provider:
                raise AllProvidersUnavailableError(self._provider_status)
        else:
            provider_order = env_provider_order or self.PROVIDER_ORDER
            # Auto-validate on first call for text requests
            if not self._validated:
                await self.auto_select_provider()
            provider = self._current_provider
            if not provider:
                for p in provider_order:
                    if not self._is_benched(p) and self._get_api_key(p):
                        provider = p
                        self._current_provider = p
                        break
            if not provider:
                raise AllProvidersUnavailableError(self._provider_status)

        providers_tried = []
        models_tried = set()
        last_error = None
        max_rate_limit_retries = int(os.environ.get("PROVIDER_RATE_LIMIT_RETRIES", "4"))
        backoff_base = float(os.environ.get("PROVIDER_BACKOFF_BASE", "2.0"))
        backoff_cap = float(os.environ.get("PROVIDER_BACKOFF_CAP", "60.0"))
        rate_limit_attempts = 0

        while True:
            providers_tried.append(provider)

            try:
                return await self._call_provider(
                    messages, max_tokens, response_format, has_vision,
                    temperature=temperature, cache_system=cache_system,
                    provider=provider, **kwargs
                )
            except UsagePersistenceError:
                raise
            except Exception as e:
                last_error = e
                status = self._classify_error(e)

                logger.error(f"❌ {provider} failed: {status.value} - {str(e)[:200]}")

                # Rate limit: First prioritize current model with backoff retries.
                # Only consider fallback if retries on current model are exhausted.
                if status == ProviderStatus.RATE_LIMITED:
                    curr_model = self.PROVIDER_CONFIG.get(provider, {}).get("text_model")
                    if rate_limit_attempts < max_rate_limit_retries:
                        delay = self._backoff_delay(rate_limit_attempts, backoff_base, backoff_cap)
                        rate_limit_attempts += 1
                        logger.warning(
                            f"⏳ {provider} ({curr_model}) rate-limited (429); backing off "
                            f"{delay:.1f}s (attempt {rate_limit_attempts}/{max_rate_limit_retries})"
                        )
                        await asyncio.sleep(delay)
                        continue

                    # Retries exhausted on current model
                    logger.warning(
                        f"⚠️ {provider} ({curr_model}) exhausted {max_rate_limit_retries} rate limit retries"
                    )
                    fb_models = self.PROVIDER_CONFIG.get(provider, {}).get("fallback_models", [])
                    if curr_model:
                        models_tried.add(curr_model)

                    candidate_model = None
                    for fb_m in fb_models:
                        if fb_m not in models_tried:
                            candidate_model = fb_m
                            break

                    if candidate_model:
                        approved_model = candidate_model
                        if self.fallback_approval_callback:
                            decision = await self.fallback_approval_callback(
                                current_provider=provider,
                                current_model=curr_model,
                                candidate_model=candidate_model,
                                reason="rate_limited_exhausted",
                            )
                            if decision == "RETRY_PRIMARY":
                                rate_limit_attempts = 0
                                await asyncio.sleep(backoff_base)
                                continue
                            elif decision:
                                approved_model = decision
                            else:
                                raise RuntimeError(f"Chuyển sang model dự phòng ({candidate_model}) bị từ chối bởi người dùng.")

                        models_tried.add(approved_model)
                        logger.warning(
                            f"🔄 {provider} switching to fallback model: {approved_model}"
                        )
                        self.PROVIDER_CONFIG[provider]["text_model"] = approved_model
                        if has_vision and self.PROVIDER_CONFIG[provider].get("vision_model"):
                            self.PROVIDER_CONFIG[provider]["vision_model"] = approved_model
                        rate_limit_attempts = 0
                        continue

                    # Exhausted in-place retries and no fallback models: bench briefly and fail over.
                    logger.warning(f"⚠️ {provider} still rate-limited; failing over to next provider")
                    self._bench_provider(provider)
                    rate_limit_attempts = 0
                    status = ProviderStatus.ERROR  # force the fail-over path below

                if self._is_retryable_error(status):
                    self._bench_provider(provider)

                    # Find next available provider (use vision order for vision requests)
                    next_provider = None
                    search_order = (env_vision_order or self.VISION_PROVIDER_ORDER) if has_vision else (env_provider_order or self.PROVIDER_ORDER)
                    for p in search_order:
                        if not self._is_benched(p):
                            # For vision, skip providers that don't support it
                            if has_vision and not self.PROVIDER_CONFIG[p].get("vision_model"):
                                continue
                            # Check if API key is available
                            if self._get_api_key(p):
                                next_provider = p
                                break

                    if next_provider:
                        logger.warning(f"🔄 Switching from {provider} to {next_provider}")
                        provider = next_provider
                        if not has_vision:
                            self._current_provider = next_provider
                        continue
                    else:
                        # No more providers
                        raise AllProvidersUnavailableError(self._provider_status)
                else:
                    # Non-retryable, non-rate-limit error
                    raise

    async def _call_provider(
        self,
        messages: List[Dict],
        max_tokens: int,
        response_format: Optional[Dict],
        has_vision: bool,
        temperature: Optional[float] = None,
        cache_system: bool = False,
        provider: Optional[str] = None,
        **kwargs
    ) -> Any:
        """Make actual API call to selected provider."""
        provider = provider or self._current_provider
        config = self.PROVIDER_CONFIG[provider]
        client = await self._get_client(provider)

        # Response wrapper with usage stats
        class Response:
            def __init__(self, content, usage: Optional[UsageStats] = None,
                         truncated: bool = False, finish_reason: Optional[str] = None):
                self.content = content
                self.usage = usage
                self.truncated = truncated
                self.finish_reason = finish_reason

        # Track time
        start_time = time.time()

        if provider == "anthropic":
            # Convert to Anthropic format
            system_msg = None
            user_msgs = []
            for msg in messages:
                if msg["role"] == "system":
                    system_msg = msg["content"]
                else:
                    new_msg = {"role": msg["role"]}
                    content = msg.get("content")
                    if isinstance(content, list):
                        new_msg["content"] = self._convert_vision_to_anthropic(content)
                    else:
                        new_msg["content"] = content
                    user_msgs.append(new_msg)

            model = config["vision_model"] if has_vision else config["text_model"]

            # Prompt caching: wrap a large static system prefix in a cache block
            # so repeated chunks of the same document don't re-pay for it.
            system_param: Any = system_msg or "You are a helpful assistant."
            if cache_system and isinstance(system_msg, str) and system_msg.strip():
                system_param = [{
                    "type": "text",
                    "text": system_msg,
                    "cache_control": {"type": "ephemeral"},
                }]

            call_kwargs: Dict[str, Any] = {
                "model": model,
                "max_tokens": max_tokens,
                "system": system_param,
                "messages": user_msgs,
            }
            if temperature is not None:
                call_kwargs["temperature"] = temperature

            response = await client.messages.create(**call_kwargs)

            # Extract usage from Anthropic response (include prompt caching tokens)
            elapsed = time.time() - start_time
            raw_input = (getattr(response.usage, "input_tokens", 0) or 0) if hasattr(response, "usage") else 0
            cache_read = (getattr(response.usage, "cache_read_input_tokens", 0) or 0) if hasattr(response, "usage") else 0
            cache_write = (getattr(response.usage, "cache_creation_input_tokens", 0) or 0) if hasattr(response, "usage") else 0
            raw_output = (getattr(response.usage, "output_tokens", 0) or 0) if hasattr(response, "usage") else 0
            raw_thinking = 0
            if hasattr(response, 'usage'):
                raw_thinking = getattr(response.usage, "thinking_tokens", 0) or 0
                if not raw_thinking and hasattr(response.usage, "output_tokens_details"):
                    raw_thinking = getattr(response.usage.output_tokens_details, "thinking_tokens", 0) or 0
            total_input = raw_input + cache_read + cache_write
            raw_total = total_input + raw_output + raw_thinking
            usage = UsageStats(
                input_tokens=total_input,
                output_tokens=raw_output,
                thinking_tokens=raw_thinking,
                total_tokens=raw_total,
                cached_input_tokens=cache_read,
                cache_write_input_tokens=cache_write,
                elapsed_seconds=elapsed,
                provider=provider,
                model=model,
                thinking_level="",
            )
            self._record_usage(usage)
            logger.info(
                f"🔢 [{provider}/{model}] Tokens: input={usage.input_tokens:,}, "
                f"output={usage.output_tokens:,}, thinking={usage.thinking_tokens:,}, "
                f"total={usage.total_tokens:,} | Cost: ${usage.cost_usd:.6f} ({elapsed:.2f}s)"
            )

            stop_reason = getattr(response, "stop_reason", None)
            truncated = stop_reason == "max_tokens"
            if truncated:
                logger.warning(
                    f"⚠️ {provider}/{model} output truncated (max_tokens={max_tokens}); "
                    "translation chunk may be incomplete."
                )

            return Response(response.content[0].text, usage,
                            truncated=truncated, finish_reason=stop_reason)

        else:  # openai, deepseek, or gemini (OpenAI-compatible)
            # Convert messages to OpenAI format
            converted_messages = []
            for msg in messages:
                new_msg = {"role": msg["role"]}
                content = msg.get("content")
                if isinstance(content, list):
                    new_msg["content"] = self._convert_vision_to_openai(content)
                else:
                    new_msg["content"] = content
                converted_messages.append(new_msg)

            # Select model
            if has_vision:
                if not config.get("vision_model"):
                    raise ValueError(f"{provider} does not support vision")
                model = config["vision_model"]
            else:
                model = config["text_model"]

            if provider == "gemini" and self._use_vertex_ai and not model.startswith("google/"):
                model = f"google/{model}"

            call_kwargs = {
                "model": model,
                "messages": converted_messages,
                "max_tokens": max_tokens,
            }
            sampling_supported = not (
                provider == "gemini" and model.rsplit("/", 1)[-1].startswith(("gemini-3.8-", "gemini-3.7-"))
            )
            if temperature is not None and sampling_supported:
                call_kwargs["temperature"] = temperature
            if response_format and not has_vision:
                call_kwargs["response_format"] = response_format

            active_thinking_level = kwargs.get("thinking_level") or getattr(self, "thinking_level", None) or os.environ.get("GEMINI_THINKING_LEVEL", "high")
            if provider == "gemini":
                if active_thinking_level and str(active_thinking_level).lower() != "off":
                    call_kwargs["extra_body"] = {
                        "google": {
                            "thinking_config": {
                                "thinking_level": active_thinking_level
                            }
                        }
                    }

            response = await client.chat.completions.create(**call_kwargs)

            # Extract usage from OpenAI/Gemini response
            elapsed = time.time() - start_time
            normalized = normalize_usage(response.usage)
            usage = UsageStats(
                **normalized,
                region=self._vertex_location if provider == "gemini" and self._use_vertex_ai else "global",
                elapsed_seconds=elapsed,
                provider=provider,
                model=model,
                thinking_level=str(active_thinking_level) if provider == "gemini" else "",
            )
            self._record_usage(usage)
            logger.info(
                f"🔢 [{provider}/{model}] Tokens: input={usage.input_tokens:,}, "
                f"output={usage.output_tokens:,}, thinking={usage.thinking_tokens:,}, "
                f"total={usage.total_tokens:,} | Cost: ${usage.cost_usd:.6f} ({elapsed:.2f}s)"
            )

            finish_reason = None
            try:
                finish_reason = response.choices[0].finish_reason
            except (AttributeError, IndexError):
                pass
            truncated = finish_reason == "length"
            if truncated:
                logger.warning(
                    f"⚠️ {provider}/{model} output truncated (finish_reason=length, "
                    f"max_tokens={max_tokens}); translation chunk may be incomplete."
                )

            content = ""
            if response.choices and response.choices[0].message:
                content = response.choices[0].message.content or ""

            return Response(content, usage,
                            truncated=truncated, finish_reason=finish_reason)

    def get_current_provider(self) -> Optional[str]:
        """Get the currently active provider."""
        return self._current_provider

    def get_failed_providers(self) -> List[str]:
        """Get list of providers that have failed."""
        return list(self._failed_providers)

    def _record_usage(self, usage):
        self._cumulative_stats.add(usage)
        if self.usage_callback:
            try:
                self.usage_callback(usage, self._cumulative_stats.to_dict())
            except Exception as exc:
                self._usage_persistence_failed = True
                raise UsagePersistenceError("Unable to persist API consumption; stop this job before further calls") from exc

    def get_usage_stats(self) -> CumulativeStats:
        """Get cumulative usage statistics."""
        return self._cumulative_stats

    def get_usage_dict(self) -> Dict:
        """Get usage statistics as a dictionary."""
        return self._cumulative_stats.to_dict()

    def restore_usage_stats(self, data: Dict):
        """Resume lifetime usage from a persisted snapshot without repricing."""
        self._cumulative_stats = CumulativeStats.from_dict(data)

    def reset_usage_stats(self):
        """Reset usage statistics (call at job start)."""
        self._cumulative_stats = CumulativeStats()
        self._job_start_time = time.time()

    def start_job_timer(self):
        """Start job timer."""
        self._job_start_time = time.time()

    def get_job_elapsed_time(self) -> float:
        """Get elapsed time since job start."""
        if self._job_start_time is None:
            return 0.0
        return time.time() - self._job_start_time

    async def get_status_summary(self) -> Dict:
        """
        Get a summary of all provider statuses.

        Returns:
            Dict with provider statuses and recommendations
        """
        statuses = await self.validate_all_providers()

        if self._gemini_access and self.preferred_provider in ("auto", "gemini"):
            ready = statuses.get("gemini")
            return {
                "current_provider": "gemini",
                "access_mode": self._gemini_access.config.mode,
                "verification": "configuration_only",
                "available_providers": ["gemini"] if ready and ready.status == ProviderStatus.AVAILABLE else [],
                "vision_providers": {"available": [], "priority_order": [], "note": "Text-only managed route"},
                "unavailable_providers": {p: {"status": h.status.value, "error": h.error}
                    for p, h in statuses.items() if h.status != ProviderStatus.AVAILABLE},
                "recommendation": "Configuration checked locally; provider authentication and quota are not verified.",
            }

        available = [p for p, h in statuses.items() if h.status == ProviderStatus.AVAILABLE]
        no_credit = [p for p, h in statuses.items() if h.status == ProviderStatus.NO_CREDIT]

        # Check vision-capable providers
        vision_available = [
            p for p in available
            if self.PROVIDER_CONFIG[p].get("vision_model")
        ]

        result = {
            "current_provider": self._current_provider,
            "available_providers": available,
            "vision_providers": {
                "available": vision_available,
                "priority_order": self.VISION_PROVIDER_ORDER,
                "note": "Claude Vision (priority) → OpenAI Vision → Gemini Vision (fallback)"
            },
            "unavailable_providers": {
                p: {"status": h.status.value, "error": h.error}
                for p, h in statuses.items() if h.status != ProviderStatus.AVAILABLE
            },
        }

        if not available:
            result["recommendation"] = "⚠️ CRITICAL: No AI providers available! Check API keys and billing."
        elif len(available) == 1:
            result["recommendation"] = f"⚠️ Only {available[0]} is available. Add backup API keys."
        else:
            result["recommendation"] = f"✅ {len(available)} providers available. Auto-fallback enabled."

        # Vision-specific recommendation
        if not vision_available:
            result["vision_warning"] = "⚠️ No Vision providers available! STEM documents with formula images cannot be processed."
        elif len(vision_available) == 1:
            result["vision_note"] = f"Vision: Using {vision_available[0]}. Add {'OpenAI' if vision_available[0] == 'anthropic' else 'Anthropic'} API key for fallback."

        if no_credit:
            result["billing_issues"] = no_credit

        return result


# Singleton instance for app-wide usage
_global_client: Optional[UnifiedLLMClient] = None


def get_unified_client() -> UnifiedLLMClient:
    """Get the global unified LLM client instance."""
    global _global_client
    if _global_client is None:
        _global_client = UnifiedLLMClient()
    return _global_client


def reset_unified_client() -> None:
    """Reset the global client so it re-reads API keys from environment."""
    global _global_client
    _global_client = None


async def validate_providers_before_job() -> Tuple[bool, str, Dict]:
    """
    Validate providers before starting a job.

    Returns:
        (success, message, status_dict)
    """
    client = get_unified_client()

    try:
        await client.auto_select_provider()
        status = await client.get_status_summary()
        return True, f"Using provider: {client.get_current_provider()}", status
    except AllProvidersUnavailableError as e:
        return False, str(e), {"error": str(e), "statuses": {
            p: {"status": h.status.value, "error": h.error}
            for p, h in e.statuses.items()
        }}
