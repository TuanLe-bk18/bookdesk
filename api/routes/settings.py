"""Settings API routes — CRUD per section."""

from fastapi import APIRouter, Depends, HTTPException, Request
from dataclasses import asdict

from api.deps import require_admin_user_id

from api.schemas.settings import (
    GeneralSettingsSchema,
    TranslationSettingsSchema,
    BookWriterSettingsSchema,
    ApiKeySettingsSchema,
    ExportSettingsSchema,
    AdvancedSettingsSchema,
)
from core.settings.service import get_settings_service
from ai_providers.gemini_access_config import GeminiAccessConfig

router = APIRouter(prefix="/api/settings", tags=["Settings"])

SECTION_SCHEMAS = {
    "general": GeneralSettingsSchema,
    "translation": TranslationSettingsSchema,
    "book_writer": BookWriterSettingsSchema,
    "api_keys": ApiKeySettingsSchema,
    "export": ExportSettingsSchema,
    "advanced": AdvancedSettingsSchema,
    "gemini_access": GeminiAccessConfig,
}


@router.get("/")
async def get_all_settings():
    """Get all settings (API keys masked)."""
    svc = get_settings_service()
    all_s = svc.load()
    result = {}
    for section in SECTION_SCHEMAS:
        obj = getattr(all_s, section)
        if section in ("api_keys", "gemini_access"):
            result[section] = obj.to_masked_dict()
        else:
            result[section] = asdict(obj)
    return result


@router.get("/gemini-access/status")
async def gemini_access_status():
    """Local counters/configuration only; never spend quota on a readiness probe."""
    from ai_providers.gemini_access import access_status
    return access_status()


@router.get("/{section}")
async def get_section(section: str):
    """Get a single settings section."""
    if section not in SECTION_SCHEMAS:
        raise HTTPException(404, f"Unknown section: {section}")
    svc = get_settings_service()
    return svc.load_section(section)


@router.put("/{section}", dependencies=[Depends(require_admin_user_id)])
async def update_section(section: str, request: Request):
    """Update a settings section."""
    if section not in SECTION_SCHEMAS:
        raise HTTPException(404, f"Unknown section: {section}")

    data = await request.json()

    # Validate via Pydantic schema
    schema_cls = SECTION_SCHEMAS[section]
    try:
        validated = schema_cls(**data)
    except Exception:
        # Pydantic errors can include submitted secrets in input_value.
        raise HTTPException(422, "Invalid settings; check field values, unique projects and quota limits") from None

    svc = get_settings_service()
    try:
        updated = svc.save_section(section, validated.model_dump())
    except ValueError as exc:
        raise HTTPException(422, "Invalid settings or stale masked credentials; enter the key again") from exc
    return updated


@router.post("/{section}/reset", dependencies=[Depends(require_admin_user_id)])
async def reset_section(section: str):
    """Reset a section to defaults."""
    if section not in SECTION_SCHEMAS:
        raise HTTPException(404, f"Unknown section: {section}")
    svc = get_settings_service()
    return svc.reset_section(section)
