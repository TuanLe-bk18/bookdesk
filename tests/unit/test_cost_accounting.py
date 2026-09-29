"""Offline regression tests for Google consumption before account credits."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_providers.cost_accounting import normalize_usage, price_usage, exchange_rate
from ai_providers.unified_client import CumulativeStats, UsageStats, UnifiedLLMClient, UsagePersistenceError
from api.job_repository import JobRepository
from api.services.cost_dashboard import CostDashboard
from api.services.provider_stats import ProviderStatsTracker

DATE = "2026-09-29T12:00:00+00:00"


@pytest.mark.parametrize("completion,total,reasoning", [(70, 170, 50), (20, 170, 50), (20, 170, 0)])
def test_reasoning_normalized_exactly_once(completion, total, reasoning):
    raw = SimpleNamespace(prompt_tokens=100, completion_tokens=completion, total_tokens=total,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
        prompt_tokens_details=SimpleNamespace(cached_tokens=30))
    usage = normalize_usage(raw)
    assert usage == dict(input_tokens=100, output_tokens=20, thinking_tokens=50,
                        total_tokens=170, cached_input_tokens=30, usage_missing=False)
    stats = UsageStats(**usage, model="google/gemini-3.8-flash", priced_at=DATE)
    assert stats.cost_usd == pytest.approx((70*.75 + 30*.075 + 70*3.75)/1e6)


def test_no_usage_is_unknown_not_verified_free():
    total = CumulativeStats()
    total.add(UsageStats(**normalize_usage(None), model="gemini-3.8-flash"))
    assert total.to_dict()["pricing_unknown"] is True


@pytest.mark.parametrize("model", ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"])
def test_model_discount_is_not_account_credit(model):
    price = price_usage(model, 1_000_000, 1_000_000, priced_at=DATE)
    assert price["gross_cost_usd"] == 9
    assert price["model_discount_usd"] == 4.5
    assert price["cost_usd"] == 4.5
    assert price["cost_basis"] == "after_model_discount_before_credits"
    assert price_usage(model, 1_000_000, 1_000_000, priced_at="2027-01-01")["cost_usd"] == 9


def test_cached_sku_and_discount_reconcile_billing_aggregate():
    # Aggregate SKU token counts, not customer/account identifiers. Cached input
    # is a separate SKU in Billing but a subset of prompt tokens in API usage.
    rows = [("gemini-3.7-flash", 4286230, 9742401, 1255),
            ("gemini-3.8-flash", 1906609, 7579613, 0),
            ("gemini-3.6-flash", 1, 168, 0)]
    gross = net = 0
    for model, ordinary, output, cached in rows:
        cost = price_usage(model, ordinary+cached, output, cached, priced_at=DATE)
        gross += cost["gross_cost_usd"]
        net += cost["cost_usd"]
    assert gross * 26086 == pytest.approx(3631322.837511, abs=.01)
    assert (gross-net) * 26086 == pytest.approx(1815661.4187555, abs=.01)
    # Account credits are intentionally absent from the calculation.
    assert net > 0


@pytest.mark.parametrize("count,rate", [(200000, 2), (200001, 4)])
def test_pro_long_context_is_per_request(count, rate):
    price = price_usage("gemini-3.1-pro-preview", count, 0, priced_at=DATE)
    assert price["cost_usd"] == pytest.approx(count*rate/1e6)
    assert price["model_discount_usd"] == 0


def test_region_unknown_model_and_fx(monkeypatch):
    global_cost = price_usage("gemini-3.8-flash", 1000, 1000, priced_at=DATE)["cost_usd"]
    assert price_usage("gemini-3.8-flash", 1000, 1000, region="us-central1", priced_at=DATE)["cost_usd"] == pytest.approx(global_cost*1.1)
    assert price_usage("gemini-3.8-flash-unknown", 1000, 1000)["pricing_unknown"]
    monkeypatch.setenv("BOOKDESK_USD_TO_VND", "26085.7")
    assert exchange_rate() == (26085.7, "configured_estimate")
    monkeypatch.setenv("BOOKDESK_USD_TO_VND", "nan")
    assert exchange_rate() == (26086, "default_estimate")


@pytest.mark.parametrize("mode", ["free", "antigravity"])
def test_non_api_routes_are_not_promotional_credits(mode):
    assert price_usage("gemini-3.8-flash", 1000, 1000, billing_mode=mode)["cost_usd"] == 0


def test_journal_survives_resume_and_repeated_write(tmp_path, monkeypatch):
    path = str(tmp_path / "jobs.db")
    repo = JobRepository(path)
    legacy = {"total_cost_usd": 12, "total_input_tokens": 1000, "total_calls": 1}
    total = CumulativeStats.from_dict(repo.initialize_usage("job", legacy))
    events = [UsageStats(input_tokens=1000, output_tokens=500, thinking_tokens=2000,
        total_tokens=3500, model="gemini-3.8-flash", priced_at=DATE) for _ in range(2)]
    for event in events:
        total.add(event)
        repo.record_usage("job", event.to_dict(), total.to_dict())
        repo.record_usage("job", event.to_dict(), total.to_dict())
    restarted = JobRepository(path)
    with monkeypatch.context() as patch:
        patch.setattr("ai_providers.unified_client.price_usage", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Historical calls must not be repriced")))
        restored = restarted.initialize_usage("job", {})
    assert restored["total_calls"] == 3
    assert restored["total_cost_usd"] == pytest.approx(12 + sum(e.cost_usd for e in events))
    assert restored["historical_cost_unverified"]
    assert restored["total_thinking_tokens"] == 4000
    # Prices at request time are retained, even if the current catalog changes.
    with restarted._get_connection() as conn:
        assert len(conn.execute("SELECT call_id FROM job_usage_calls").fetchall()) == 2


def test_round_only_at_display_not_each_request():
    total = CumulativeStats()
    for _ in range(100):
        total.add(UsageStats(input_tokens=1, model="gemini-3.8-flash", priced_at=DATE))
    assert total.estimate_cost() == pytest.approx(.000075)


def test_dashboard_does_not_invent_usage_from_book_length(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dashboard = CostDashboard(ProviderStatsTracker())
    usage, _ = dashboard._resolve_job_usage_and_tech({"job_id": "missing", "status": "complete"})
    assert usage["historical_cost_unverified"]
    assert usage["pricing_unknown"]
    assert "total_cost_usd" not in usage
    assert "total_tokens" not in usage


@pytest.mark.asyncio
async def test_successful_response_recorded_before_quality_retry_and_persistence_failure(monkeypatch):
    monkeypatch.setenv("GEMINI_ACCESS_MODE", "legacy")
    client = UnifiedLLMClient(preferred_provider="gemini", model="gemini-3.8-flash")
    route = SimpleNamespace(chat=AsyncMock(return_value=dict(content="truncated", input_tokens=10,
        output_tokens=5, thinking_tokens=20, total_tokens=35, model="gemini-3.8-flash",
        billing_mode="paid", finish_reason="length")))
    client._gemini_access = route
    events = []
    client.usage_callback = lambda event, cumulative: events.append(event.to_dict())
    assert (await client.chat([])).truncated
    assert (await client.chat([])).truncated
    assert len(events) == client.get_usage_dict()["total_calls"] == 2
    assert events[0]["call_id"] != events[1]["call_id"]
    def fail(*args):
        raise OSError("storage unavailable")
    client.usage_callback = fail
    with pytest.raises(UsagePersistenceError):
        await client.chat([])
    with pytest.raises(UsagePersistenceError):
        await client.chat([])
    assert route.chat.await_count == 3


@pytest.mark.asyncio
async def test_paid_connection_probe_is_counted(monkeypatch):
    client = UnifiedLLMClient(preferred_provider="gemini", model="gemini-3.8-flash")
    client._gemini_access = None
    monkeypatch.setattr(client, "_get_api_key", lambda provider: "test-placeholder")
    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(
        return_value=SimpleNamespace(usage=SimpleNamespace(prompt_tokens=2, completion_tokens=5, total_tokens=7))))))
    monkeypatch.setattr(client, "_get_client", AsyncMock(return_value=sdk))
    recorded = []
    client.usage_callback = lambda event, total: recorded.append(total)
    await client.validate_provider("gemini")
    assert len(recorded) == 1
    assert recorded[0]["total_tokens"] == 7
    assert recorded[0]["total_cost_usd"] > 0
