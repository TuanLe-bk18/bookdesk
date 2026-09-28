"""Explicit Gemini billing routes. Free/AG routes never fail over to paid providers."""
import asyncio
import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from contextlib import nullcontext

from .antigravity_access import AntigravityError, call_antigravity, cli_path
from .gemini_access_config import GeminiAccessConfig
from .quota_ledger import QuotaLedger, day_bounds


def load_access_config():
    from core.settings.service import get_settings_service
    return GeminiAccessConfig(**asdict(get_settings_service().load().gemini_access))


def quota_ledger():
    path = os.environ.get("BOOKDESK_QUOTA_DB")
    return QuotaLedger(Path(path) if path else Path(__file__).resolve().parents[1] / "data" / "gemini_quota.sqlite3")


def scope_for(project, model):
    return f"free:{project.project_id}:{model if project.independent_model_quotas else 'shared'}"


def access_status(config=None, ledger=None):
    config = config or load_access_config()
    ledger = ledger or quota_ledger()
    rows = []
    for project in config.free_projects:
        for model in config.fallback_models if project.independent_model_quotas else ["shared"]:
            rows.append({"project_id": project.project_id, "model": model, "rpd": project.rpd,
                         **ledger.usage(scope_for(project, model))})
    return {"mode": config.mode, "free_usage": rows,
            "configured_daily_ceiling": sum(row["rpd"] for row in rows),
            "quota_verified": False, "cli_available": bool(cli_path()),
            "bridge_configured": bool(config.bridge_url and config.bridge_token),
            "authentication_verified": False,
            "paid_usage": ledger.usage(f"paid:{config.paid_project_id}"),
            "antigravity_usage": ledger.usage("antigravity")}


