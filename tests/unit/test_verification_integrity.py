"""Regression checks for complete-pair review and honest verification status."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core_v2.semantic_verifier import verify_chunk, _parse_verdict, is_unfaithful
from core_v2.verifier import QualityVerifier, QualityLevel


def client(content, truncated=False):
    return SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(
        content=content, truncated=truncated)))


def scores():
    return dict(accuracy=0.9, fluency=0.9, style_match=0.9,
                terminology=0.9, formatting=0.9, issues=[], suggestions=[])


@pytest.mark.parametrize("semantic", [True, False])
def test_review_contains_complete_unequal_length_pair(semantic):
    source = "Source sentence. " * 200 + "SOURCE_END"
    target = "Bản dịch dài hơn. " * 350 + "TARGET_END"
    llm = client(json.dumps(dict(faithful=True, severity="none", issue="") if semantic else scores()))
    if semantic:
        result = asyncio.run(verify_chunk(source, target, "en", "vi", llm))
        assert result.faithful is True
    else:
        result = asyncio.run(QualityVerifier(llm).verify([source], [target], "en", "vi"))
        assert result.score is not None
    prompt = llm.chat.call_args.kwargs["messages"][-1]["content"]
    assert source in prompt and target in prompt


@pytest.mark.parametrize("semantic", [True, False])
def test_oversized_pair_is_not_partially_reviewed(semantic):
    llm = client("{}")
    if semantic:
        result = asyncio.run(verify_chunk("x" * 24001, "Bản dịch.", "en", "vi", llm))
        assert result.status == "unverified" and not is_unfaithful(result)
    else:
        result = asyncio.run(QualityVerifier(llm).verify(["x" * 24001], ["Bản dịch."], "en", "vi"))
        assert result.overall_quality == QualityLevel.UNVERIFIED and result.score is None
    llm.chat.assert_not_called()


@pytest.mark.parametrize("data", [{}, {"faithful": 1, "severity": "none"},
    {"faithful": True, "severity": "major"}, {"faithful": False, "severity": "none"},
    {"faithful": True, "severity": []}])
def test_invalid_semantic_schema_is_not_success(data):
    assert _parse_verdict(json.dumps(data)).status == "unverified"


@pytest.mark.parametrize("semantic", [True, False])
def test_truncated_review_is_not_success(semantic):
    llm = client(json.dumps(dict(faithful=True, severity="none") if semantic else scores()), True)
    if semantic:
        assert asyncio.run(verify_chunk("Source", "Dịch", "en", "vi", llm)).faithful is None
    else:
        assert asyncio.run(QualityVerifier(llm).verify(["Source"], ["Dịch"], "en", "vi")).score is None


@pytest.mark.parametrize("bad", [None, True, float("nan"), 1.1, "0.9"])
def test_invalid_numeric_score_cannot_receive_grade(bad):
    data = scores()
    data["accuracy"] = bad
    result = asyncio.run(QualityVerifier(client(json.dumps(data))).verify(["Source"], ["Dịch"], "en", "vi"))
    assert result.score is None and result.overall_quality == QualityLevel.UNVERIFIED


def test_partial_failure_exposes_review_coverage():
    llm = client("")
    llm.chat.side_effect = [SimpleNamespace(content=json.dumps(scores()), truncated=False), RuntimeError("private")]
    result = asyncio.run(QualityVerifier(llm, sample_rate=1).verify(["A", "B"], ["Một", "Hai"], "en", "vi"))
    data = result.to_dict()
    assert data["score"] is None and data["overall_quality"] == "unverified"
    assert (data["verified_chunks"], data["attempted_chunks"], data["total_chunks"]) == (1, 2, 2)
    assert "private" not in str(data)


def test_empty_book_and_zero_sample_are_safe():
    llm = client("{}")
    assert asyncio.run(QualityVerifier(llm).verify([], [], "en", "vi")).score is None
    assert QualityVerifier._select_sample_indices(100, 0) == []
    assert QualityVerifier._select_sample_indices(100, 3) == [0, 49, 99]
    llm.chat.assert_not_called()


def test_api_can_serialize_unverified_without_a_fabricated_score():
    from api.aps_v2_models import JobResponseV2
    response = JobResponseV2(
        job_id="offline-test", status="complete", progress=100,
        source_file="synthetic.epub", source_language="en", target_language="vi",
        profile_id="novel", output_formats=["epub"],
        quality_score=None, quality_level="unverified",
        created_at="2026-09-26T00:00:00Z",
    )
    data = json.loads(response.model_dump_json())
    assert data["quality_score"] is None and data["quality_level"] == "unverified"
