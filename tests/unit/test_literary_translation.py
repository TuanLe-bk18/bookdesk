"""Offline regression checks: prompts, context reuse, integrity and handoff."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai_providers.unified_client import UnifiedLLMClient
from core_v2.document_dna import DocumentDNA
from core_v2.editorial import export_editorial_bundle, assemble_editorial_bundle
from core_v2.publishing_profiles import PROFILES
from core_v2.reliability import ChunkTranslationError
from tests.unit.test_engine_quickwins import FakeClient, FakeCache, _Chunk, _make_publisher


def translate(pub, chunk, dna=None, profile="novel", target="vi"):
    return asyncio.run(pub._translate_chunk(
        chunk, dna or DocumentDNA(), PROFILES[profile], "en", target, profile_id=profile,
    ))


def test_literary_prompt_reaches_live_translation():
    client = FakeClient()
    translate(_make_publisher(client), _Chunk('"Come home," she said.'))
    system, user = [m["content"] for m in client.calls[0]["messages"]]
    assert "xưng hô" in system and "Do not summarize" in system
    assert "CRITICAL REQUIREMENTS FOR MATHEMATICAL" not in system
    assert "reference only; do not translate" in user
    assert "Translate ONLY Source Text" in user


def test_other_profiles_do_not_get_fiction_instructions():
    client = FakeClient()
    translate(_make_publisher(client), _Chunk("Hello"), profile="academic_paper")
    assert "ENGLISH–VIETNAMESE LITERARY" not in client.calls[0]["messages"][0]["content"]


@pytest.mark.parametrize("change", ["previous", "next", "voice", "style", "profile"])
def test_same_text_in_changed_context_is_not_reused(change):
    client, cache = FakeClient(), FakeCache()
    pub = _make_publisher(client, cache)
    chunk = _Chunk('"You knew," she said.')
    dna = DocumentDNA(voice="first-person")
    translate(pub, chunk, dna)
    translate(pub, chunk, dna)
    assert len(client.calls) == 1
    if change == "previous":
        chunk.previous_summary = "She was speaking to her father."
    elif change == "next":
        chunk.next_preview = "Her sister turned away."
    elif change == "voice":
        dna.voice = "third-person"
    elif change == "style":
        dna.style_notes = ["Lan addresses her father as con/cha."]
    translate(pub, chunk, dna, profile="essay" if change == "profile" else "novel")
    assert len(client.calls) == 2


@pytest.mark.parametrize("reply,truncated", [("", False), ("Bản dịch chưa xong", True),
                                            ("This is still an English sentence with enough letters to detect the language reliably.", False)])
def test_novel_rejects_incomplete_or_wrong_language_output(reply, truncated):
    client = FakeClient(reply=reply, truncated=truncated)
    with pytest.raises(ChunkTranslationError):
        translate(_make_publisher(client), _Chunk("An English sentence."))


def test_novel_assembly_never_rewrites_or_drops_text():
    client = FakeClient(reply="A fluent summary that omits material.")
    pub = _make_publisher(client)
    chunks = [f"Đoạn thứ {i}, giọng văn nguyên bản." for i in range(5)]
    result = asyncio.run(pub._assemble(chunks, DocumentDNA(), "novel"))
    assert result == "\n\n".join(chunks)
    assert not client.calls


def test_novel_copyedit_uses_source_and_selected_client():
    source = [_Chunk("She waited.", i) for i in range(4)]
    drafts = ["Cô đứng chờ." for _ in source]
    edits = [{"id": i, "translation": "Cô đứng đợi."} for i in range(4)]
    client = FakeClient(reply=json.dumps(edits))
    result = asyncio.run(_make_publisher(client)._polish_novel(
        source, drafts, DocumentDNA(), "en", "vi", "approved glossary",
    ))
    assert result == [e["translation"] for e in edits]
    assert drafts == ["Cô đứng chờ."] * 4  # no partial mutation
    assert len(client.calls) == 1
    payload = json.loads(client.calls[0]["messages"][1]["content"])
    assert payload["chunks"][0] == {"id": 0, "source": "She waited.", "draft": drafts[0]}
    assert payload["glossary"] == "approved glossary"


@pytest.mark.parametrize("failure", ["missing", "reordered", "duplicate", "bad_json",
    "empty", "summary", "expanded", "paragraph", "heading", "emphasis", "wrong_language",
    "nul", "truncated", "provider"])
def test_novel_copyedit_keeps_entire_draft_on_invalid_revision(failure):
    source = [_Chunk("She waited quietly by the window.", i) for i in range(4)]
    drafts = ["Cô lặng lẽ chờ đợi bên khung cửa sổ." for _ in source]
    edits = [{"id": i, "translation": draft} for i, draft in enumerate(drafts)]
    if failure == "missing":
        edits.pop()
    elif failure == "reordered":
        edits.reverse()
    elif failure == "duplicate":
        edits[2]["id"] = 1
    elif failure == "empty":
        edits[2]["translation"] = ""
    elif failure == "summary":
        edits[2]["translation"] = "Cô đợi."
    elif failure == "expanded":
        edits[2]["translation"] *= 2
    elif failure == "paragraph":
        edits[2]["translation"] = drafts[2].replace("chờ", "\n\nchờ")
    elif failure == "heading":
        edits[2]["translation"] = "## " + drafts[2]
    elif failure == "emphasis":
        edits[2]["translation"] = "*" + drafts[2] + "*"
    elif failure == "wrong_language":
        edits[2]["translation"] = "She waited quietly at the old window."
    elif failure == "nul":
        edits[2]["translation"] += "\x00"
    client = FakeClient(reply="invalid" if failure == "bad_json" else json.dumps(edits),
                        truncated=failure == "truncated", fail_times=int(failure == "provider"))
    pub = _make_publisher(client)
    if failure == "wrong_language":
        pub._detect_language = lambda _: "en"
    assert asyncio.run(pub._polish_novel(source, drafts, DocumentDNA(), "en", "vi")) == drafts
    assert len(client.calls) == 1


@pytest.mark.parametrize("count,size,expected_calls", [(3, 40, 0), (4, 3750, 1), (4, 3751, 0)])
def test_novel_copyedit_retains_former_call_budget(count, size, expected_calls):
    drafts = ["a" * size] * count
    client = FakeClient(reply="invalid")
    result = asyncio.run(_make_publisher(client)._polish_novel(
        [_Chunk("Source.", i) for i in range(count)], drafts, DocumentDNA(), "en", "vi",
    ))
    assert result == drafts and len(client.calls) == expected_calls


def test_short_epigraph_before_first_chapter_is_preserved():
    from core_v2.semantic_chunker import SemanticChunker, ChunkType
    source = "For my mother.\n\n## Chapter One\n\nShe waited."
    chunker = SemanticChunker()
    chunks = chunker._chunk_by_chapters(source, chunker._find_chapters(source))
    assert chunks[0].chunk_type == ChunkType.FRONTMATTER
    assert chunks[0].content == "For my mother."
    assert "\n\n".join(c.content for c in chunks) == source


def make_bundle(tmp_path):
    return export_editorial_bundle(
        [_Chunk("She waited."), _Chunk("He never came.", 1)],
        ["Cô chờ.", "Anh không bao giờ đến."], DocumentDNA(), tmp_path, target_source_words=1,
    )


def test_bundle_round_trip_preserves_alignment_and_only_uses_revisions(tmp_path):
    root = make_bundle(tmp_path)
    (root / "manuscript/00001.md").write_text("Cô đợi.", encoding="utf-8")
    assert assemble_editorial_bundle(root) == "Cô đợi.\n\nAnh không bao giờ đến."
    assert (root / "draft/00001.md").read_text(encoding="utf-8") == "Cô chờ."
    assert make_bundle(tmp_path) != root  # later export never replaces edits


@pytest.mark.parametrize("tamper", ["source", "draft", "missing", "extra", "empty", "symlink", "order"])
def test_bundle_rejects_broken_references_and_alignment(tmp_path, tamper):
    import json
    root = make_bundle(tmp_path)
    if tamper in ("source", "draft"):
        (root / tamper / "00001.md").write_text("Changed", encoding="utf-8")
    elif tamper == "missing":
        (root / "manuscript/00001.md").unlink()
    elif tamper == "extra":
        (root / "manuscript/extra.md").write_text("extra", encoding="utf-8")
    elif tamper == "empty":
        (root / "manuscript/00001.md").write_text(" ", encoding="utf-8")
    elif tamper == "symlink":
        (root / "manuscript/00001.md").unlink()
        (root / "manuscript/00001.md").symlink_to(root / "draft/00001.md")
    else:
        manifest_path = root / "manifest.json"
        data = json.loads(manifest_path.read_text())
        data["segments"].reverse()
        manifest_path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        assemble_editorial_bundle(root)


def test_bundle_rejects_unaligned_translation_before_writing(tmp_path):
    with pytest.raises(ValueError):
        export_editorial_bundle([_Chunk("A")], [], DocumentDNA(), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("model,has_temperature", [("gemini-3.8-flash", False),
                                                  ("gemini-3.7-flash", False),
                                                  ("gemini-2.0-flash", True)])
@pytest.mark.parametrize("vertex", [False, True])
def test_gemini_request_uses_selected_model_and_supported_sampling(model, has_temperature, vertex, monkeypatch):
    monkeypatch.setenv("USE_VERTEX_AI", "true" if vertex else "false")
    client = UnifiedLLMClient(preferred_provider="gemini", model=model)
    client._current_provider = "gemini"
    response = SimpleNamespace(usage=None, choices=[SimpleNamespace(
        finish_reason="stop", message=SimpleNamespace(content="Cô đợi."),
    )])
    create = AsyncMock(return_value=response)
    client._get_client = AsyncMock(return_value=SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
    ))
    result = asyncio.run(client._call_provider(
        [{"role": "user", "content": "Translate"}], 8192, None, False, temperature=0.3,
    ))
    assert create.call_args.kwargs["model"] == ("google/" + model if vertex else model)
    assert ("temperature" in create.call_args.kwargs) is has_temperature
    assert result.usage.model == ("google/" + model if vertex else model) and result.content == "Cô đợi."
    assert UnifiedLLMClient.PROVIDER_CONFIG["gemini"]["text_model"] == "gemini-2.0-flash"


def test_model_only_request_resolves_gemini_before_preflight():
    assert UnifiedLLMClient.resolve_text_provider("auto", "gemini-3.8-flash") == "gemini"
    assert UnifiedLLMClient.resolve_text_provider(None, "gemini-3.7-flash") == "gemini"
    with pytest.raises(ValueError):
        UnifiedLLMClient.resolve_text_provider("openai", "gemini-3.8-flash")


@pytest.mark.parametrize("profile", ["novel", "auto"])
@pytest.mark.parametrize("verification_score", [None, 1.0])
def test_novel_pipeline_exports_source_aligned_handoff(tmp_path, monkeypatch, profile, verification_score):
    import core_v2.orchestrator as orch
    from core_v2.semantic_chunker import SemanticChunker

    monkeypatch.setattr(orch, "_cfg", lambda name, default: name == "strip_running_furniture")
    import core_v2.text_cleanup as cleanup
    def must_not_strip(*args, **kwargs):
        pytest.fail("EPUB structure must not be treated as PDF furniture")
    monkeypatch.setattr(cleanup, "strip_running_furniture", must_not_strip)
    pub = _make_publisher(FakeClient(reply="Cô đợi. Anh chẳng đến."))
    pub.output_dir = tmp_path
    pub._semaphore = asyncio.Semaphore(2)
    pub.chunker = SemanticChunker()
    pub.glossary_ids = []
    pub.glossary_max_terms = 80
    pub.auto_glossary_enabled = False
    pub.enable_verification = True
    pub.verifier = SimpleNamespace(verify=AsyncMock(return_value=SimpleNamespace(
        overall_quality=SimpleNamespace(value="unverified" if verification_score is None else "good"),
        score=verification_score,
    )))
    pub._extract_dna = AsyncMock(return_value=DocumentDNA(language="en", genre="novel"))
    # Exercise the real bilingual copyedit and ensure all downstream consumers
    # use its accepted chunks, including auto-resolved novel jobs.
    pub.chunker.chunk = AsyncMock(return_value=[_Chunk("She waited.", i) for i in range(4)])
    pub._translate_chunks = AsyncMock(return_value=["Cô đứng chờ."] * 4)
    pub.llm_client.reply = json.dumps([{"id": i, "translation": "Cô đứng đợi."} for i in range(4)])

    async def convert(content, *args, **kwargs):
        path = tmp_path / "draft.md"
        path.write_text(content, encoding="utf-8")
        return path

    pub._convert = convert
    job = asyncio.run(pub.publish("She waited. He never came.", "en", "vi",
                                  profile_id=profile, output_format="md", use_vision=False,
                                  source_format=".epub"))
    assert job.status == orch.JobStatus.COMPLETE, job.error
    assert job.editorial_path.is_dir()
    assert assemble_editorial_bundle(job.editorial_path) == job.assembled_content
    assert job.translated_chunks == ["Cô đứng đợi."] * 4
    assert job.output_path.read_text() == job.assembled_content
    assert pub.verifier.verify.call_args.args[1] == job.translated_chunks
    assert (job.editorial_path / "source/00001.md").read_text() == "\n\n".join(["She waited."] * 4)


def test_assembly_cli_refuses_overwrite(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    bundle = make_bundle(tmp_path)
    output = tmp_path / "edited.md"
    script = Path(__file__).resolve().parents[2] / "scripts/assemble_editorial.py"
    command = [sys.executable, str(script), str(bundle), str(output)]
    first = subprocess.run(command, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr
    original = output.read_bytes()
    second = subprocess.run(command, capture_output=True, text=True)
    assert second.returncode != 0
    assert output.read_bytes() == original
