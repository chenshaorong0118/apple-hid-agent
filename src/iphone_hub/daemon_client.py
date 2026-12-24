"""Bounded HTTP exchanges. One request per connection, no proxies, redirects or replay."""

from __future__ import annotations

import http.client
import json
import socket
from typing import Any

from .action_result import outcome
from .config import Config


def _daemon_base(cfg: Config) -> str:
    host = f"[{cfg.web_host}]" if ":" in cfg.web_host else cfg.web_host
    return f"http://{host}:{cfg.web_port}"


def _exchange(
    host: str, port: int, token: str, path: str, payload: dict[str, Any] | None,
    timeout: float, *, writer: str | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Connection": "close"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if writer:
        headers["X-Writer-Token"] = writer
    if payload is not None:
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET" if payload is None else "POST", path,
                     body=None if payload is None else json.dumps(payload, ensure_ascii=False).encode(), headers=headers)
        response = conn.getresponse()
        if response.status != 200 and not 400 <= response.status < 600:
            raise ValueError("Unexpected daemon status")
        is_frame = path == "/api/kvm/frame" and response.status == 200
        limit = (8 if is_frame else 2) * 1024 * 1024
        length = int(response.getheader("Content-Length", "-1"))
        if not 0 < length <= limit or response.getheader("Transfer-Encoding"):
            raise ValueError("Bad daemon response length")
        body = response.read(length)
        if len(body) != length:
            raise ValueError("Truncated daemon response")
        if is_frame:
            if response.headers.get_content_type() != "image/jpeg":
                raise ValueError("Expected JPEG")
            return response.status, {"jpeg": body, "headers": response.headers}
        if response.headers.get_content_type() != "application/json":
            raise ValueError("Expected JSON")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError("Expected daemon object")
        return response.status, result
    finally:
        conn.close()


def _daemon_request(
    cfg: Config, path: str, payload: dict[str, Any] | None = None, timeout: float = 3.0,
    *, writer: str | None = None,
) -> dict[str, Any] | None:
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(cfg.web_host, cfg.web_host)
    try:
        status, result = _exchange(host, cfg.web_port, cfg.web_api_token, path, payload, timeout, writer=writer)
        if status >= 500 and payload is not None:
            raise ValueError("Unconfirmed write")
        if status >= 400:
            return {**result, "ok": False, "error": result.get("error") or f"HTTP {status}"}
        return result
    except (ConnectionRefusedError, socket.gaierror):
        return None
    except Exception:
        if payload is not None:
            return outcome("request", "outcome_unknown", "Daemon response uncertain. Observe again. Do not replay.")
        return {"ok": False, "error": "Daemon response unavailable."}


class MCPDaemon:
    """One local attempt per request. Never follow redirects, use proxies or fall back to HID."""

    _GET = {"/api/kvm/status", "/api/kvm/frame", "/api/audio/status"}
    _POST = {
        "/api/kvm/input", "/api/kvm/stop", "/api/call/start", "/api/call/nudge", "/api/call/hangup",
        "/api/kvm/read-list", "/api/kvm/lease",
        "/api/kvm/memory/list", "/api/kvm/memory/read", "/api/kvm/memory/write",
    }

    def __init__(self, cfg: Config) -> None:
        if cfg.web_host not in {"127.0.0.1", "localhost"} or not 1 <= cfg.web_port <= 65535:
            raise ValueError("MCP requires hub serve on 127.0.0.1 and a valid WEB_PORT")
        self._port = cfg.web_port
        self._token = cfg.web_api_token

    def request(self, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if path not in (self._POST if payload is not None else self._GET):
            raise ValueError("Unsupported daemon endpoint")
        status, result = _exchange("127.0.0.1", self._port, self._token, path, payload, 10)
        if status >= 500:
            raise ValueError("Unexpected daemon status")
        if status != 200:
            if path.startswith("/api/kvm/memory/"):
                return {"ok": False, "error": result.get("error")}  # Filtered by MCP output schema.
            return {"ok": False, "outcome_unknown": result.get("outcome_unknown") is True}
        return result
