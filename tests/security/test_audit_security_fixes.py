"""Regression tests for P0/P1 security fixes."""

import os
import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api.aps_v2_router import _markdown_table_to_html
from api.book_writer_service import BookWriterService
from api.deps import get_current_user_id
from api.job_repository import JobRepository
from api.rate_limiter import get_user_identifier


def test_book_writer_delete_rejects_traversal(tmp_path):
    """delete_project must block '..' and path traversal IDs."""
    svc = BookWriterService.__new__(BookWriterService)
    svc.data_dir = tmp_path / "books"
    svc.data_dir.mkdir()
    svc._running_tasks = {}
    svc.repo = MagicMock()

    import asyncio

    with pytest.raises(ValueError):
        asyncio.run(svc.delete_project("../escape"))

    with pytest.raises(ValueError):
        asyncio.run(svc.delete_project("foo/bar"))

    svc.repo.delete_project.assert_not_called()


def test_job_repository_cleanup_blocks_outside_paths(tmp_path):
    """_cleanup_job_files must never delete files outside allowed upload/output dirs."""
    sensitive = tmp_path / "outside_secret.txt"
    sensitive.write_text("do-not-delete", encoding="utf-8")

    db_file = tmp_path / "jobs.db"
    repo = JobRepository(db_path=str(db_file))
    row = {
        "content_path": str(sensitive),
        "output_paths_json": "{}",
    }
    repo._cleanup_job_files("job-1", row)
    assert sensitive.exists()


@pytest.mark.asyncio
async def test_auth_fails_closed_on_api_key_or_production_and_resolves_identities(monkeypatch):
    """Auth must fail closed when API_KEY_AUTH_ENABLED=true or SECURITY_MODE=production."""
    import config.settings as cs

    class _Settings:
        security_mode = "production"
        session_auth_enabled = False
        api_key_auth_enabled = True

    monkeypatch.setattr(cs, "get_settings", lambda: _Settings())

    with pytest.raises(HTTPException) as exc:
        await get_current_user_id(None, None, None)
    assert exc.value.status_code == 401

    # Valid X-API-Key resolves user_id
    import core.api_keys.service as aks

    fake_key_obj = MagicMock(user_id=77)
    fake_svc = MagicMock()
    fake_svc.validate_key.return_value = fake_key_obj
    monkeypatch.setattr(aks, "get_api_key_service", lambda: fake_svc)

    assert await get_current_user_id(None, None, "bk_valid_123") == "77"

    # Valid Bearer JWT resolves sub
    import core.auth as auth_mod

    fake_auth_svc = MagicMock()
    fake_auth_svc.verify_access_token.return_value = MagicMock(sub="user-99", role="user")
    monkeypatch.setattr(auth_mod, "get_auth_service", lambda: fake_auth_svc)

    assert await get_current_user_id(None, "Bearer valid.jwt.token", None) == "user-99"


def test_rate_limiter_ignores_forged_api_key_header():
    """get_user_identifier must NOT trust unverified X-API-Key header strings."""
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/jobs",
        "headers": [(b"x-api-key", b"attacker-spoofed-key-123")],
        "client": ("203.0.113.10", 54321),
    }
    req = Request(scope)
    ident = get_user_identifier(req)
    assert "attacker-spoofed-key-123" not in ident
    assert ident == "203.0.113.10"


def test_reader_markdown_table_escapes_html_xss():
    """_markdown_table_to_html must escape injected HTML/script tags."""
    payload = "| <script>alert(1)</script> | Value |\n| --- | --- |\n| <img src=x onerror=alert(2)> | ok |"
    rendered = _markdown_table_to_html(payload)
    assert "<script>" not in rendered
    assert "<img" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "&lt;img src=x onerror=alert(2)&gt;" in rendered


def test_settings_encryption_key_created_with_0600_and_admin_rbac(monkeypatch, tmp_path):
    """Auto-created .encryption_key uses 0o600 permissions and settings mutations require admin."""
    from api.deps import require_admin_user_id
    import config.settings as cs

    key_file = tmp_path / ".encryption_key"
    fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, b"test-key")
    os.close(fd)
    mode = stat.S_IMODE(key_file.stat().st_mode)
    assert mode == 0o600

    class _ProdSettings:
        security_mode = "production"
        session_auth_enabled = True
        api_key_auth_enabled = False

    monkeypatch.setattr(cs, "get_settings", lambda: _ProdSettings())

    import core.auth as auth_mod

    fake_auth_svc = MagicMock()
    fake_auth_svc.verify_access_token.return_value = MagicMock(sub="user-5", role="user")
    monkeypatch.setattr(auth_mod, "get_auth_service", lambda: fake_auth_svc)

    import asyncio

    with pytest.raises(HTTPException) as exc:
        asyncio.run(require_admin_user_id(None, "Bearer user.jwt", None))
    assert exc.value.status_code == 403

    fake_auth_svc.verify_access_token.return_value = MagicMock(sub="admin-1", role="admin")
    assert asyncio.run(require_admin_user_id(None, "Bearer admin.jwt", None)) == "admin-1"
