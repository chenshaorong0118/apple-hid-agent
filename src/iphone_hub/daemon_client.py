from __future__ import annotations

import errno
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
