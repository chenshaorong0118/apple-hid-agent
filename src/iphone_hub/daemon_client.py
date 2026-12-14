from __future__ import annotations

import errno
import http.client
import json
import socket
import urllib.error
import urllib.request
from typing import Any

from .config import Config


def _daemon_base(cfg: Config) -> str:
    host = f"[{cfg.web_host}]" if ":" in cfg.web_host else cfg.web_host
    return f"http://{host}:{cfg.web_port}"


def _daemon_request(cfg: Config, path: str, payload: dict[str, Any] | None = None, timeout: float = 3.0) -> dict[str, Any] | None:
    url = _daemon_base(cfg) + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    if cfg.web_api_token:
        req.add_unredirected_header("Authorization", f"Bearer {cfg.web_api_token}")
    try:
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            with exc:
                detail = json.loads(exc.read().decode("utf-8"))
            return {**detail, "ok": False, "error": detail.get("error") or f"HTTP {exc.code}"}
        except OSError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (ConnectionRefusedError, socket.gaierror)) or getattr(reason, "errno", None) in (
                errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH,
            ):
                return None
            raise
        with resp:
            result = json.loads(resp.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("Expected JSON object")
            return result
    except Exception as exc:
        return {"ok": False, "error": f"Daemon response uncertain ({exc}). No direct retry."}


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
        headers = {"Connection": "close"}
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        try:
            conn.request("GET" if payload is None else "POST", path,
                         body=None if payload is None else json.dumps(payload, ensure_ascii=False).encode(), headers=headers)
            response = conn.getresponse()
            if response.status != 200 and not 400 <= response.status < 500:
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
                return {"jpeg": body, "headers": response.headers}
            if response.headers.get_content_type() != "application/json":
                raise ValueError("Expected JSON")
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError("Expected daemon object")
            if response.status != 200:
                if path.startswith("/api/kvm/memory/"):
                    return {"ok": False, "error": result.get("error")}  # Filtered by MCP output schema.
                return {"ok": False, "outcome_unknown": result.get("outcome_unknown") is True}
            return result
        finally:
            conn.close()
