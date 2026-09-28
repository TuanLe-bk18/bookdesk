"""No live credentials or provider calls: quota, route and secret boundaries."""
import asyncio
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_providers.gemini_access_config import GeminiAccessConfig, FreeProject, masked_config
from ai_providers.gemini_access import GeminiAccessClient, scope_for, access_status
from ai_providers.quota_ledger import QuotaLedger, day_bounds, PACIFIC


def project(n=0, **kwargs):
    return FreeProject(project_id=f"project-{n}", api_key=f"fake-key-{n}",
                       free_tier_confirmed=True, **kwargs)


def response(model="gemini-3.8-flash"):
    return dict(content="Bản dịch.", input_tokens=10, output_tokens=5, thinking_tokens=2,
                total_tokens=17, finish_reason="stop", model=model)


@pytest.fixture
def ledger(tmp_path):
    return QuotaLedger(tmp_path / "quota.sqlite")


def test_atomic_reservations_survive_restart(ledger):
    def reserve(_):
        return ledger.reserve("p:m", 1, 100, 10000, 20, now=1700000000)
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(reserve, range(50)))
    assert results.count(0) == 20
    assert QuotaLedger(ledger.path).usage("p:m", now=1700000001)["requests_today"] == 20


def test_300_is_conditional_not_key_count(ledger):
    config = GeminiAccessConfig(mode="free", free_projects=[project(i) for i in range(5)])
    assert access_status(config, ledger)["configured_daily_ceiling"] == 100
    for p in config.free_projects:
        p.independent_model_quotas = True
    assert access_status(config, ledger)["configured_daily_ceiling"] == 300
    scopes = {scope_for(p, m) for p in config.free_projects for m in config.fallback_models}
    assert len(scopes) == 15


def test_rpm_and_tpm_are_rolling_and_failures_not_refunded(ledger):
    assert ledger.reserve("p", 600, 5, 1000, 20, now=1000) == 0
    assert ledger.reserve("p", 600, 5, 1000, 20, now=1010) == pytest.approx(1060.01)
    assert ledger.reserve("p", 1, 1, 1000, 20, now=1010) == pytest.approx(1060.01)
    assert ledger.reserve("p", 600, 5, 1000, 20, now=1061) == 0
    with pytest.raises(ValueError, match="TPM"):
        ledger.reserve("p", 1001, 5, 1000, 20, now=1062)


def test_pacific_reset_handles_dst(ledger):
    now = datetime(2026, 3, 8, 12, tzinfo=PACIFIC).timestamp()
    start, end = day_bounds(now)
    assert end - start == 23 * 3600
    ledger.reserve("p", 1, 100, 1000, 1, now=now)
    assert ledger.reserve("p", 1, 100, 1000, 1, now=now + 60) == end
    assert ledger.reserve("p", 1, 100, 1000, 1, now=end) == 0


def test_config_rejects_duplicate_keys_projects_and_remote_bridge():
    with pytest.raises(ValueError):
        GeminiAccessConfig(free_projects=[project(), project()])
    for url in ["https://external.example", "http://127.0.0.1:1234/path", "http://secret@localhost:1234", "http://localhost"]:
        with pytest.raises(ValueError):
            GeminiAccessConfig(bridge_url=url)
    assert GeminiAccessConfig(bridge_url="http://host.docker.internal:8318").bridge_url
    masked = masked_config(GeminiAccessConfig(paid_api_key="fake-secret", free_projects=[project()]).model_dump())
    assert masked["paid_api_key"] == "********"
    assert "fake-key" not in json.dumps(masked)


@pytest.mark.asyncio
async def test_free_model_fallback_and_paid_route_isolation(ledger, monkeypatch):
    monkeypatch.setenv("USE_VERTEX_AI", "true")
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-paid-key")
    p = project(independent_model_quotas=True, rpd=1)
    config = GeminiAccessConfig(mode="free", free_projects=[p])
    ledger.reserve(scope_for(p, "gemini-3.8-flash"), 1, 5, 250000, 1)
    client = GeminiAccessClient(config, ledger=ledger)
    client._request = AsyncMock(return_value=response("gemini-3.7-flash"))
    result = await client.chat([{"role": "user", "content": "hello"}], "gemini-3.8-flash")
    assert result["billing_mode"] == "free"
    assert client._request.call_args.args[:2] == ("fake-key-0", "gemini-3.7-flash")


