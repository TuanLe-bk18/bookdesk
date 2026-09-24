"""
Tests for model fallback approval and priority retry logic.
"""

import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from ai_providers.unified_client import UnifiedLLMClient, ProviderStatus
from api.aps_v2_models import JobStatusV2, FallbackDecisionRequest
from api.aps_v2_service import APSV2Service, LLMClientAdapter


@pytest.mark.asyncio
async def test_rate_limit_retries_primary_model_before_fallback():
    """Verify that on 429 RATE_LIMITED, client retries primary model first."""
    client = UnifiedLLMClient(
        preferred_provider="gemini",
        model="gemini-3.8-flash",
    )
    client.PROVIDER_CONFIG["gemini"]["fallback_models"] = ["gemini-3.7-flash"]
    client._validated = True
    client._current_provider = "gemini"

    # Simulate 2 rate limit failures, then success
    call_count = 0
    async def mock_call(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise Exception("429 Resource exhausted")
        return "Success translation chunk"

    client._call_provider = mock_call

    with patch.object(client, "_classify_error", return_value=ProviderStatus.RATE_LIMITED), \
         patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        res = await client.chat([{"role": "user", "content": "Hello"}])

    assert res == "Success translation chunk"
    assert call_count == 3
    # Model should still be primary model (never changed to fallback!)
    assert client.PROVIDER_CONFIG["gemini"]["text_model"] == "gemini-3.8-flash"
    assert mock_sleep.call_count == 2


@pytest.mark.asyncio
async def test_fallback_approval_callback_invoked_after_retries_exhausted():
    """Verify callback is called when primary model retries are exhausted."""
    callback_mock = AsyncMock(return_value="gemini-3.7-flash")

    client = UnifiedLLMClient(
        preferred_provider="gemini",
        model="gemini-3.8-flash",
        fallback_approval_callback=callback_mock,
    )
    client.PROVIDER_CONFIG["gemini"]["fallback_models"] = ["gemini-3.7-flash"]
    client._validated = True
    client._current_provider = "gemini"

    call_count = 0
    async def mock_call(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        # Fail 5 times (initial + 4 retries) on primary, then succeed on fallback
        if call_count <= 5:
            raise Exception("429 Resource exhausted")
        return "Success from fallback"

    client._call_provider = mock_call

    with patch.object(client, "_classify_error", return_value=ProviderStatus.RATE_LIMITED), \
         patch("asyncio.sleep", new_callable=AsyncMock):
        res = await client.chat([{"role": "user", "content": "Hello"}])

    assert res == "Success from fallback"
    callback_mock.assert_called_once_with(
        current_provider="gemini",
        current_model="gemini-3.8-flash",
        candidate_model="gemini-3.7-flash",
        reason="rate_limited_exhausted",
    )
    # Model now switched to approved fallback
    assert client.PROVIDER_CONFIG["gemini"]["text_model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_fallback_rejection_raises_error():
    """Verify that if user rejects fallback (returns None), an error is raised."""
    callback_mock = AsyncMock(return_value=None)

    client = UnifiedLLMClient(
        preferred_provider="gemini",
        model="gemini-3.8-flash",
        fallback_approval_callback=callback_mock,
    )
    client.PROVIDER_CONFIG["gemini"]["fallback_models"] = ["gemini-3.7-flash"]
    client._validated = True
    client._current_provider = "gemini"

    async def mock_call(*args, **kwargs):
        raise Exception("429 Resource exhausted")

    client._call_provider = mock_call

    with patch.object(client, "_classify_error", return_value=ProviderStatus.RATE_LIMITED), \
         patch("asyncio.sleep", new_callable=AsyncMock):
        with pytest.raises(RuntimeError, match="từ chối"):
            await client.chat([{"role": "user", "content": "Hello"}])


@pytest.mark.asyncio
async def test_service_submit_fallback_decision():
    """Verify APSV2Service submit_fallback_decision correctly resumes waiting job."""
    service = APSV2Service()
    service._repo = MagicMock()
    job_id = "test-job-fallback-123"

    job = {
        "job_id": job_id,
        "status": JobStatusV2.WAITING_APPROVAL,
        "pending_fallback": {
            "current_provider": "gemini",
            "current_model": "gemini-3.8-flash",
            "candidate_model": "gemini-3.7-flash",
            "reason": "rate_limited_exhausted",
        },
        "current_stage": "Cần duyệt",
    }
    service._jobs[job_id] = job
    service._approval_events[job_id] = asyncio.Event()

    # User submits approval for fallback model
    success = await service.submit_fallback_decision(job_id, action="approve", model="gemini-3.7-flash")
    assert success is True
    assert service._approval_events[job_id].is_set()
    assert service._approval_decisions[job_id]["action"] == "approve"
    assert job["status"] == JobStatusV2.TRANSLATING
    assert job["model"] == "gemini-3.7-flash"
    assert job["pending_fallback"] is None


@pytest.mark.asyncio
async def test_concurrent_chunks_share_fallback_approval():
    """Verify multiple concurrent chunks in same job share a single approval event."""
    service = APSV2Service()
    service._repo = MagicMock()
    job_id = "test-job-concurrent-approval"

    job = {
        "job_id": job_id,
        "status": JobStatusV2.TRANSLATING,
        "model": "gemini-3.8-flash",
    }
    service._jobs[job_id] = job

    # Simulate 2 chunks hitting rate limits concurrently
    task1 = asyncio.create_task(
        service._request_fallback_approval(
            job_id=job_id,
            current_provider="gemini",
            current_model="gemini-3.8-flash",
            candidate_model="gemini-3.7-flash",
            reason="rate_limited_exhausted",
        )
    )
    # Brief yield so task1 enters and creates event
    await asyncio.sleep(0.01)

    assert job_id in service._approval_events
    initial_event = service._approval_events[job_id]

    task2 = asyncio.create_task(
        service._request_fallback_approval(
            job_id=job_id,
            current_provider="gemini",
            current_model="gemini-3.8-flash",
            candidate_model="gemini-3.7-flash",
            reason="rate_limited_exhausted",
        )
    )
    await asyncio.sleep(0.01)

    # Event must NOT have been overwritten
    assert service._approval_events[job_id] is initial_event

    # User approves fallback model
    success = await service.submit_fallback_decision(
        job_id=job_id,
        action="approve",
        model="gemini-3.7-flash",
    )
    assert success is True

    # Both chunk tasks must complete and receive the approved model
    res1, res2 = await asyncio.gather(task1, task2)
    assert res1 == "gemini-3.7-flash"
    assert res2 == "gemini-3.7-flash"
    assert job["model"] == "gemini-3.7-flash"


@pytest.mark.asyncio
async def test_subsequent_chunk_uses_already_approved_model():
    """Verify that if model was already approved/switched, later chunk adopts it without waiting."""
    service = APSV2Service()
    job_id = "test-job-already-approved"

    job = {
        "job_id": job_id,
        "status": JobStatusV2.TRANSLATING,
        "model": "gemini-3.7-flash",  # Already switched from 3.8
    }
    service._jobs[job_id] = job

    res = await service._request_fallback_approval(
        job_id=job_id,
        current_provider="gemini",
        current_model="gemini-3.8-flash",
        candidate_model="gemini-3.7-flash",
        reason="rate_limited_exhausted",
    )

    # Directly returned the switched model, no approval event needed
    assert res == "gemini-3.7-flash"
    assert job_id not in service._approval_events


def test_backoff_delay_minimum_floor():
    """Verify _backoff_delay enforces minimum floor of 1.5s to prevent immediate retries."""
    delays = [
        UnifiedLLMClient._backoff_delay(attempt=0, base=2.0, cap=60.0)
        for _ in range(50)
    ]
    # All delays for attempt 0 (ceiling=2.0) should be between 1.5 and 2.0
    for d in delays:
        assert d >= 1.5
        assert d <= 2.0

