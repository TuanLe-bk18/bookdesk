"""Standard text inference prices; account credits never reduce consumption.

Source (checked 2026-09-29):
https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing
https://ai.google.dev/gemini-api/docs/pricing
Prices are USD per million tokens. No tax, storage, grounding, or batch pricing.
"""
import math
import os
from datetime import datetime, timezone

PRICING_VERSION = "google-standard-2026-09-29-v1"
COST_BASIS = "after_model_discount_before_credits"


def exchange_rate():
    configured = os.getenv("BOOKDESK_USD_TO_VND", "")
    try:
        rate = float(configured)
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError
        return rate, "configured_estimate"
    except ValueError:
        return 26086.0, "default_estimate"


def normalize_usage(usage):
    """Normalize both inclusive (OpenAI) and exclusive (Vertex) reasoning counts."""
    def get(obj, key):
        return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)
    p = max(0, get(usage, "prompt_tokens") or 0)
    c = max(0, get(usage, "completion_tokens") or 0)
    t = max(0, get(usage, "total_tokens") or 0)
    r = max(0, get(get(usage, "completion_tokens_details"), "reasoning_tokens") or 0)
    if t >= p + c and t > 0:
        billed = t - p
        if not r:
            r = max(0, billed - c)
    else:
        billed = c  # OpenAI contract: completion already includes reasoning.
    r = min(r, billed)
    cached = min(p, max(0, get(get(usage, "prompt_tokens_details"), "cached_tokens") or 0))
    return dict(input_tokens=p, output_tokens=billed-r, thinking_tokens=r,
                total_tokens=p+billed, cached_input_tokens=cached,
                usage_missing=usage is None)


def price_usage(model, input_tokens, output_tokens, cached_tokens=0,
                billing_mode="api", region="global", priced_at=None, legacy_rates=None,
                cache_write_tokens=0):
    model = model.removeprefix("models/").removeprefix("google/")
    date = (priced_at or datetime.now(timezone.utc).isoformat())[:10]
    rates = {
        "gemini-3.8-flash": (1.5, 7.5, .15),
        "gemini-3.7-flash": (1.5, 7.5, .15),
        "gemini-3.6-flash": (1.5, 7.5, .15),
        "gemini-3.5-flash": (1.5, 9, .15),
        "gemini-3.5-flash-lite": (.3, 2.5, .03),
        "gemini-3.1-flash-lite": (.25, 1.5, .025),
        "gemini-3.1-pro-preview": (2, 12, .2) if input_tokens <= 200000 else (4, 18, .4),
        "gemini-2.5-pro": (1.25, 10, .125) if input_tokens <= 200000 else (2.5, 15, .25),
        "gemini-2.5-flash": (.3, 2.5, .03),
        "gemini-2.5-flash-lite": (.1, .4, .01),
    }.get(model)
    cache_write_rate = 0.0
    if rates is None and legacy_rates and model in legacy_rates:
        old = legacy_rates[model]
        if model.startswith("claude-"):
            rates = (old[0], old[1], old[0] * 0.1)
            cache_write_rate = old[0] * 1.25
        else:
            rates = (old[0], old[1], old[0])
    known = rates is not None or billing_mode in ("free", "antigravity")
    rates = rates or (0, 0, 0)
    if region != "global" and model.startswith("gemini-3."):
        rates = tuple(rate * 1.1 for rate in rates)
    factor = .5 if model in ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash") and date <= "2026-12-31" else 1.0
    if billing_mode in ("free", "antigravity"):
        rates, factor, cache_write_rate = (0, 0, 0), 1.0, 0.0
    cached = min(max(0, cached_tokens), input_tokens)
    cache_write = min(max(0, cache_write_tokens), max(0, input_tokens - cached))
    ordinary_input = max(0, input_tokens - cached - cache_write)
    gross = (ordinary_input*rates[0] + output_tokens*rates[1] + cached*rates[2] + cache_write*cache_write_rate) / 1_000_000
    return dict(cost_usd=gross*factor, gross_cost_usd=gross,
                model_discount_usd=gross*(1-factor), pricing_unknown=not known,
                pricing_version=PRICING_VERSION, cost_basis=COST_BASIS,
                pricing_snapshot=dict(model=model, region=region, priced_at=date,
                    input_per_million=rates[0], output_per_million=rates[1],
                    cached_input_per_million=rates[2], model_discount_fraction=1-factor))
