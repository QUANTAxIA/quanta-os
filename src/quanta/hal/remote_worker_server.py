"""Authenticated reference daemon for Quanta remote classical worker nodes.

Expose this server only behind a trusted HTTPS reverse proxy or private tunnel.
It provides the protocol consumed by RemoteComputeNodeDriver; compute execution
is supplied by an explicit application callback rather than simulated here.
"""

from __future__ import annotations

import copy
import hmac
import json
import math
import re
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 5_000_000


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server with a hard cap on concurrent handler threads."""

    def __init__(
        self, server_address: tuple[str, int], request_handler: type[BaseHTTPRequestHandler],
        max_workers: int,
    ) -> None:
        self._request_slots = threading.BoundedSemaphore(max_workers)
        super().__init__(server_address, request_handler)
        self.daemon_threads = True
        self.block_on_close = False

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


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
        max_connections: int = 32,
    ) -> None:
        if not isinstance(auth_token, str) or not 24 <= len(auth_token) <= 4096 or any(
            character.isspace() or ord(character) < 33 for character in auth_token
        ):
            raise ValueError("Remote worker auth token must be 24-4096 non-whitespace characters.")
        self._validate_inventory(inventory)
        if not callable(executor) or (health_provider is not None and not callable(health_provider)):
            raise TypeError("executor and health_provider must be callable.")
        if isinstance(max_connections, bool) or not isinstance(max_connections, int) or not 1 <= max_connections <= 128:
            raise ValueError("max_connections must be an integer from 1 to 128.")
        self._token = auth_token
        self._inventory = copy.deepcopy(inventory)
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

            @staticmethod
            def _reject_nonfinite_json(value: str) -> None:
                raise ValueError(f"Non-finite JSON numeric constant: {value}")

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
                    request = json.loads(
                        self.rfile.read(length), parse_constant=self._reject_nonfinite_json
                    )
                except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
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

        self._httpd = _BoundedThreadingHTTPServer((host, port), Handler, max_connections)
        self._thread: threading.Thread | None = None
        self._closed = False
        self._lifecycle_lock = threading.Lock()

    @staticmethod
    def _validate_inventory(inventory: Any) -> None:
        """Validate the public worker inventory contract before exposing it over HTTP."""
        if not isinstance(inventory, list) or not inventory or len(inventory) > 1000:
            raise ValueError("Remote worker inventory must contain 1-1000 device entries.")
        allowed = {
            "device_class", "architecture", "architecture_code", "compute_units",
            "memory_gb", "local_slot_id", "generation", "peak_tflops_fp16",
            "interconnect_gbps",
        }
        slots: set[str] = set()
        for device in inventory:
            if not isinstance(device, dict) or set(device) - allowed:
                raise ValueError("Inventory entries must be objects with only supported fields.")
            required = {
                "device_class", "architecture", "architecture_code", "compute_units",
                "memory_gb", "local_slot_id",
            }
            if required - set(device):
                raise ValueError("Inventory entry is missing required fields.")
            if device["device_class"] not in {"QVG", "QVT", "QVC"}:
                raise ValueError("Inventory device_class must be QVG, QVT, or QVC.")
            if not isinstance(device["architecture"], str) or not device["architecture"].strip() or len(device["architecture"]) > 128:
                raise ValueError("Inventory architecture must be a non-empty string up to 128 chars.")
            if not isinstance(device["architecture_code"], str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{2,6}", device["architecture_code"]
            ):
                raise ValueError("Inventory architecture_code must be 2-6 safe characters.")
            slot = device["local_slot_id"]
            if not isinstance(slot, (str, int)) or isinstance(slot, bool):
                raise TypeError("Inventory local_slot_id must be a string or integer.")
            slot_text = str(slot)
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", slot_text) or slot_text in slots:
                raise ValueError("Inventory local_slot_id must be unique and path-safe.")
            slots.add(slot_text)
            units = device["compute_units"]
            if isinstance(units, bool) or not isinstance(units, int) or units < 1:
                raise ValueError("Inventory compute_units must be a positive integer.")
            memory = device["memory_gb"]
            if isinstance(memory, bool) or not isinstance(memory, (int, float)) or not math.isfinite(memory) or memory <= 0:
                raise ValueError("Inventory memory_gb must be finite and positive.")
            generation = device.get("generation", 1)
            if isinstance(generation, bool) or not isinstance(generation, int) or not 1 <= generation <= 99:
                raise ValueError("Inventory generation must be an integer from 1 to 99.")
            for field in ("peak_tflops_fp16", "interconnect_gbps"):
                value = device.get(field)
                if value is not None and (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or value <= 0
                ):
                    raise ValueError(f"Inventory {field} must be finite and positive.")
        try:
            encoded = json.dumps(inventory, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Inventory must contain finite JSON values.") from exc
        if len(encoded.encode("utf-8")) > 2_000_000:
            raise ValueError("Remote worker inventory exceeds the 2 MB limit.")

    @property
    def address(self) -> tuple[str, int]:
        """Return the bound address, useful when started with port zero in tests."""
        host, port = self._httpd.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        """Start serving in a daemon thread; repeated starts are rejected."""
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("Remote worker server is closed.")
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("Remote worker server is already running.")
            self._httpd.daemon_threads = True
            self._httpd.block_on_close = False
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
            self._thread.start()

    def close(self) -> None:
        """Stop serving and release the listening socket."""
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            thread = self._thread
        if thread is not None and thread.is_alive():
            self._httpd.shutdown()
            thread.join(timeout=2)
        self._httpd.server_close()
        with self._lifecycle_lock:
            self._thread = None
