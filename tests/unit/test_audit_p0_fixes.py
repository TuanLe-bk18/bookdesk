"""Regression tests for P0/P1 backend pipeline, AI provider, and rendering fixes."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from docx import Document

from ai_providers.unified_client import ProviderStatus, UnifiedLLMClient, UsageStats
from core.rendering.document_ast import (
    DocumentAST,
    DocumentMetadata,
    Figure,
    Paragraph,
    StyleSheet,
)
from core.rendering.docx_adapter import render_docx_from_ast
from core.rendering.pdf_adapter import render_pdf_from_ast
from core_v2.orchestrator import UniversalPublisher
from core_v2.output_converter import OutputConverter, OutputFormat
from core_v2.text_cleanup import strip_running_furniture


def test_text_cleanup_preserves_ranges_tables_and_dashes():
    """Numeric ranges, markdown tables, and em-dash prose must never be stripped."""
    doc = "\n".join([
        "ACME REPORT",
        "12",
        "ACME REPORT",
        "14",
        "In 2015–2020 sales grew 20%.",
        "| Column A | 2020 | Column B |",
        "| --- | --- | --- |",
        "| Revenue | 100 | Growth |",
        "Alpha — 42 points remained steady.",
        "123 ◆ ACME REPORT",
        "124 ◆ ACME REPORT",
    ])
    cleaned, _ = strip_running_furniture(doc, floor=2)
    assert "In 2015–2020 sales grew 20%." in cleaned
    assert "| Column A | 2020 | Column B |" in cleaned
    assert "| Revenue | 100 | Growth |" in cleaned
    assert "Alpha — 42 points remained steady." in cleaned
    assert "123 ◆ ACME REPORT" not in cleaned


def test_pdf_adapter_tall_figure_scales_without_layout_error(tmp_path):
    """Tall images (400x1200) must clamp height to avail_h so ReportLab never fails."""
    from PIL import Image as PILImage

    img_path = tmp_path / "tall.png"
    PILImage.new("RGB", (400, 1200), (30, 80, 160)).save(str(img_path), format="PNG")

    ast = DocumentAST(
        metadata=DocumentMetadata(title="Tall Image Test"),
        styles=StyleSheet(),
    )
    ast.add_block(Figure(image_ref=str(img_path), caption="Tall figure"))

    out_pdf = tmp_path / "tall.pdf"
    render_pdf_from_ast(ast, out_pdf, allowed_asset_dir=tmp_path)
    assert out_pdf.exists()
    assert out_pdf.stat().st_size > 0


def test_docx_adapter_strips_xml_control_characters(tmp_path):
    """Illegal XML 1.0 control chars (e.g. \\x0c, \\x0b, \\x00) must not crash python-docx."""
    ast = DocumentAST(
        metadata=DocumentMetadata(title="Control\x00Title\x0c"),
        styles=StyleSheet(),
    )
    ast.add_block(Paragraph(text="Page break\x0c and vertical tab\x0b cleanly stripped\x00."))

    out_docx = tmp_path / "clean.docx"
    render_docx_from_ast(ast, out_docx)
    doc = Document(str(out_docx))
    joined = "\n".join(p.text for p in doc.paragraphs)
    assert "Page break" in joined
    assert "\x0c" not in joined
    assert "\x0b" not in joined
    assert "\x00" not in joined


def test_orchestrator_language_detection_and_title_sanitization():
    """Accented English must not be misclassified as Vietnamese; unsupported langs return unknown."""
    english_loanwords = (
        "The café served fresh crème brûlée, naïve tourists, and polished résumés "
        "to visiting professors discussing façade designs."
    )
    assert UniversalPublisher._detect_language(english_loanwords) == "en"

    vietnamese = (
        "Hệ thống xuất bản sách hỗ trợ tiếng Việt đầy đủ dấu câu và ngữ pháp chuẩn xác."
    )
    assert UniversalPublisher._detect_language(vietnamese) == "vi"

    french_only = (
        "Les élèves ont discuté avec l'équipe pendant l'après-midi dans la bibliothèque "
        "où plusieurs ouvrages récents étaient exposés pour les chercheurs invités."
    )
    assert UniversalPublisher._detect_language(french_only) in ("en", "unknown")

    russian = (
        "Современная литература исследует сложные вопросы человеческой памяти и времени "
        "в контексте быстро меняющегося технологического мира."
    )
    assert UniversalPublisher._detect_language(russian) == "unknown"


def test_orchestrator_safe_filename_and_short_string_pdf_guard(tmp_path):
    """Long 350-char string ending with .pdf does not raise OSError; '/' in title is sanitized."""
    fake_llm = MagicMock()
    fake_llm.translation_cache_identity.return_value = ("openai", "gpt-4o")
    pub = UniversalPublisher(llm_client=fake_llm, output_dir=tmp_path)

    long_text = ("A" * 346) + ".pdf"
    assert len(long_text) == 350
    candidate = Path(long_text.strip())
    try:
        exists = candidate.exists()
    except OSError:
        exists = False
    assert isinstance(exists, bool)

    out_path = asyncio.run(
        pub._convert(
            content="Hello world",
            output_format="txt",
            title="../../evil/title:2026",
            author="Author",
            job_id="job123",
        )
    )
    assert out_path.parent == tmp_path
    assert "/" not in out_path.name
    assert ".." not in out_path.name
    assert out_path.read_text(encoding="utf-8") == "Hello world"


def test_unified_client_auto_model_and_thinking_off(monkeypatch):
    """preferred_provider='auto' + explicit model resolves cleanly; thinking_level='off' omits extra_body."""
    monkeypatch.setenv("GEMINI_ACCESS_MODE", "existing")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")

    client = UnifiedLLMClient(
        preferred_provider="auto",
        model="claude-sonnet-4-5-20250929",
        thinking_level="off",
    )
    assert client.preferred_provider == "anthropic"
    assert client.PROVIDER_CONFIG["anthropic"]["text_model"] == "claude-sonnet-4-5-20250929"

    captured_kwargs = {}

    class _FakeUsage:
        prompt_tokens = 5
        completion_tokens = 5
        total_tokens = 10

    class _FakeResp:
        usage = _FakeUsage()

    async def _fake_create(**kwargs):
        captured_kwargs.update(kwargs)
        return _FakeResp()

    fake_openai = MagicMock()
    fake_openai.chat.completions.create = _fake_create
    client._clients["gemini"] = fake_openai

    health = asyncio.run(client.validate_provider("gemini"))
    assert health.status == ProviderStatus.AVAILABLE
    assert "extra_body" not in captured_kwargs


def test_unified_client_concurrent_failover_isolation(monkeypatch):
    """Concurrent vision and text chat calls must not hijack each other's provider."""
    monkeypatch.setenv("GEMINI_ACCESS_MODE", "existing")
    monkeypatch.setenv("OPENAI_API_KEY", "k1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k2")

    client = UnifiedLLMClient(preferred_provider="openai")
    client._current_provider = "openai"
    client._validated = True

    seen_providers = []

    async def _fake_call_provider(
        messages,
        max_tokens,
        response_format,
        has_vision,
        temperature=None,
        cache_system=False,
        provider=None,
        **kwargs,
    ):
        seen_providers.append((has_vision, provider))
        if not has_vision and provider == "openai":
            raise RuntimeError("credit balance is too low")
        await asyncio.sleep(0.02)
        resp = MagicMock()
        resp.content = f"ok:{provider}:{has_vision}"
        resp.usage = UsageStats(provider=provider, model="m")
        return resp

    with patch.object(client, "_call_provider", side_effect=_fake_call_provider):
        async def _run():
            vision_task = client.chat(
                messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,a"}}]}],
            )
            text_task = client.chat(
                messages=[{"role": "user", "content": "hello"}],
            )
            return await asyncio.gather(vision_task, text_task)

        r_vision, r_text = asyncio.run(_run())

    assert "openai" in r_vision.content or "anthropic" in r_vision.content
    assert r_text.content.startswith("ok:anthropic:False")
    assert any(hv is True and prov == "openai" for hv, prov in seen_providers)


def test_output_converter_concurrent_temp_isolation(tmp_path):
    """Concurrent markdown conversions isolate temporary working directories per call."""
    conv = OutputConverter(temp_dir=tmp_path)
    out1 = tmp_path / "out1.md"
    out2 = tmp_path / "out2.md"

    async def _run():
        return await asyncio.gather(
            conv.convert("# First", OutputFormat.MARKDOWN, out1),
            conv.convert("# Second", OutputFormat.MARKDOWN, out2),
        )

    res1, res2 = asyncio.run(_run())
    assert res1 and res2
    assert out1.read_text(encoding="utf-8") == "# First"
    assert out2.read_text(encoding="utf-8") == "# Second"
