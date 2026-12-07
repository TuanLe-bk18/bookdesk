"""Local authenticated bridge for BookDesk in Docker. Run on the host with agy installed."""
import asyncio
import hmac
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai_providers.antigravity_access import AntigravityError, MAX_PAYLOAD, cli_path, run_cli  # noqa: E402

GATE = threading.BoundedSemaphore(1)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *_args):
        pass  # Never log prompts, responses, or authorization headers.

    def send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + self.server.token)

    def do_GET(self):
        if not self.authorized():
            return self.send_json(401, {"error": "Unauthorized"})
        if self.path != "/health":
            return self.send_json(404, {"error": "Not found"})
        return self.send_json(200, {"cli_available": bool(cli_path()), "authentication_verified": False})

    def do_POST(self):
        if not self.authorized():
            return self.send_json(401, {"error": "Unauthorized"})
        if self.path != "/chat":
            return self.send_json(404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_PAYLOAD:
                raise ValueError()
            payload = json.loads(self.rfile.read(length))
            allowed = {"messages", "model", "effort", "timeout", "response_format", "max_tokens"}
            if not isinstance(payload, dict) or set(payload) - allowed:
                raise ValueError()
        except (ValueError, TypeError):
            return self.send_json(400, {"error": "Invalid request"})
        if not GATE.acquire(blocking=False):
            return self.send_json(503, {"error": "Bridge busy"})
        try:
            result = asyncio.run(run_cli(**payload))
            self.send_json(200, result)
        except AntigravityError as exc:
            status_map = {"quota": 429, "auth": 401, "tools": 403, "missing": 503, "timeout": 504}
            self.send_json(status_map.get(exc.kind, 502), {"error": exc.kind})
        except Exception:
            self.send_json(400, {"error": "Request failed"})
        finally:
            GATE.release()


def main():
    token = os.environ.get("BOOKDESK_AGY_BRIDGE_TOKEN", "")
    if len(token) < 32:
        raise SystemExit("Set BOOKDESK_AGY_BRIDGE_TOKEN to a secret of at least 32 characters")
    host = os.environ.get("BOOKDESK_AGY_BRIDGE_HOST", "127.0.0.1")
    server = ThreadingHTTPServer((host, int(os.environ.get("BOOKDESK_AGY_BRIDGE_PORT", "8318"))), Handler)
    server.token = token
    print(f"BookDesk Antigravity bridge listening on {host}:{server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
