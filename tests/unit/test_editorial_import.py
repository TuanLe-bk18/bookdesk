"""Editorial revision import is local-only: no model calls or uploads outward."""

import asyncio
import io
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from api.services.editorial_import import EditorialImportError, validate_editorial_revision
from core_v2.document_dna import DocumentDNA
from core_v2.editorial import export_editorial_bundle


class _Chunk:
    def __init__(self, content: str, index: int):
        self.content = content
        self.index = index


def _server_bundle(tmp_path: Path) -> bytes:
    root = export_editorial_bundle(
        [_Chunk("First English passage.", 0), _Chunk("Second English passage.", 1)],
        ["Bản nháp thứ nhất.", "Bản nháp thứ hai."],
        DocumentDNA(), tmp_path,
        target_source_words=1,
        max_source_words=100,
    )
    archive = shutil.make_archive(str(tmp_path / "editorial"), "zip", root)
    return Path(archive).read_bytes()


def _edited_bundle(original: bytes, replacements: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            if info.is_dir():
                continue
            target.writestr(info.filename, replacements.get(info.filename, source.read(info.filename)))
    return out.getvalue()


def test_import_binds_manuscript_to_server_reference_and_ignores_uploaded_manifest(tmp_path):
    server = _server_bundle(tmp_path)
    uploaded = _edited_bundle(server, {
        "manuscript/00001.md": "Bản biên tập thứ nhất.",
        "manifest.json": b'{"schema_version": 999, "segments": []}',
        "book-context.json": b'{"untrusted_extra": true}',
    })

    revision = validate_editorial_revision(server, uploaded)

    assert revision.segment_ids == ("00001", "00002")
    assert revision.markdown == "Bản biên tập thứ nhất.\n\nBản nháp thứ hai."


def test_import_rejects_tampered_reference_and_zip_traversal(tmp_path):
    server = _server_bundle(tmp_path)
    tampered = _edited_bundle(server, {"draft/00001.md": "Không phải bản nháp trên server.".encode()})
    with pytest.raises(EditorialImportError, match="Only manuscript"):
        validate_editorial_revision(server, tampered)

    dangerous = io.BytesIO()
    with zipfile.ZipFile(dangerous, "w") as archive:
        archive.writestr("../manuscript/00001.md", "x")
    with pytest.raises(EditorialImportError, match="unsafe path"):
        validate_editorial_revision(server, dangerous.getvalue())


def test_service_import_creates_unique_revision_outputs_without_overwriting_original(tmp_path, monkeypatch):
    import api.aps_v2_service as service_module
    import core_v2.output_converter as converter_module

    server_path = tmp_path / "server-editorial.zip"
    server_path.write_bytes(_server_bundle(tmp_path))
    edited = _edited_bundle(server_path.read_bytes(), {"manuscript/00002.md": "Bản sửa cuối.".encode()})

    class FakeConverter:
        def __init__(self, temp_dir):
            self.temp_dir = temp_dir

        async def convert_markdown_to_epub_professional(self, content, output_path, **kwargs):
            Path(output_path).write_bytes(b"epub revision")
            return output_path

        async def convert_markdown_to_docx_professional(self, content, output_path, **kwargs):
            Path(output_path).write_bytes(b"docx revision")
            return output_path

    monkeypatch.setattr(converter_module, "OutputConverter", FakeConverter)
    service = object.__new__(service_module.APSV2Service)
    service.base_dir = tmp_path
    service.output_dir = tmp_path / "outputs"
    service.output_dir.mkdir()
    from api.job_repository import JobRepository
    service._repo = JobRepository(str(tmp_path / "jobs.db"))
    service._jobs = {
        "job": {
            "status": service_module.JobStatusV2.COMPLETE,
            "source_file": "novel.epub",
            "target_language": "vi",
            "dna": SimpleNamespace(title="A Novel", author="An Author"),
            "output_paths": {"editorial": str(server_path), "epub": str(tmp_path / "original.epub")},
            "technical_params": {},
        }
    }
    original = tmp_path / "original.epub"
    original.write_bytes(b"original output")
    service._jobs["job"].update(job_id="job", source_language="en", profile_id="novel", output_formats=["epub"])
    service._repo.save(service._jobs["job"])

    first = asyncio.run(service.import_editorial_revision("job", edited))
    second = asyncio.run(service.import_editorial_revision("job", edited))

    assert first["revision_id"] != second["revision_id"]
    assert original.read_bytes() == b"original output"
    assert set(first["output_paths"]).isdisjoint(set(second["output_paths"]))
    assert all(Path(path).is_file() for path in first["output_paths"].values())
    assert service._jobs["job"]["output_paths"]["editorial"] == str(server_path)
    assert len(service._repo.get("job")["technical_params"]["editorial_revisions"]) == 2


def test_manuscript_only_upload_cannot_be_bound_to_wrong_book(tmp_path):
    server = _server_bundle(tmp_path)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("manuscript/00001.md", "Một sách khác.")
        archive.writestr("manuscript/00002.md", "Phần khác.")
    with pytest.raises(EditorialImportError, match="missing source"):
        validate_editorial_revision(server, data.getvalue())


def test_macos_wrapped_archive_preserves_matching_book(tmp_path):
    server = _server_bundle(tmp_path)
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(server)) as original, zipfile.ZipFile(output, "w") as archive:
        for info in original.infolist():
            if not info.is_dir():
                archive.writestr("My Edited Book/" + info.filename, original.read(info))
        archive.writestr("__MACOSX/._My Edited Book", b"metadata")
        archive.writestr("My Edited Book/.DS_Store", b"metadata")
    revision = validate_editorial_revision(server, output.getvalue())
    assert "Bản nháp" in revision.markdown
    assert revision.consistency["status"] == "needs_bilingual_review"


