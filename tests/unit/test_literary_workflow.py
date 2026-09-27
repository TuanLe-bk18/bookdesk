"""Local end-to-end handoff, format integrity and job wiring; no inference."""
import asyncio
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core_v2.document_dna import DocumentDNA
from core_v2.editorial import assemble_editorial_bundle, export_editorial_bundle
from tests.unit.test_engine_quickwins import _Chunk, _make_publisher


def test_editorial_groups_aligned_chunks_with_bounded_packets(tmp_path):
    chunks = [_Chunk((f"word{i} " * 600).strip(), i) for i in range(5)]
    drafts = [f"Bản dịch thứ {i}." for i in range(5)]
    root = export_editorial_bundle(chunks, drafts, DocumentDNA(), tmp_path)
    manifest = json.loads((root / "manifest.json").read_text())
    assert [e["chunk_indices"] for e in manifest["segments"]] == [[0, 1], [2, 3], [4]]
    assert [e["source_words"] for e in manifest["segments"]] == [1200, 1200, 600]
    assert assemble_editorial_bundle(root) == "\n\n".join(drafts)
    packet = (root / "packets/00002.md").read_text()
    assert chunks[2].content in packet and chunks[3].content in packet
    assert drafts[2] in packet and drafts[3] in packet
    assert "word1" in packet and "word4" in packet  # neighboring source context
    assert "Không nhận công" in packet
    assert "not_started" in (root / "review-progress.csv").read_text()


def test_editorial_never_crosses_explicit_part_start_or_splits_oversize_chunk(tmp_path):
    chunks = [_Chunk("Front matter."), _Chunk("# Part Two\n\n" + "word " * 1600, 1), _Chunk("End.", 2)]
    root = export_editorial_bundle(chunks, ["Đầu.", "Phần hai.", "Hết."], DocumentDNA(), tmp_path)
    entries = json.loads((root / "manifest.json").read_text())["segments"]
    assert [e["chunk_indices"] for e in entries] == [[0], [1], [2]]
    assert [e["over_word_budget"] for e in entries] == [False, True, False]


def test_short_language_detection_does_not_use_uninitialized_count():
    from core_v2.orchestrator import UniversalPublisher
    assert UniversalPublisher._detect_language("A title with few letters") == "unknown"
    assert UniversalPublisher._detect_language("Một tiêu đề tiếng Việt.") == "vi"


def test_thinking_setting_and_selected_model_are_part_of_cache_identity():
    from api.aps_v2_service import LLMClientAdapter
    client = LLMClientAdapter("gemini", model="gemini-3.8-flash", thinking_level="high")
    pub = _make_publisher(client)
    high = pub._chunk_cache_key("She waited.", "en", "vi", "novel", context="same")
    client._unified_client.thinking_level = "low"
    low = pub._chunk_cache_key("She waited.", "en", "vi", "novel", context="same")
    client._unified_client.PROVIDER_CONFIG["gemini"]["text_model"] = "gemini-3.7-flash"
    changed_model = pub._chunk_cache_key("She waited.", "en", "vi", "novel", context="same")
    assert len({high, low, changed_model}) == 3


@pytest.mark.parametrize("model", ["gemini-3.8-flash", "gemini-3.7-flash"])
def test_job_registers_editorial_zip_without_changing_fallback_or_thinking(tmp_path, monkeypatch, model):
    import api.aps_v2_service as service_module
    from core_v2.orchestrator import JobStatus

    root = export_editorial_bundle([_Chunk("She waited.")], ["Cô đợi."], DocumentDNA(), tmp_path)
    result = SimpleNamespace(status=JobStatus.COMPLETE, dna=None, chunks=[],
                             translated_chunks=[], assembled_content="", output_path=None,
                             verification=None, error=None, editorial_path=root)
    publisher = Mock()
    publisher.publish = AsyncMock(return_value=result)
    monkeypatch.setattr(service_module, "UniversalPublisher", Mock(return_value=publisher))
    adapter = Mock()
    adapter.get_usage_stats.return_value = {}
    factory = Mock(return_value=adapter)
    monkeypatch.setattr(service_module, "LLMClientAdapter", factory)
    service = object.__new__(service_module.APSV2Service)
    service.provider = "openai"
    service.output_dir = tmp_path
    service._repo = Mock()
    service._provider_stats = Mock()
    service._last_eqs_report = service._last_routing_decision = None
    service._jobs = {"job": {"source_file": "novel.epub", "source_language": "en",
                             "target_language": "vi", "profile_id": "novel",
                             "output_formats": ["md"], "output_paths": {}, "user_id": "owner"}}
    asyncio.run(service._process_job("job", "She waited.", model=model, use_vision=False, thinking_level="high"))
    assert factory.call_args.args == ("gemini",)
    assert factory.call_args.kwargs["model"] == model
    assert factory.call_args.kwargs["thinking_level"] == "high"
    assert callable(factory.call_args.kwargs["fallback_approval_callback"])
    assert publisher.publish.call_args.kwargs["source_format"] == ".epub"
    assert service._jobs["job"]["status"] == service_module.JobStatusV2.COMPLETE
    archive = service._jobs["job"]["output_paths"]["editorial"]
    with zipfile.ZipFile(archive) as z:
        assert "packets/00001.md" in z.namelist()
        assert "decisions.md" in z.namelist()
    service._repo.mark_complete.assert_called_once()


