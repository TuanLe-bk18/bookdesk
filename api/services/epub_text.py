"""Bounded, stdlib-only EPUB text extraction for the translation pipeline.

The extractor deliberately reads the EPUB reading order (container -> OPF ->
manifest -> spine).  It never trusts ZIP member order and never writes files
outside the archive.
"""

from __future__ import annotations

from pathlib import Path
import posixpath
import re
from typing import Iterable
from urllib.parse import urlsplit, unquote
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


_XML_SPACE = re.compile(r"[ \t\r\n]+")
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_CSS_CLASS = re.compile(r"\.([A-Za-z_][\w-]*)")
_IGNORED_ELEMENTS = {"head", "nav", "script", "style", "svg", "math"}
_BLOCK_ELEMENTS = {"p", "li", "blockquote", "pre"}


def extract_epub_text(path: Path) -> str:
    """Return EPUB body text in OPF spine order as lightweight Markdown.

    Head metadata, navigation documents, scripts and stylesheets are never
    emitted.  Paragraphs, headings, horizontal rules and basic inline emphasis
    are retained.  Invalid or incomplete EPUBs raise ``ValueError`` with a
    message intended for callers to show as an import failure.
    """
    try:
        with ZipFile(path) as archive:
            return _extract_from_archive(archive)
    except (OSError, BadZipFile) as exc:
        raise ValueError(f"Invalid EPUB archive: {exc}") from exc


def _extract_from_archive(archive: ZipFile) -> str:
    container = _parse_xml(_read_member(archive, "META-INF/container.xml"), "container.xml")
    rootfile = next(
        (element for element in container.iter() if _local_name(element.tag) == "rootfile"),
        None,
    )
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("Invalid EPUB: META-INF/container.xml has no rootfile")

    opf_path = _normalise_archive_path("", rootfile.get("full-path", ""))
    package = _parse_xml(_read_member(archive, opf_path), "OPF package")
    manifest = _manifest(package, opf_path)
    spine = _spine(package)

    sections: list[str] = []
    for item_id in spine:
        item = manifest.get(item_id)
        if item is None:
            raise ValueError(f"Invalid EPUB: spine item {item_id!r} is absent from manifest")
        document_path, properties = item
        # A navigation document may legally appear in the spine, but it is not
        # source prose and must not contaminate translation input.
        if "nav" in properties.split():
            continue

        root = _parse_xml(_read_member(archive, document_path), f"spine document {document_path}")
        body = next((element for element in root.iter() if _local_name(element.tag) == "body"), None)
        if body is None:
            raise ValueError(f"Invalid EPUB: spine document {document_path!r} has no body")

        css_rules = _css_rules(archive, root, document_path)
        blocks = list(_body_blocks(body, css_rules))
        if not blocks:
            continue
        if sections and not any(block.startswith("# ") for block in blocks):
            # EPUB chapter files often have no h1.  This keeps their boundary
            # without fabricating a title that later models could translate.
            sections.append("---")
        sections.extend(blocks)

    text = "\n\n".join(sections).strip()
    if not text:
        raise ValueError("Invalid EPUB: spine contains no readable body text")
    return text


def _manifest(package: ET.Element, opf_path: str) -> dict[str, tuple[str, str]]:
    manifest_element = next(
        (element for element in package.iter() if _local_name(element.tag) == "manifest"),
        None,
    )
    if manifest_element is None:
        raise ValueError("Invalid EPUB: OPF package has no manifest")

    manifest: dict[str, tuple[str, str]] = {}
    for item in manifest_element:
        if _local_name(item.tag) != "item":
            continue
        item_id, href = item.get("id"), item.get("href")
        if item_id and href:
            manifest[item_id] = (
                _normalise_archive_path(opf_path, href),
                item.get("properties", ""),
            )
    if not manifest:
        raise ValueError("Invalid EPUB: OPF manifest has no usable items")
    return manifest