def test_concurrent_revision_persistence_keeps_every_output(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from api.job_repository import JobRepository
    from tests.unit.test_job_repository import _make_job
    repo = JobRepository(str(tmp_path / "jobs.db"))
    job = _make_job("job", status="complete")
    job["output_paths"] = {"epub": "original.epub"}
    repo.save(job)
    def append(i):
        repo.append_editorial_revision("job", {f"revision_{i}": f"{i}.epub"}, {"id": str(i)})
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(append, range(8)))
    saved = repo.get("job")
    assert len(saved["output_paths"]) == 9
    assert len(saved["technical_params"]["editorial_revisions"]) == 8
    with pytest.raises(ValueError, match="overwrite"):
        append(0)


def test_import_endpoint_rejects_a_different_job_owner(monkeypatch):
    import api.aps_v2_router as router
    from api.aps_v2_models import JobStatusV2
    from fastapi import HTTPException

    class Upload:
        filename = "review.zip"

        async def read(self, _size=-1):
            return b""

    service = Mock()
    service.get_job.return_value = {"status": JobStatusV2.COMPLETE, "user_id": "owner"}
    monkeypatch.setattr(router, "get_v2_service", lambda: service)

    with pytest.raises(HTTPException) as error:
        asyncio.run(router.import_editorial_revision(None, "job", Upload(), user_id="someone_else"))
    assert error.value.status_code == 403
    service.import_editorial_revision.assert_not_called()


def test_real_import_exports_readable_epub_and_preserves_emphasis(tmp_path):
    import api.aps_v2_service as module
    from api.job_repository import JobRepository
    from tests.unit.test_job_repository import _make_job
    server = tmp_path / "server.zip"
    server.write_bytes(_server_bundle(tmp_path))
    revised_text = "Cô *đợi* ~~chờ~~ bên cửa sổ."
    uploaded = _edited_bundle(server.read_bytes(), {"manuscript/00001.md": revised_text.encode()})
    service = object.__new__(module.APSV2Service)
    service.base_dir, service.output_dir = tmp_path, tmp_path / "out"
    service._repo = JobRepository(str(tmp_path / "jobs.db"))
    job = _make_job("job", status="complete")
    job["output_paths"] = {"editorial": str(server)}
    service._repo.save(job)
    service._jobs = {"job": job}
    result = asyncio.run(service.import_editorial_revision("job", uploaded))
    epub = next(Path(p) for k, p in result["output_paths"].items() if k.endswith("_epub"))
    with zipfile.ZipFile(epub) as archive:
        body = "\n".join(archive.read(name).decode() for name in archive.namelist() if name.endswith(".xhtml"))
    assert "<em>đợi</em>" in body and "<del>chờ</del>" in body
    md = next(Path(p) for k, p in result["output_paths"].items() if k.endswith("_md"))
    assert revised_text in md.read_text()
    assert server.read_bytes() == service.get_output_path("job", "editorial").read_bytes()
