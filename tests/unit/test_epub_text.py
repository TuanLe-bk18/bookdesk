from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import pytest

from api.services.epub_text import extract_epub_text


def _epub(tmp_path: Path, members: dict[str, str]) -> Path:
    path = tmp_path / "book.epub"
    with ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def _valid_members(*, first: str, second: str, nav_properties: str = "") -> dict[str, str]:
    return {
        "META-INF/container.xml": """<?xml version='1.0'?><container><rootfiles>
            <rootfile full-path='OPS/package.opf'/></rootfiles></container>""",
        "OPS/package.opf": f"""<?xml version='1.0'?><package><manifest>
            <item id='first' href='text/first.xhtml'/>
            <item id='second' href='text/second.xhtml' properties='{nav_properties}'/>
            </manifest><spine><itemref idref='first'/><itemref idref='second'/></spine></package>""",
        "OPS/text/first.xhtml": first,
        "OPS/text/second.xhtml": second,
    }


def test_reads_spine_order_not_zip_order_and_omits_head_and_nav(tmp_path: Path) -> None:
    members = _valid_members(
        first="""<html><head><title>Leaked title</title><style>.x{color:red}</style></head>
            <body><nav>Leaked navigation</nav><h1>First chapter</h1><p>First prose.</p></body></html>""",
        second="<html><body><p>Second prose.</p></body></html>",
    )
    # Deliberately write the second document first. The OPF spine still wins.
    reordered = {key: members[key] for key in (
        "META-INF/container.xml", "OPS/package.opf", "OPS/text/second.xhtml", "OPS/text/first.xhtml"
    )}

    text = extract_epub_text(_epub(tmp_path, reordered))

    assert text == "# First chapter\n\nFirst prose.\n\n---\n\nSecond prose."
    assert "Leaked" not in text


def test_preserves_semantic_and_css_inline_formats_including_nested_markup(tmp_path: Path) -> None:
    members = _valid_members(
        first="""<html><head><link rel='stylesheet' href='../styles/book.css'/></head><body>
            <p>Plain <em>italic <strong>and bold</strong></em> <s>gone</s>.</p>
            <p><span class='epub-i-strk'>Crossed emphasis</span> <b>weight</b>.</p>
            </body></html>""",
        second="<html><body><h1>Next</h1><p>Done.</p></body></html>",
    )
    members["OPS/styles/book.css"] = ".epub-i-strk { font-style: italic; text-decoration: line-through; }"

    text = extract_epub_text(_epub(tmp_path, members))

    assert "*italic* ***and bold***" in text
    assert "~~gone~~" in text
    assert "~~*Crossed emphasis*~~" in text
    assert "**weight**" in text
    assert "# Next" in text


def test_skips_manifest_navigation_document_even_when_in_spine(tmp_path: Path) -> None:
    members = _valid_members(
        first="<html><body><p>Prose.</p></body></html>",
        second="<html><body><p>Table of contents leak.</p></body></html>",
        nav_properties="nav",
    )

    assert extract_epub_text(_epub(tmp_path, members)) == "Prose."


@pytest.mark.parametrize(
    ("members", "message"),
    [
        ({}, "container.xml"),
        (
            {
                "META-INF/container.xml": "<container><rootfiles><rootfile full-path='package.opf'/></rootfiles></container>",
                "package.opf": "<package><manifest><item id='a' href='text.xhtml'/></manifest></package>",
            },
            "spine",
        ),
        (
            {
                "META-INF/container.xml": "<container><rootfiles><rootfile full-path='package.opf'/></rootfiles></container>",
                "package.opf": "<package><manifest><item id='a' href='text.xhtml'/></manifest><spine><itemref idref='a'/></spine></package>",
                "text.xhtml": "<html><body><p>unterminated</body></html>",
            },
            "malformed XML",
        ),
    ],
)
def test_rejects_malformed_epub_with_clear_value_error(tmp_path: Path, members: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        extract_epub_text(_epub(tmp_path, members))


def test_rejects_external_or_escaping_manifest_path(tmp_path: Path) -> None:
    members = {
        "META-INF/container.xml": "<container><rootfiles><rootfile full-path='package.opf'/></rootfiles></container>",
        "package.opf": """<package><manifest><item id='a' href='https://example.invalid/book.xhtml'/></manifest>
            <spine><itemref idref='a'/></spine></package>""",
    }

    with pytest.raises(ValueError, match="external archive reference"):
        extract_epub_text(_epub(tmp_path, members))


def test_mixed_body_text_breaks_and_quoted_paragraphs_are_not_dropped(tmp_path):
    members = _valid_members(
        first='<html><body>Lead <em>word</em>.<div>Direct prose.<p>Paragraph<br/>continued.</p>Tail.</div><blockquote><p>One.</p><p>Two.</p></blockquote>End.</body></html>',
        second='<html><body><p>Last.</p></body></html>',
    )
    text = extract_epub_text(_epub(tmp_path, members))
    for expected in ["Lead *word*.", "Direct prose.", "Paragraph\ncontinued.", "Tail.", "> One.\n> \n> Two.", "End."]:
        assert expected in text


def test_anchor_wrapped_headings_remain_headings(tmp_path):
    members = _valid_members(
        first='<html><body><a id="part"><h1>Part One</h1></a><p>Prose.</p></body></html>',
        second='<html><body><h1>Part Two</h1><p>End.</p></body></html>',
    )
    text = extract_epub_text(_epub(tmp_path, members))
    assert text.startswith("# Part One\n\nProse.")
    assert "# Part Two" in text
