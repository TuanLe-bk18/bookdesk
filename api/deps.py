"""
Shared state and dependency getters for API route modules.

Module-level singletons imported by route files.
`processor` uses getter/setter since it's mutable.
"""

import asyncio
import json
import time
from pathlib import Path
from typing import List, Optional

from fastapi import Header, HTTPException, WebSocket

from core.job_queue import JobQueue
from core.cache.chunk_cache import ChunkCache
from config.logging_config import get_logger

logger = get_logger(__name__)

# --- Singletons ---

queue = JobQueue()
start_time = time.time()

# Chunk cache
cache_db_path = Path(__file__).parent.parent / "data" / "cache" / "chunks.db"
chunk_cache = ChunkCache(cache_db_path)


# --- WebSocket Manager ---

class ConnectionManager:
    """Manage WebSocket connections + cross-worker fan-out.

    broadcast() is the single entry point used everywhere. When Redis is
    configured (start_redis succeeded), broadcast PUBLISHES the message and a
    per-worker subscriber loop delivers it to that worker's local clients — so
    a job running on worker A reaches clients connected to worker B, and this
    worker's own clients receive it via the subscription (NOT double-sent).
    When Redis is absent/unreachable, broadcast delivers locally (current
    single-worker behaviour).
    """

    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self._redis = None            # redis.asyncio client or None (local-only)
        self._pubsub_task = None
        self._channel = "aps:events"

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def _local_broadcast(self, message: dict):
        """Send to THIS worker's connected clients."""
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception as e:
                logger.debug("WebSocket send failed (client may have disconnected): %s", e)

    async def broadcast(self, message: dict):
        if self._redis is not None:
            try:
                await self._redis.publish(self._channel, json.dumps(message))
                return
            except Exception as e:
                logger.warning("Redis publish failed, falling back to local broadcast: %s", e)
        await self._local_broadcast(message)

    async def start_redis(self, url: str, channel: str = "aps:events"):
        """Enable cross-worker fan-out. No-op (stays local-only) if url is empty
        or the connection fails — never raises."""
        if not url:
            logger.info("WS fan-out: local-only (ws_redis_url empty)")
            return
        try:
            import redis.asyncio as aioredis
            self._channel = channel
            self._redis = aioredis.from_url(url, socket_connect_timeout=2)
            await self._redis.ping()
            self._pubsub_task = asyncio.create_task(self._subscribe_loop())
            logger.info("WS fan-out: Redis pub/sub enabled (%s, channel=%s)", url, channel)
        except Exception as e:
            logger.warning("WS fan-out: Redis unavailable (%s) - local-only", e)
            self._redis = None

    async def _subscribe_loop(self):
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(self._channel)
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    data = json.loads(message["data"])
                except Exception:
                    continue
                await self._local_broadcast(data)
        except asyncio.CancelledError:
            pass
        finally:
            try:
                await pubsub.unsubscribe(self._channel)
                await pubsub.aclose()
            except Exception:
                pass

    async def stop_redis(self):
        if self._pubsub_task is not None:
            self._pubsub_task.cancel()
            try:
                await self._pubsub_task
            except Exception:
                pass
            self._pubsub_task = None
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass
            self._redis = None


manager = ConnectionManager()


# --- Processor (mutable) ---

_processor = None


def get_processor():
    return _processor


def set_processor(p):
    global _processor
    _processor = p


# --- APS Service ---

from api.aps_service import get_aps_service

_aps_service = get_aps_service(
    job_queue=queue,
    batch_processor=None,  # Will be set when processor starts
    websocket_manager=manager,
)
logger.info("APS Service pre-initialized (awaiting BatchProcessor)")


# --- User ID helper (multi-tenancy) ---

def is_auth_required() -> bool:
    """Return True whenever production/session/API-key auth must be enforced."""
    from config.settings import get_settings

    settings = get_settings()
    sec_mode = (getattr(settings, "security_mode", "development") or "development").strip().lower()
    return bool(
        getattr(settings, "session_auth_enabled", False)
        or getattr(settings, "api_key_auth_enabled", False)
        or sec_mode == "production"
    )


def _resolve_authenticated_identity(
    x_session_token: Optional[str] = None,
    authorization: Optional[str] = None,
    x_api_key: Optional[str] = None,
) -> tuple[str, Optional[str]]:
    """Verify credentials across Session, Bearer JWT, and X-API-Key.

    Returns (user_id, role_str_or_none). Raises HTTPException(401) if missing/invalid.
    """
    session_token = x_session_token if isinstance(x_session_token, str) and x_session_token else None
    auth_header = authorization if isinstance(authorization, str) and authorization else None
    api_key_val = x_api_key if isinstance(x_api_key, str) and x_api_key else None

    if session_token:
        from api.security import security_manager

        try:
            session = security_manager.validate_session(session_token)
            return str(session.user_id), None
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid or expired session")

    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if not token:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        try:
            from core.auth import get_auth_service

            payload = get_auth_service().verify_access_token(token)
            role_val = payload.role.value if hasattr(payload.role, "value") else str(payload.role)
            return str(payload.sub), role_val
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid or expired token")

    if api_key_val:
        try:
            from core.api_keys.service import get_api_key_service

            key_obj = get_api_key_service().validate_key(api_key_val)
            if not key_obj:
                raise HTTPException(status_code=401, detail="Invalid or expired API key")
            return str(key_obj.user_id), None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid or expired API key")

    raise HTTPException(status_code=401, detail="Authentication required")


async def get_current_user_id(
    x_session_token: Optional[str] = Header(None, alias="X-Session-Token"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
) -> str:
    """
    FastAPI dependency: resolve the caller's user_id from Session, JWT Bearer, or API key.

    Security contract:
    - When auth is DISABLED (development/internal default), returns ``"default_user"``.
    - When auth is ENABLED (production or session/api-key auth enabled), missing or invalid
      credentials are rejected with HTTP 401. Never fails open.
    """
    if not is_auth_required():
        return "default_user"

    user_id, _ = _resolve_authenticated_identity(x_session_token, authorization, x_api_key)
    return user_id


async def require_admin_user_id(
    x_session_token: Optional[str] = Header(None, alias="X-Session-Token"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
) -> str:
    """Require admin privileges when auth is enabled; no-op in dev mode."""
    if not is_auth_required():
        return "default_user"

    user_id, role_val = _resolve_authenticated_identity(x_session_token, authorization, x_api_key)
    if role_val is None:
        try:
            from core.auth import get_auth_service

            user = get_auth_service().get_user(int(user_id))
            role_val = user.role.value if user and hasattr(user.role, "value") else (str(user.role) if user else None)
        except Exception:
            role_val = None

    if role_val != "admin":
        raise HTTPException(status_code=403, detail="Admin privileges required")
    return user_id