@pytest.mark.asyncio
async def test_exhausted_pool_waits_and_is_cancellable(ledger):
    p = project(rpd=1)
    ledger.reserve(scope_for(p, "shared"), 1, 5, 250000, 1)
    waited = asyncio.Event()
    async def on_wait(until, reason):
        assert until and "quota" in reason
        waited.set()
    client = GeminiAccessClient(GeminiAccessConfig(mode="free", free_projects=[p]), ledger=ledger, on_wait=on_wait)
    client._request = AsyncMock()
    task = asyncio.create_task(client.chat([{"role": "user", "content": "hello"}], "gemini-3.8-flash"))
    await asyncio.wait_for(waited.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    client._request.assert_not_called()


@pytest.mark.asyncio
async def test_retry_after_and_daily_429_block_whole_project_when_ambiguous(ledger):
    class RateLimit(Exception):
        status_code = 429
        body = {"error": "quota_exceeded"}
        response = SimpleNamespace(headers={"retry-after": "90"})
    first, second = project(0, independent_model_quotas=True), project(1, independent_model_quotas=True)
    client = GeminiAccessClient(GeminiAccessConfig(mode="free", free_projects=[first, second]), ledger=ledger)
    client._request = AsyncMock(side_effect=[RateLimit(), response()])
    result = await client.chat([{"role": "user", "content": "hello"}], "gemini-3.8-flash")
    assert result["project_id"] == second.project_id
    assert ledger.usage("free:project-0:*")["retry_at"]
    assert client._request.call_count == 2


def test_unconfirmed_free_project_cannot_start(ledger):
    p = project()
    p.free_tier_confirmed = False
    client = GeminiAccessClient(GeminiAccessConfig(mode="free", free_projects=[p]), ledger=ledger)
    assert "Confirm Free Tier" in client.readiness()


def test_settings_encrypt_and_preserve_reordered_keys(tmp_path, monkeypatch):
    from core.settings.service import SettingsService
    svc = SettingsService(tmp_path / "settings.json")
    monkeypatch.setattr(svc, "_sync_to_global", lambda _: None)
    cfg = GeminiAccessConfig(mode="free", paid_api_key="fake-paid-secret", bridge_token="fake-bridge-secret",
                             free_projects=[project(0), project(1)]).model_dump()
    masked = svc.save_section("gemini_access", cfg)
    raw = svc._path.read_text()
    assert "fake-key" not in raw and "fake-paid-secret" not in raw and "fake-bridge-secret" not in raw
    masked["free_projects"].reverse()
    svc.save_section("gemini_access", masked)
    assert svc.load().gemini_access.free_projects[0]["api_key"] == "fake-key-1"
    assert os.stat(svc._path).st_mode & 0o777 == 0o600
    masked["free_projects"][0]["project_id"] = "different-project"
    with pytest.raises(ValueError):
        svc.save_section("gemini_access", masked)


@pytest.mark.asyncio
async def test_managed_preflight_does_not_spend_requests(monkeypatch, ledger):
    import ai_providers.gemini_access as access
    from ai_providers.unified_client import UnifiedLLMClient, ProviderStatus
    monkeypatch.setattr(access, "load_access_config", lambda: GeminiAccessConfig(mode="free", free_projects=[project()]))
    monkeypatch.setattr(access, "quota_ledger", lambda: ledger)
    client = UnifiedLLMClient(preferred_provider="gemini")
    client._get_client = AsyncMock(side_effect=AssertionError("must not probe provider"))
    assert (await client.validate_provider("gemini")).status == ProviderStatus.AVAILABLE
    assert await client.auto_select_provider() == "gemini"
    assert set(await client.validate_all_providers()) == {"gemini"}
    client._gemini_access._request = AsyncMock(return_value=response())
    result = await client.chat([{"role": "user", "content": "hello"}])
    assert result.usage.cost_usd == 0
    assert result.usage.billing_mode == "free"
    client._get_client.assert_not_called()


@pytest.mark.asyncio
async def test_antigravity_protocol_uses_stdin_and_rejects_tools(tmp_path, monkeypatch):
    from ai_providers import antigravity_access as ag
    fake = tmp_path / "agy"
    def write_fake(tools):
        fake.write_text(f"#!{sys.executable}\nimport json,sys\nassert not any('private text' in a for a in sys.argv)\nframe=json.loads(sys.stdin.readline())\nassert 'private text' in frame['message']['content']\nprint(json.dumps({{'event':'init','init':{{'tools':{tools!r},'model':'gemini-3.8-flash','agent':'bookdesk-translator'}}}}))\nprint(json.dumps({{'event':'result','result':{{'status':'SUCCESS','response':'Bản dịch','usage':{{}}}}}}))\n")
        fake.chmod(0o700)
    monkeypatch.setattr(ag, "cli_path", lambda: str(fake))
    write_fake([])
    result = await ag.run_cli([{"role": "user", "content": "private text"}], "gemini-3.8-flash")
    assert result["content"] == "Bản dịch"
    write_fake(["run_command"])
    with pytest.raises(ag.AntigravityError, match="tools"):
        await ag.run_cli([{"role": "user", "content": "private text"}], "gemini-3.8-flash")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["free", "antigravity"])
