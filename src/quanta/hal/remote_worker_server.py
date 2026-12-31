"""Authenticated reference daemon for Quanta remote classical worker nodes.

Expose this server only behind a trusted HTTPS reverse proxy or private tunnel.
It provides the protocol consumed by RemoteComputeNodeDriver; compute execution
is supplied by an explicit application callback rather than simulated here.
"""

from __future__ import annotations

import hmac
import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 5_000_000


class RemoteWorkerServer:
    """Small bearer-authenticated worker protocol server using the Python stdlib."""

    def __init__(
        self,
        host: str,
        port: int,
        auth_token: str,
        inventory: list[dict[str, Any]],
        executor: Callable[[str, dict[str, Any]], dict[str, Any]],
        health_provider: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        if not auth_token or len(auth_token) < 24:
            raise ValueError("Remote worker auth token must contain at least 24 characters.")
        if not isinstance(inventory, list) or not inventory:
            raise ValueError("Remote worker inventory must be a non-empty list.")
        self._token = auth_token
        self._inventory = inventory
        self._executor = executor
        self._health_provider = health_provider or (
            lambda slot: {"slot_id": slot, "operational": True, "status": "ready"}
        )
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "QuantaRemoteWorker/0.1"

            def log_message(self, format: str, *args: object) -> None:
                # Avoid leaking URLs, bearer tokens, payloads, or provider errors to default logs.
                return

            def _send_json(self, status: int, value: Any) -> None:
                try:
                    body = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
                except (TypeError, ValueError):
                    self.send_error(500, "Invalid JSON response")
                    return
                if len(body) > MAX_RESPONSE_BYTES:
                    self.send_error(500, "Response exceeds size limit")
                    return
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self) -> bool:
                supplied = self.headers.get("Authorization", "")
                expected = "Bearer " + owner._token
                if not hmac.compare_digest(supplied, expected):
                    self._send_json(401, {"error": "unauthorized"})
                    return False
                return True

            def do_GET(self) -> None:
                if not self._authorized():
                    return
                path = urlsplit(self.path).path
                if path == "/v1/hardware/inventory":
                    self._send_json(200, {"devices": owner._inventory})
                    return
                prefix = "/v1/hardware/health/"
                if path.startswith(prefix):
                    slot = path[len(prefix) :]
                    if not slot or "/" in slot:
                        self._send_json(400, {"error": "invalid_slot"})
                        return
                    try:
                        result = owner._health_provider(slot)
                    except Exception:  # noqa: BLE001 - shield provider exception details from HTTP clients
                        self._send_json(503, {"error": "health_unavailable"})
                        return
                    self._send_json(200, result)
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:
                if not self._authorized():
                    return
                if urlsplit(self.path).path != "/v1/compute/execute":
                    self._send_json(404, {"error": "not_found"})
                    return
                raw_length = self.headers.get("Content-Length", "")
                try:
                    length = int(raw_length)
                except ValueError:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                if length < 1 or length > MAX_REQUEST_BYTES:
                    self._send_json(413, {"error": "request_too_large"})
                    return
                try:
                    request = json.loads(self.rfile.read(length))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    self._send_json(400, {"error": "invalid_json"})
                    return
                if not isinstance(request, dict):
                    self._send_json(400, {"error": "invalid_request"})
                    return
                slot = request.get("slot_id")
                payload = request.get("payload")
                if not isinstance(slot, (str, int)) or isinstance(slot, bool) or not isinstance(payload, dict):
                    self._send_json(400, {"error": "invalid_request"})
                    return
                try:
                    result = owner._executor(str(slot), payload)
                except Exception:  # noqa: BLE001 - shield executor exception details from HTTP clients
                    self._send_json(500, {"error": "execution_failed"})
                    return
                if not isinstance(result, dict):
                    self._send_json(500, {"error": "invalid_execution_result"})
                    return
                self._send_json(200, result)

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        self._thread: threading.Thread | None = None

    @property
    def address(self) -> tuple[str, int]:
        """Return the bound address, useful when started with port zero in tests."""
        host, port = self._httpd.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        """Start serving in a daemon thread; repeated starts are rejected."""
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("Remote worker server is already running.")
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop serving and release the listening socket."""
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
