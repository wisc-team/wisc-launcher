"""Authenticated localhost HTTP bridge between Wisc Launcher and Wisc Client.

Binds strictly to ``127.0.0.1`` on an ephemeral port and requires a per-session
random token (verified with constant-time comparison). Account tokens or
credentials are never exposed over this bridge.
"""

from __future__ import annotations

from collections.abc import Callable
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading

BRIDGE_SCHEMA_VERSION = 1
BRIDGE_TOKEN_FILENAME = ".wisc-bridge-token"
_MAX_BODY_BYTES = 16 * 1024


class ClientBridgeServer:
    """Per-launch localhost HTTP/JSON bridge for the Wisc Client companion mod."""

    def __init__(
        self,
        *,
        game_dir: Path,
        session_info: dict,
        on_event: Callable[[dict], None] | None = None,
    ) -> None:
        self.game_dir = Path(game_dir)
        self._session_info = dict(session_info)
        self._on_event = on_event
        self._token = secrets.token_urlsafe(32)
        self._token_file = self.game_dir / "config" / BRIDGE_TOKEN_FILENAME
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.port: int = 0

    @property
    def token_file(self) -> Path:
        return self._token_file

    def _is_authorized(self, headers) -> bool:
        auth = str(headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            candidate = auth[7:].strip()
        else:
            candidate = str(headers.get("X-Wisc-Token") or "").strip()
        if not candidate:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), self._token.encode("utf-8"))

    def _write_token_file(self) -> None:
        self._token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self._token_file.parent,
                prefix=".wisc-tok-",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(self._token.encode("utf-8"))
                tmp.flush()
                os.fsync(tmp.fileno())
            tmp_path.replace(self._token_file)
            if os.name != "nt":
                try:
                    os.chmod(self._token_file, 0o600)
                except OSError:
                    pass
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def start(self) -> int:
        with self._lock:
            if self._server is not None:
                return self.port
            self._write_token_file()
            bridge = self

            class _QuietThreadingHTTPServer(ThreadingHTTPServer):
                daemon_threads = True

                def handle_error(self, request, client_address):
                    return

            class _Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format, *args):  # noqa: A002
                    return

                def _send_json(self, status: int, payload: dict) -> None:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.close_connection = True
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)

                def do_GET(self):  # noqa: N802
                    if not bridge._is_authorized(self.headers):
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                        return
                    if self.path == "/health":
                        self._send_json(
                            HTTPStatus.OK,
                            {"ok": True, "client": "wisc", "schema": BRIDGE_SCHEMA_VERSION},
                        )
                        return
                    if self.path == "/session":
                        self._send_json(HTTPStatus.OK, dict(bridge._session_info))
                        return
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

                def do_POST(self):  # noqa: N802
                    if not bridge._is_authorized(self.headers):
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                        return
                    if self.path != "/events":
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    try:
                        length = int(self.headers.get("Content-Length") or "0")
                    except ValueError:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_length"})
                        return
                    if length <= 0 or length > _MAX_BODY_BYTES:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_body_size"})
                        return
                    raw = self.rfile.read(length)
                    try:
                        event = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                        return
                    if not isinstance(event, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "expected_object"})
                        return
                    if bridge._on_event is not None:
                        try:
                            bridge._on_event(event)
                        except Exception:
                            pass
                    self._send_json(HTTPStatus.OK, {"ok": True})

            self._server = _QuietThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            self.port = int(self._server.server_address[1])
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
            return self.port

    def stop(self) -> None:
        with self._lock:
            server = self._server
            self._server = None
            self.port = 0
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        try:
            self._token_file.unlink(missing_ok=True)
        except OSError:
            pass