class GeminiAccessClient:
    def __init__(self, config, api_key=None, ledger=None, on_wait=None):
        self.config = config
        self.api_key = api_key
        self.ledger = ledger or quota_ledger()
        self.on_wait = on_wait
        self._clients = {}
        self._lock = asyncio.Lock()

    def readiness(self):
        mode = self.config.mode
        if mode == "paid" and not (self.config.paid_api_key or self.api_key or os.environ.get("GOOGLE_API_KEY")):
            return "Configure the paid project API key"
        if mode == "free" and not any(p.api_key for p in self.config.free_projects):
            return "Configure at least one Free Tier project API key"
        if mode == "free" and any(p.api_key and not p.free_tier_confirmed for p in self.config.free_projects):
            return "Confirm Free Tier for each project in AI Studio before using the free route"
        if mode == "antigravity":
            if self.config.bridge_url and not self.config.bridge_token:
                return "Configure the local Antigravity bridge token"
            if not self.config.bridge_url and not cli_path():
                return "Install/sign in to agy on the backend host or configure the local bridge"
        return None

    async def _wait(self, until, reason):
        if self.on_wait:
            await self.on_wait(until, reason)
        await asyncio.sleep(max(0.05, min(60, until - time.time())))

    async def _clear_wait(self):
        if self.on_wait:
            await self.on_wait(None, "")

    async def _request(self, key, model, messages, max_tokens, temperature, response_format, thinking_level):
        from openai import AsyncOpenAI
        # SDK retries would escape the quota ledger, so the scheduler owns every attempt.
        if key not in self._clients:
            self._clients[key] = AsyncOpenAI(api_key=key, max_retries=0,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
        params = {"model": model, "messages": messages, "max_tokens": max_tokens}
        if temperature is not None and not model.startswith(("gemini-3.8-", "gemini-3.7-")):
            params["temperature"] = temperature
        if response_format:
            params["response_format"] = response_format
        if thinking_level and thinking_level != "off":
            params["extra_body"] = {"google": {"thinking_config": {"thinking_level": thinking_level}}}
        response = await self._clients[key].chat.completions.create(**params)
        usage = response.usage
        details = getattr(usage, "completion_tokens_details", None)
        reasoning = getattr(details, "reasoning_tokens", 0) or 0
        output = getattr(usage, "completion_tokens", 0) or 0
        return {"content": response.choices[0].message.content or "", "model": model,
                "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "output_tokens": max(0, output - reasoning), "thinking_tokens": reasoning,
                "total_tokens": getattr(usage, "total_tokens", 0) or 0,
                "finish_reason": response.choices[0].finish_reason}

    async def chat(self, messages, model, max_tokens=65536, temperature=None,
                   response_format=None, thinking_level="high"):
        error = self.readiness()
        if error:
            raise ValueError(error)
        # API chunks retain publisher concurrency; SQLite reserves their shared budget.
        # Serialize local AG sessions within this job to avoid competing agent runs.
        async with self._lock if self.config.mode == "antigravity" else nullcontext():
            if self.config.mode == "antigravity":
                while True:
                    until = self.ledger.usage("antigravity")["retry_at"]
                    if until:
                        await self._wait(until, "Antigravity quota; next check (weekly limits may also apply)")
                        continue
                    await self._clear_wait()
                    try:
                        data = await call_antigravity(self.config, messages,
                            effort=thinking_level if thinking_level in {"low", "medium", "high"} else "low",
                            response_format=response_format, max_tokens=max_tokens)
                        usage = data.get("usage") or {}
                        thinking = usage.get("thinking_tokens", 0) or 0
                        return {"content": data["content"], "model": data["model"],
                                "input_tokens": usage.get("input_tokens", 0) or 0,
                                "output_tokens": max(0, (usage.get("output_tokens", 0) or 0) - thinking),
                                "thinking_tokens": thinking, "total_tokens": usage.get("total_tokens", 0) or 0,
                                "finish_reason": "stop", "billing_mode": "antigravity"}
                    except AntigravityError as exc:
                        if exc.kind == "busy":
                            await self._wait(time.time() + 2, "Antigravity bridge is busy")
                            continue
                        if exc.kind != "quota":
                            raise
                        # This is a conservative next-check time, not a claimed provider reset.
                        self.ledger.block("antigravity", time.time() + 5 * 3600)

            if any(not isinstance(m.get("content"), str) for m in messages):
                raise ValueError("Managed Gemini access currently supports text only; choose existing routing for vision")
            # UTF-8 bytes give a conservative local input-token estimate, including context.
            tokens = len(json.dumps(messages, ensure_ascii=False).encode()) + 128
            if self.config.mode == "free":
                if model not in self.config.fallback_models:
                    raise ValueError("The selected model is not in the approved Free Tier model list")
                models = self.config.fallback_models[self.config.fallback_models.index(model):]
                candidates = [(m, p.api_key, scope_for(p, m), p.rpm, p.tpm, p.rpd,
                               f"free:{p.project_id}:*", p.project_id)
                              for m in models for p in self.config.free_projects if p.api_key]
            else:
                c = self.config
                candidates = [(model, c.paid_api_key or self.api_key or os.environ.get("GOOGLE_API_KEY"),
                               f"paid:{c.paid_project_id}", c.paid_rpm, c.paid_tpm, c.paid_rpd,
                               f"paid:{c.paid_project_id}", c.paid_project_id)]
            transient_failures = 0
            while True:
                retry_times = []
                for active_model, key, scope, rpm, tpm, rpd, parent, project in candidates:
                    until = self.ledger.reserve(scope, tokens, rpm, tpm, rpd, parent_scope=parent)
                    if until:
                        retry_times.append(until)
                        continue
                    await self._clear_wait()
                    try:
                        result = await self._request(key, active_model, messages, max_tokens,
                                                     temperature, response_format, thinking_level)
                        result.update(billing_mode=self.config.mode, project_id=project)
                        return result
                    except Exception as exc:
                        status = getattr(exc, "status_code", None)
                        if status in (401, 403):
                            raise RuntimeError("Gemini project authorization failed; check its key and permissions") from None
                        if status == 429:
                            response = getattr(exc, "response", None)
                            headers = getattr(response, "headers", {})
                            try:
                                delay = max(1, float(headers.get("retry-after", 60)))
                            except (ValueError, TypeError):
                                delay = 60
                            body = json.dumps(getattr(exc, "body", None) or {}).lower()
                            daily = any(term in body for term in ("perday", "per_day", "daily", "quota_exceeded"))
                            until = day_bounds(time.time())[1] if daily else time.time() + delay
                            # Ambiguous provider quota responses block the whole project.
                            target = scope if active_model in body and ("quota" in body or "perminute" in body) else parent
                            self.ledger.block(target, until)
                            retry_times.append(until)
                        elif status in (400, 404):
                            # Never hide malformed prompts/sampling errors by swapping models.
                            raise RuntimeError("Gemini rejected this request/model; check model availability and request settings") from None
                        else:
                            transient_failures += 1
                            if transient_failures > 3:
                                raise RuntimeError("Gemini is unavailable after three retries; saved chunks can be reused") from None
                            until = time.time() + 2 ** transient_failures
                            self.ledger.block(scope, until)
                            retry_times.append(until)
                await self._wait(min(retry_times), "Gemini project/model quota; waiting for the next available budget")