def _spine(package: ET.Element) -> list[str]:
    spine_element = next(
        (element for element in package.iter() if _local_name(element.tag) == "spine"),
        None,
    )
    if spine_element is None:
        raise ValueError("Invalid EPUB: OPF package has no spine")
    item_ids = [
        item.get("idref", "")
        for item in spine_element
        if _local_name(item.tag) == "itemref" and item.get("idref")
    ]
    if not item_ids:
        raise ValueError("Invalid EPUB: OPF spine has no readable items")
    return item_ids


def _body_blocks(body: ET.Element, css_rules: list[tuple[frozenset[str], set[str]]]) -> Iterable[str]:
    yield from _child_blocks(body, css_rules)


def _child_blocks(
    parent: ET.Element, css_rules: list[tuple[frozenset[str], set[str]]]
) -> Iterable[str]:
    """Keep mixed direct text and block children in their original order."""
    pending = [_normalise_text(parent.text)]

    def flush():
        text = "".join(pending).strip()
        pending.clear()
        return text

    for element in parent:
        tag = _local_name(element.tag)
        is_heading = tag in {"h1", "h2", "h3", "h4", "h5", "h6"}
        wraps_blocks = any(
            child is not element and _local_name(child.tag) in (
                _BLOCK_ELEMENTS | {"h1", "h2", "h3", "h4", "h5", "h6", "hr"}
            ) for child in element.iter()
        )
        if tag in _IGNORED_ELEMENTS:
            pass
        elif is_heading or wraps_blocks or tag in _BLOCK_ELEMENTS or tag in {"div", "section", "article", "main", "ul", "ol", "hr"}:
            text = flush()
            if text:
                yield text
            if is_heading:
                text = _render_inline(element, css_rules).strip()
                if text:
                    yield f"{'#' * int(tag[1])} {text}"
            elif tag == "blockquote":
                quote = "\n> \n".join("\n".join("> " + line for line in block.splitlines())
                                       for block in _child_blocks(element, css_rules))
                if quote:
                    yield quote
            elif tag == "pre":
                yield "```\n" + "".join(element.itertext()).strip() + "\n```"
            elif tag in _BLOCK_ELEMENTS:
                text = _render_inline(element, css_rules).strip()
                if text:
                    yield text
            elif tag == "hr":
                yield "---"
            else:
                yield from _child_blocks(element, css_rules)
        else:
            pending.append(_render_inline(element, css_rules))
        pending.append(_normalise_text(element.tail))
    text = flush()
    if text:
        yield text


def _render_inline(element: ET.Element, css_rules: list[tuple[frozenset[str], set[str]]]) -> str:
    # Emit disjoint styled spans instead of nested Markdown delimiter stacks.
    # All downstream renderers can then preserve overlapping emphasis exactly.
    spans = []

    def add(text, styles):
        if not text:
            return
        if spans and spans[-1][1] == styles:
            spans[-1] = (spans[-1][0] + text, styles)
        else:
            spans.append((text, styles))

    def walk(node, inherited):
        tag = _local_name(node.tag)
        if tag in _IGNORED_ELEMENTS:
            return
        if tag == "br":
            add("\n", frozenset())
            return
        styles = set(inherited) | _element_styles(node, css_rules)
        if tag in {"em", "i"}:
            styles.add("italic")
        if tag in {"strong", "b"}:
            styles.add("bold")
        if tag in {"del", "s", "strike"}:
            styles.add("strikethrough")
        active = frozenset(styles)
        add(_normalise_text(node.text), active)
        for child in node:
            walk(child, active)
            add(_normalise_text(child.tail), active)

    walk(element, frozenset())
    result = []
    for text, styles in spans:
        core = text.strip()
        if not core or not styles:
            result.append(text)
            continue
        leading = text[:len(text) - len(text.lstrip())]
        trailing = text[len(text.rstrip()):]
        marker = ("**" if "bold" in styles else "") + ("*" if "italic" in styles else "")
        core = marker + core + marker
        if "strikethrough" in styles:
            core = "~~" + core + "~~"
        result.append(leading + core + trailing)
    return "".join(result)


