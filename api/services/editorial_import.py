"""Safe import of a locally edited bilingual editorial bundle.

The server-side export is the authority for source, draft and segment order.
An uploaded ZIP is only allowed to replace the matching ``manuscript/*.md``
files.  This module does no model inference and never extracts an archive to
disk.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import PurePosixPath
from typing import Dict, Iterable, List, Mapping, Tuple
from zipfile import BadZipFile, ZipFile


MAX_ARCHIVE_BYTES = 75 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_FILES = 20_000
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100


class EditorialImportError(ValueError):
    """The uploaded editorial bundle is invalid or cannot be bound to a job."""


@dataclass(frozen=True)
class EditorialRevision:
    """Validated editorial text and conservative review warnings."""

    markdown: str
    segment_ids: Tuple[str, ...]
    warnings: Tuple[str, ...]
    consistency: dict


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_symlink(info) -> bool:
    # UNIX file type bits live in the high 16 bits of external_attr.
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _safe_member_name(name: str) -> str:
    if "\\" in name or name.startswith(("/", "\\")) or "\x00" in name:
        raise EditorialImportError("Archive contains an unsafe path")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or any(part in ("", ".") for part in path.parts):
        raise EditorialImportError("Archive contains an unsafe path")
    return path.as_posix()


def _normalise_members(data: bytes) -> Dict[str, bytes]:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise EditorialImportError("Editorial ZIP exceeds the 75 MB upload limit")
    try:
        archive = ZipFile(io.BytesIO(data))
    except BadZipFile as exc:
        raise EditorialImportError("Editorial upload must be a valid ZIP file") from exc

    with archive:
        archive_infos = archive.infolist()
        for info in archive_infos:
            _safe_member_name(info.filename)
            if _is_symlink(info):
                raise EditorialImportError("Editorial ZIP must not contain symbolic links")
        infos = [info for info in archive_infos if not info.is_dir()]
        if not infos or len(infos) > MAX_FILES:
            raise EditorialImportError("Editorial ZIP has an invalid number of files")
        total = 0
        members: Dict[str, bytes] = {}
        for info in infos:
            name = _safe_member_name(info.filename)
            if name in members:
                raise EditorialImportError("Editorial ZIP contains duplicate paths")
            if info.file_size < 0 or info.file_size > MAX_MEMBER_BYTES:
                raise EditorialImportError("Editorial ZIP contains an oversized file")
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise EditorialImportError("Editorial ZIP expands beyond the allowed size")
            if info.compress_size and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
                raise EditorialImportError("Editorial ZIP has an unsafe compression ratio")
            if info.file_size and not info.compress_size:
                raise EditorialImportError("Editorial ZIP has an invalid compressed member")
            try:
                content = archive.read(info)
            except (BadZipFile, RuntimeError, NotImplementedError) as exc:
                raise EditorialImportError("Editorial ZIP contains an unreadable member") from exc
            if PurePosixPath(name).name == ".DS_Store" or name.startswith("__MACOSX/"):
                continue
            members[name] = content

    # ``shutil.make_archive`` writes files at the archive root, but accepting a
    # single enclosing folder makes a downloaded-and-rezipped bundle usable.
    first_parts = {PurePosixPath(name).parts[0] for name in members}
    if len(first_parts) == 1:
        prefix = next(iter(first_parts))
        if any(name.startswith(prefix + "/") for name in members):
            members = {name[len(prefix) + 1:]: value for name, value in members.items()}
    return members


def _text(members: Mapping[str, bytes], name: str, *, required: bool) -> str | None:
    raw = members.get(name)
    if raw is None:
        if required:
            raise EditorialImportError(f"Editorial ZIP is missing {name}")
        return None
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EditorialImportError(f"{name} must be UTF-8 text") from exc
    if "\x00" in value:
        raise EditorialImportError(f"{name} contains an invalid NUL character")
    return value


def _server_reference(server_zip: bytes) -> tuple[dict, Dict[str, bytes]]:
    members = _normalise_members(server_zip)
    manifest_text = _text(members, "manifest.json", required=True)
    try:
        manifest = json.loads(manifest_text)
    except json.JSONDecodeError as exc:
        raise EditorialImportError("Server editorial archive has an invalid manifest") from exc
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise EditorialImportError("Server editorial archive has an unsupported manifest")
    return manifest, members


def _paragraph_count(text: str) -> int:
    return sum(1 for part in text.split("\n\n") if part.strip())


def _review_warnings(draft: str, manuscript: str, segment_id: str) -> Iterable[str]:
    old_len, new_len = len(draft.strip()), len(manuscript.strip())
    if old_len and (new_len / old_len < 0.45 or new_len / old_len > 2.2):
        yield f"{segment_id}: độ dài thay đổi mạnh; cần đọc lại đủ đoạn để loại trừ thiếu/thừa ý."
    old_paragraphs, new_paragraphs = _paragraph_count(draft), _paragraph_count(manuscript)
    if old_paragraphs and (new_paragraphs == 0 or new_paragraphs / old_paragraphs < 0.4):
        yield f"{segment_id}: số đoạn giảm mạnh; cần kiểm tra chuyển đoạn và phần cuối."
    if _sha256_text(draft) == _sha256_text(manuscript):
        yield f"{segment_id}: chưa có thay đổi so với bản nháp."


def validate_editorial_revision(server_zip: bytes, uploaded_zip: bytes) -> EditorialRevision:
    """Bind an edited ZIP to the original server export and assemble it.

    The uploaded manifest and all uploaded hashes are ignored.  Source/draft
    files must exactly match the server archive, binding the upload to this book. Extra files
    such as ``book-context.json`` are ignored, while unexpected manuscript
    files are rejected so an editor cannot alter ordering or inject a segment.
    """
    manifest, server = _server_reference(server_zip)
    uploaded = _normalise_members(uploaded_zip)
    segments = manifest.get("segments")
    if not isinstance(segments, list) or not segments:
        raise EditorialImportError("Server editorial manifest has no segments")

    expected_ids = [entry.get("id") if isinstance(entry, dict) else None for entry in segments]
    canonical_ids = [f"{number:05d}" for number in range(1, len(expected_ids) + 1)]
    if expected_ids != canonical_ids:
        raise EditorialImportError("Server editorial manifest has an invalid segment order")

    for segment in segments:
        segment_id = segment["id"]
        for folder in ("source", "draft"):
            name = f"{folder}/{segment_id}.md"
            original = _text(server, name, required=True)
            expected_hash = segment.get(f"{folder}_sha256")
            if not isinstance(expected_hash, str) or _sha256_text(original) != expected_hash:
                raise EditorialImportError(f"Server editorial reference failed integrity validation: {name}")
            supplied = _text(uploaded, name, required=True)
            if supplied != original:
                raise EditorialImportError(f"Only manuscript files may be changed ({name} differs)")

    expected_manuscripts = {f"manuscript/{segment_id}.md" for segment_id in expected_ids}
    supplied_manuscripts = {name for name in uploaded if name.startswith("manuscript/")}
    if supplied_manuscripts != expected_manuscripts:
        raise EditorialImportError("Editorial ZIP must contain exactly the original manuscript segments")

    revised: List[str] = []
    warnings: List[str] = []
    for segment in segments:
        segment_id = segment["id"]
        draft = _text(server, f"draft/{segment_id}.md", required=True)
        manuscript = _text(uploaded, f"manuscript/{segment_id}.md", required=True)
        if not manuscript.strip():
            raise EditorialImportError(f"Manuscript segment {segment_id} is empty")
        revised.append(manuscript)
        warnings.extend(_review_warnings(draft, manuscript, segment_id))

    from api.services.consistency_checker import ConsistencyChecker
    source_texts = [_text(server, f"source/{segment_id}.md", required=True) for segment_id in expected_ids]
    report = ConsistencyChecker().check(source_texts, revised,
                                        source_language=manifest.get("source_lang", "en"),
                                        target_language=manifest.get("target_lang", "vi")).to_dict()
    # Heuristics assist review; do not label an imported manuscript "passed".
    report.pop("score", None)
    report.pop("passed", None)
    report["status"] = "needs_bilingual_review"
    if report["issues_found"]:
        warnings.append(f"Rà toàn sách phát hiện {report['issues_found']} điểm cần kiểm tra; xem báo cáo đi kèm.")
    return EditorialRevision(
        markdown="\n\n".join(revised),
        segment_ids=tuple(expected_ids),
        warnings=tuple(warnings),
        consistency=report,
    )