async def test_free_pdf_never_reaches_paid_extractor(monkeypatch, tmp_path, mode):
    from api.aps_v2_service import APSV2Service
    import ai_providers.gemini_access as access
    monkeypatch.setattr(access, "load_access_config", lambda: GeminiAccessConfig(mode=mode))
    service = object.__new__(APSV2Service)
    service._smart_extract_pdf = AsyncMock(side_effect=AssertionError("paid path"))
    service._extract_pdf_text_legacy = AsyncMock(return_value="Extracted book text")
    assert await service.read_upload(tmp_path / "book.pdf") == "Extracted book text"
    service._extract_pdf_text_legacy.return_value = " "
    with pytest.raises(ValueError, match="text layer"):
        await service.read_upload(tmp_path / "scan.pdf")
    service._smart_extract_pdf.assert_not_called()


def test_settings_endpoints_mask_keys_and_validation_errors(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import api.routes.settings as routes
    from core.settings.service import SettingsService
    svc = SettingsService(tmp_path / "settings.json")
    monkeypatch.setattr(svc, "_sync_to_global", lambda _: None)
    monkeypatch.setattr(routes, "get_settings_service", lambda: svc)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        payload = GeminiAccessConfig(mode="free", free_projects=[project()]).model_dump()
        saved = client.put("/api/settings/gemini_access", json=payload)
        assert saved.status_code == 200
        assert saved.json()["free_projects"][0]["api_key"] == "********"
        assert "fake-key" not in client.get("/api/settings/").text
        payload["free_projects"].append(payload["free_projects"][0])
        rejected = client.put("/api/settings/gemini_access", json=payload)
        assert rejected.status_code == 422
        assert "fake-key" not in rejected.text


@pytest.mark.asyncio
async def test_paid_requests_keep_publisher_concurrency(ledger):
    client = GeminiAccessClient(GeminiAccessConfig(mode="paid", paid_api_key="fake-key"), ledger=ledger)
    entered = 0
    together = asyncio.Event()
    async def request(*_args):
        nonlocal entered
        entered += 1
        if entered == 2:
            together.set()
        await asyncio.wait_for(together.wait(), 1)
        return response()
    client._request = request
    results = await asyncio.gather(*[client.chat([{"role": "user", "content": "text"}], "gemini-3.8-flash") for _ in range(2)])
    assert len(results) == 2
    assert ledger.usage("paid:paid")["requests_today"] == 2


def test_bridge_rejects_unauthenticated_requests_before_cli(monkeypatch):
    import threading
    import httpx
    import scripts.antigravity_bridge as bridge
    run = AsyncMock(return_value={"content": "Translated", "model": "gemini-3.8-flash", "usage": {}})
    monkeypatch.setattr(bridge, "run_cli", run)
    server = bridge.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
    server.token = "test-token-not-a-real-secret-12345"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/chat"
        with httpx.Client(trust_env=False) as client:
            assert client.post(url, json={}).status_code == 401
            run.assert_not_called()
            headers = {"Authorization": "Bearer " + server.token}
            assert client.post(url, headers=headers, json={"executable": "bad"}).status_code == 400
            run.assert_not_called()
            reply = client.post(url, headers=headers, json={"messages": [{"role": "user", "content": "hello"}], "model": "gemini-3.8-flash"})
            assert reply.status_code == 200
            assert reply.json()["content"] == "Translated"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
async def test_resume_cannot_escape_free_by_restoring_legacy_routing(monkeypatch):
    from api.aps_v2_service import APSV2Service
    import ai_providers.gemini_access as access
    from unittest.mock import Mock
    monkeypatch.setattr(access, "load_access_config", lambda: GeminiAccessConfig(mode="existing"))
    service = object.__new__(APSV2Service)
    service.provider = "openai"
    job = {"technical_params": {"gemini_access_mode": "free"}}
    service._jobs = {"job": job}
    service._repo = SimpleNamespace(save=Mock())
    await service._process_job("job", "text")
    assert job["status"] == "failed"
    assert "mode changed" in job["error"]
    service._repo.save.assert_called_once()