def _css_rules(
    archive: ZipFile, root: ET.Element, document_path: str
) -> list[tuple[frozenset[str], set[str]]]:
    css_sources: list[str] = []
    for element in root.iter():
        tag = _local_name(element.tag)
        if tag == "style" and element.text:
            css_sources.append(element.text)
        elif tag == "link" and "stylesheet" in element.get("rel", "").lower():
            href = element.get("href")
            if href:
                try:
                    css_sources.append(_read_member(archive, _normalise_archive_path(document_path, href)).decode("utf-8"))
                except UnicodeDecodeError as exc:
                    raise ValueError(f"Invalid EPUB: stylesheet {href!r} is not UTF-8") from exc
    return _parse_css_rules(css_sources)


def _parse_css_rules(sources: Iterable[str]) -> list[tuple[frozenset[str], set[str]]]:
    rules: list[tuple[frozenset[str], set[str]]] = []
    for source in sources:
        source = _CSS_COMMENT.sub("", source)
        for match in _CSS_RULE.finditer(source):
            declarations = match.group(2).lower()
            styles: set[str] = set()
            if re.search(r"font-style\s*:\s*italic\b", declarations):
                styles.add("italic")
            if re.search(r"font-weight\s*:\s*(bold|[6-9]00)\b", declarations):
                styles.add("bold")
            if re.search(r"text-decoration(?:-line)?\s*:\s*[^;}]*(line-through|strike)", declarations):
                styles.add("strikethrough")
            if not styles:
                continue
            for selector in match.group(1).split(","):
                # Descendant/pseudo selectors require a CSS engine; do not
                # incorrectly apply them to every element sharing a class.
                if not re.fullmatch(r"(?:\.[A-Za-z_][\w-]*)+", selector.strip()):
                    continue
                classes = frozenset(_CSS_CLASS.findall(selector))
                if classes:
                    rules.append((classes, styles))
    return rules


def _element_styles(
    element: ET.Element, css_rules: list[tuple[frozenset[str], set[str]]]
) -> set[str]:
    classes = frozenset(element.get("class", "").split())
    styles = {style for required, values in css_rules if required <= classes for style in values}
    inline = element.get("style", "").lower()
    if re.search(r"font-style\s*:\s*italic\b", inline):
        styles.add("italic")
    if re.search(r"font-weight\s*:\s*(bold|[6-9]00)\b", inline):
        styles.add("bold")
    if re.search(r"text-decoration(?:-line)?\s*:\s*[^;}]*(line-through|strike)", inline):
        styles.add("strikethrough")
    return styles


def _normalise_text(value: str | None) -> str:
    if not value:
        return ""
    # Decode entities exactly once (ElementTree already did so).
    return _XML_SPACE.sub(" ", value)


def _normalise_archive_path(base_path: str, href: str) -> str:
    parsed = urlsplit(href)
    if parsed.scheme or parsed.netloc:
        raise ValueError(f"Invalid EPUB: external archive reference {href!r}")
    relative = unquote(parsed.path)
    if not relative:
        raise ValueError("Invalid EPUB: empty archive reference")
    if relative.startswith("/"):
        relative = relative.lstrip("/")
        combined = relative
    else:
        combined = posixpath.join(posixpath.dirname(base_path), relative)
    normalised = posixpath.normpath(combined)
    if normalised in {"", "."} or normalised == ".." or normalised.startswith("../"):
        raise ValueError(f"Invalid EPUB: archive reference escapes package {href!r}")
    return normalised


def _read_member(archive: ZipFile, member: str) -> bytes:
    try:
        return archive.read(member)
    except KeyError as exc:
        raise ValueError(f"Invalid EPUB: required archive member {member!r} is missing") from exc


def _parse_xml(content: bytes, label: str) -> ET.Element:
    try:
        return ET.fromstring(content)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid EPUB: malformed XML in {label}") from exc


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()
