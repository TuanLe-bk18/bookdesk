"""Offline book context, revision checkpoints and approved-decision regressions."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core_v2.book_context import BookContext, atomic_json, read_json
from core_v2.document_dna import DocumentDNA
from core_v2.editorial import export_editorial_bundle, assemble_editorial_bundle
from core_v2.term_ledger import TermLedger
from tests.unit.test_engine_quickwins import _Chunk, _make_publisher, FakeCache


class BookClient:
    def __init__(self):
        self.calls = []
        self.model = "synthetic-model"
        self.bad_context = False
        self.bad_review = False

    def translation_cache_identity(self):
        return "gemini", self.model

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        system = messages[0]["content"]
        if system.startswith("Extract evidence"):
            source = messages[-1]["content"]
            data = {"observations": [{"subjects": ["Anna"], "note": "Mary is the older sister.",
                                       "quote": "invented" if self.bad_context else source}],
                    "terms": [{"source": "Mary", "target": "Mary", "quote": source}]}
        elif "FAITHFUL" in system:
            if self.bad_review:
                return SimpleNamespace(content="invalid", truncated=False)
            data = {"faithful": True, "severity": "none", "issue": ""}
        elif system.startswith("You are a bilingual literary copyeditor"):
            data = [{"id": row["id"], "translation": row["draft"].replace("chờ", "đợi")}
                    for row in json.loads(messages[-1]["content"])["chunks"]]
        else:
            return SimpleNamespace(content="Anna chờ chị Mary.", truncated=False)
        return SimpleNamespace(content=json.dumps(data, ensure_ascii=False), truncated=False)


def sources():
    return [_Chunk("Anna waited for her older sister Mary.", 0),
            _Chunk("Mary spoke to Anna the next morning.", 1)]


def build(chunks, tmp_path, client):
    return asyncio.run(BookContext(chunks, tmp_path).build(client, lambda: client.model))


def test_book_context_reads_late_entities_and_resumes(tmp_path):
    client = BookClient()
    book = build(sources(), tmp_path, client)
    assert len(client.calls) == 2 and not book.unverified
    assert {o["chunk"] for o in book.observations} == {0, 1}
    later = book.render_for(1)
    assert "older sister" in later
    earlier = json.loads(book.render_for(0).split("\n", 1)[1])
    assert all(o["chunk"] == 0 for o in earlier["observations"])
    build(sources(), tmp_path, client)
    assert len(client.calls) == 2
    client.model = "different-model"
    build(sources(), tmp_path, client)
    assert len(client.calls) == 4


def test_invented_evidence_is_not_cached(tmp_path):
    client = BookClient()
    client.bad_context = True
    book = build(sources(), tmp_path, client)
    assert book.unverified == [0, 1] and book.observations == []
    assert not list((book.root / "context").glob("*.json"))
    client.bad_context = False
    assert not build(sources(), tmp_path, client).unverified
    assert len(client.calls) == 4


def test_approved_decisions_require_evidence_and_apply_in_range(tmp_path):
    book = BookContext(sources(), tmp_path)
    decision = {"status": "approved", "rule": "Anna calls Mary chị.", "evidence_chunk": 0,
                "quote": "older sister Mary", "start_chunk": 1, "end_chunk": 1}
    atomic_json(book.root / "decisions.json", {"source_hash": book.source_hash, "decisions": [decision]})
    book.load_decisions()
    assert "Anna calls Mary" not in book.render_for(0)
    assert "Anna calls Mary" in book.render_for(1)
    decision["quote"] = "not in book"
    atomic_json(book.root / "decisions.json", {"source_hash": book.source_hash, "decisions": [decision]})
    with pytest.raises(ValueError, match="quote"):
        BookContext(sources(), tmp_path).load_decisions()


def test_edit_long_book_resumes_and_invalidates_on_context_change(tmp_path):
    client = BookClient()
    pub = _make_publisher(client)
    pub.glossary_max_terms = 80
    chunks = sources()
    drafts = ["Anna chờ chị Mary.\n\n" * 500] * 2  # >15k chars, <=3 chunks
    pub._book_context = BookContext(chunks, tmp_path)
    ledger = TermLedger()
    result = asyncio.run(pub._edit_novel_book(chunks, drafts, DocumentDNA(), ledger))
    assert all("đợi" in text for text in result)
    assert len(client.calls) == 4
    assert drafts[0].count("chờ") == 500
    again = asyncio.run(pub._edit_novel_book(chunks, drafts, DocumentDNA(), ledger))
    assert again == result and len(client.calls) == 4
    pub._book_context.decisions = [{"start_chunk": 1, "end_chunk": 1, "rule": "Giữ chị–em"}]
    asyncio.run(pub._edit_novel_book(chunks, drafts, DocumentDNA(), ledger))
    assert len(client.calls) == 6  # only affected chunk edited/reviewed again
    assert len(list((pub._book_context.root / "drafts").glob("*.json"))) == 2


def test_failed_semantic_review_keeps_draft_and_retries_next_run(tmp_path):
    client = BookClient()
    client.bad_review = True
    pub = _make_publisher(client)
    pub.glossary_max_terms = 80
    chunks = sources()[:1]
    pub._book_context = BookContext(chunks, tmp_path)
    draft = ["Anna chờ chị Mary."]
    assert asyncio.run(pub._edit_novel_book(chunks, draft, DocumentDNA(), TermLedger())) == draft
    assert not list((pub._book_context.root / "edits").glob("*.json"))
    client.bad_review = False
    result = asyncio.run(pub._edit_novel_book(chunks, draft, DocumentDNA(), TermLedger()))
    assert result == ["Anna đợi chị Mary."] and len(client.calls) == 4


def test_quality_bundle_preserves_first_draft_and_reports(tmp_path):
    chunks = sources()
    book = build(chunks, tmp_path, BookClient())
    atomic_json(book.root / "editing-progress.json", {"chunks": [{"chunk": 0, "status": "accepted"}]})
    root = export_editorial_bundle(chunks, ["Anna đợi.", "Mary nói."], DocumentDNA(), tmp_path,
                                   book_context=book, original_translated=["Anna chờ.", "Mary nói."])
    assert "Anna chờ." in (root / "first-draft/00001.md").read_text()
    assert "Anna đợi." in assemble_editorial_bundle(root)
    assert read_json(root / "book-context.json")["source_hash"] == book.source_hash
    assert (root / "editing-progress.json").is_file()


def test_changed_tm_decision_invalidates_translation_cache():
    client = BookClient()
    cache = FakeCache()
    pub = _make_publisher(client, cache)
    gateway = SimpleNamespace(lookup_hints=lambda *a: [], render_hints_block=lambda _: "approved A")
    pub.tm_gateway = gateway
    from core_v2.publishing_profiles import PROFILES
    args = (sources()[0], DocumentDNA(), PROFILES["novel"], "en", "vi")
    asyncio.run(pub._translate_chunk(*args, profile_id="novel"))
    asyncio.run(pub._translate_chunk(*args, profile_id="novel"))
    assert len(client.calls) == 1
    gateway.render_hints_block = lambda _: "approved B"
    asyncio.run(pub._translate_chunk(*args, profile_id="novel"))
    assert len(client.calls) == 2


@pytest.mark.parametrize("profile", ["novel", "auto"])
def test_full_quality_pipeline_and_bundle_alignment(tmp_path, monkeypatch, profile):
    import core_v2.orchestrator as orch
    monkeypatch.setattr(orch, "_cfg", lambda name, default: name == "literary_quality_enabled")
    client = BookClient()
    pub = _make_publisher(client, FakeCache())
    pub.output_dir = tmp_path
    pub.chunker = SimpleNamespace(chunk=AsyncMock(return_value=sources()))
    pub._semaphore = asyncio.Semaphore(2)
    pub.glossary_ids, pub.glossary_max_terms, pub.auto_glossary_enabled = [], 80, False
    pub.enable_verification = False
    pub._extract_dna = AsyncMock(return_value=DocumentDNA(language="en", genre="novel"))
    async def convert(text, *a, **kw):
        path = tmp_path / "output.md"
        path.write_text(text)
        return path
    pub._convert = convert
    job = asyncio.run(pub.publish("\n\n".join(c.content for c in sources()), "en", "vi",
                                  profile_id=profile, use_vision=False, output_format="md"))
    assert job.status == orch.JobStatus.COMPLETE, job.error
    assert job.translated_chunks == ["Anna đợi chị Mary."] * 2
    assert assemble_editorial_bundle(job.editorial_path) == job.output_path.read_text()
    assert (job.editorial_path / "consistency-report.json").is_file()
    calls = len(client.calls)
    second = asyncio.run(pub.publish("\n\n".join(c.content for c in sources()), "en", "vi",
                                     profile_id=profile, use_vision=False, output_format="md"))
    assert second.status == orch.JobStatus.COMPLETE, second.error
    assert len(client.calls) == calls  # DNA, source context, translation and edits resume
    pub._extract_dna.assert_awaited_once()


def test_decision_update_keeps_history_and_rejects_wrong_book(tmp_path):
    from scripts.update_book_decisions import update_decisions
    book = build(sources(), tmp_path, BookClient())
    candidate = tmp_path / "decisions.json"
    data = {"source_hash": book.source_hash, "decisions": [{"status": "approved",
            "evidence_chunk": 0, "quote": "older sister Mary", "start_chunk": 1,
            "end_chunk": 1, "rule": "Anna calls Mary chị."}]}
    atomic_json(candidate, data)
    check = update_decisions(book.root, candidate, check_only=True)
    assert check["affected_chunks"] == [1] and not check["applied"]
    assert read_json(book.root / "decisions.json")["decisions"] == []
    update_decisions(book.root, candidate)
    assert list((book.root / "decision-history").glob("*.json"))
    data["source_hash"] = "other"
    atomic_json(candidate, data)
    with pytest.raises(ValueError, match="match"):
        update_decisions(book.root, candidate)


def test_restart_restores_original_model_and_thinking(tmp_path):
    import api.aps_v2_service as module
    from unittest.mock import Mock
    content = tmp_path / "source.txt"
    content.write_text("Synthetic source")
    job = {"job_id": "job", "content_path": str(content), "source_file": "source.epub",
           "provider": "gemini", "model": "synthetic-gemini", "thinking_level": "high"}
    service = object.__new__(module.APSV2Service)
    service._repo = SimpleNamespace(get_pending_jobs=lambda: [job])
    service._job_tasks, service._jobs = {}, {}
    service._ensure_publisher = Mock()
    service._process_job_with_limit = AsyncMock()
    async def resume():
        assert await service.resume_pending_jobs() == 1
        await asyncio.gather(*service._job_tasks.values())
    asyncio.run(resume())
    assert service._jobs["job"] is job
    kwargs = service._process_job_with_limit.call_args.kwargs
    assert (kwargs["provider"], kwargs["model"], kwargs["thinking_level"]) == ("gemini", "synthetic-gemini", "high")