def test_editorial_download_mime_and_ownership(tmp_path, monkeypatch):
    import api.aps_v2_router as router
    from api.aps_v2_service import JobStatusV2
    from fastapi import HTTPException
    archive = tmp_path / "review.zip"
    archive.write_bytes(b"archive placeholder")
    service = Mock()
    service.get_job.return_value = {"status": JobStatusV2.COMPLETE, "user_id": "owner"}
    service.get_output_path.return_value = archive
    monkeypatch.setattr(router, "get_v2_service", lambda: service)
    response = asyncio.run(router.download_output("job", "editorial", user_id="owner"))
    assert response.media_type == "application/zip"
    assert response.filename == "review.zip"
    with pytest.raises(HTTPException) as error:
        asyncio.run(router.download_output("job", "editorial", user_id="someone_else"))
    assert error.value.status_code == 403


def test_strike_and_italic_survive_import_ast_docx_and_epub_export(tmp_path):
    from api.services.epub_text import extract_epub_text
    from core.rendering.document_extractor import extract_text, extract_docx
    from core.rendering.document_ast import Paragraph, SceneBreak
    from core.rendering.docx_adapter import render_docx_from_ast
    from core.rendering.epub_adapter import render_epub_from_ast
    from core.rendering.ast_serialization import ast_from_json, ast_to_json
    from core.rendering.pdf_adapter import _runs_to_rl_markup
    from tests.unit.test_epub_text import _epub, _valid_members

    members = _valid_members(
        first='<html><body><h2>Part One</h2><p>A <span style="font-style:italic;text-decoration:line-through">wrong</span> word.</p></body></html>',
        second='<html><body><h2>Part Two</h2><p>Next.</p></body></html>',
    )
    md = tmp_path / "input.md"
    md.write_text(extract_epub_text(_epub(tmp_path, members)))
    ast = ast_from_json(ast_to_json(extract_text(md)))
    assert any(isinstance(b, SceneBreak) for b in ast.blocks)
    para = next(b for b in ast.blocks if isinstance(b, Paragraph))
    assert any(r.strike and r.italic and r.text == "wrong" for r in para.runs)
    assert "<strike><i>wrong</i></strike>" in _runs_to_rl_markup(para.runs)
    docx = tmp_path / "rendered.docx"
    render_docx_from_ast(ast, docx)
    docx_ast = extract_docx(docx)
    assert any(r.strike and r.italic for b in docx_ast.blocks if isinstance(b, Paragraph) for r in (b.runs or []))
    epub = tmp_path / "rendered.epub"
    render_epub_from_ast(ast, epub)
    with zipfile.ZipFile(epub) as z:
        body_files = [n for n in z.namelist() if "chap_" in n and n.endswith(".xhtml")]
        assert len(body_files) == 2
        body = "".join(z.read(n).decode() for n in body_files)
        assert "<del><em>wrong</em></del>" in body


def test_book_blockquote_does_not_expand_source_emphasis(tmp_path):
    from docx import Document
    from core.rendering.document_ast import Blockquote, DocumentAST, DocumentMetadata, create_book_stylesheet
    from core.rendering.docx_adapter import render_docx_from_ast
    ast = DocumentAST(metadata=DocumentMetadata(title="A book"), styles=create_book_stylesheet())
    ast.add_block(Blockquote(text="*Essay.* A thought outside the essay."))
    path = tmp_path / "quote.docx"
    render_docx_from_ast(ast, path)
    runs = [r for p in Document(path).paragraphs for r in p.runs]
    assert any(r.text == "Essay." and r.italic for r in runs)
    assert any("outside" in r.text and not r.italic for r in runs)


def test_approved_model_fallback_does_not_poison_original_cache_key():
    from tests.unit.test_engine_quickwins import FakeClient, FakeCache
    from core_v2.publishing_profiles import PROFILES
    class ChangingClient(FakeClient):
        model = "first-model"
        def translation_cache_identity(self):
            return "gemini", self.model
        async def chat(self, **kwargs):
            self.model = "fallback-model"
            return await super().chat(**kwargs)
    cache = FakeCache()
    pub = _make_publisher(ChangingClient(), cache)
    asyncio.run(pub._translate_chunk(_Chunk("She waited."), DocumentDNA(), PROFILES["novel"],
                                    "en", "vi", profile_id="novel"))
    assert cache.sets == 0
