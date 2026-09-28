"""Validated operator configuration for Gemini access; never provider entitlement."""
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

FLASH_MODELS = ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"]


class FreeProject(BaseModel):
    project_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    label: str = Field(default="", max_length=80)
    api_key: str = Field(default="", repr=False, max_length=512)
    rpm: int = Field(default=5, ge=1, le=10000)
    tpm: int = Field(default=250000, ge=1000, le=100000000)
    rpd: int = Field(default=20, ge=1, le=1000000)
    independent_model_quotas: bool = False
    free_tier_confirmed: bool = False


class GeminiAccessConfig(BaseModel):
    # Preserve existing environment routing until the user explicitly saves a mode.
    mode: Literal["existing", "paid", "free", "antigravity"] = "existing"
    paid_api_key: str = Field(default="", repr=False, max_length=512)
    paid_project_id: str = Field(default="paid", min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    paid_rpm: int = Field(default=60, ge=1, le=10000)
    paid_tpm: int = Field(default=250000, ge=1000, le=100000000)
    paid_rpd: int = Field(default=1000, ge=1, le=1000000)
    free_projects: list[FreeProject] = Field(default_factory=list, max_length=5)
    fallback_models: list[str] = Field(default_factory=lambda: list(FLASH_MODELS), min_length=1, max_length=3)
    bridge_url: str = ""
    bridge_token: str = Field(default="", repr=False, max_length=512)
    antigravity_model: str = Field(default="gemini-3.8-flash", min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_.-]+$")
    antigravity_timeout: int = Field(default=600, ge=30, le=1800)

    @field_validator("fallback_models")
    @classmethod
    def validate_models(cls, values):
        if len(set(values)) != len(values) or any(v not in FLASH_MODELS for v in values):
            raise ValueError("Choose unique Flash 3.8, 3.7 or 3.6 models")
        return values

    @field_validator("bridge_url")
    @classmethod
    def validate_bridge(cls, value):
        if not value:
            return value
        url = urlsplit(value)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "host.docker.internal"}
                or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}):
            raise ValueError("Bridge must be a local HTTP origin (localhost or host.docker.internal)")
        try:
            if not url.port:
                raise ValueError("Bridge requires an explicit port")
        except ValueError:
            raise ValueError("Bridge requires a valid port") from None
        return value.rstrip("/")

    @model_validator(mode="after")
    def unique_projects(self):
        ids = [p.project_id for p in self.free_projects]
        keys = [p.api_key for p in self.free_projects if p.api_key and "****" not in p.api_key]
        if len(ids) != len(set(ids)) or len(keys) != len(set(keys)):
            raise ValueError("Each free entry must have a distinct project and API key")
        return self


def masked_config(data: dict) -> dict:
    """No key prefix/suffix is returned; matching is by project ID, never index."""
    result = GeminiAccessConfig(**data).model_dump()
    for name in ("paid_api_key", "bridge_token"):
        result[name] = "********" if result[name] else ""
    for project in result["free_projects"]:
        project["api_key"] = "********" if project["api_key"] else ""
    return result
