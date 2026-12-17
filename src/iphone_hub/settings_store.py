"""Validate and persist local console settings while keeping credentials write-only."""

from __future__ import annotations

import importlib.util
import io
import os
import re
import tempfile
import threading
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from dotenv.parser import parse_stream

from .config import REPO_ROOT, Config

_PUBLIC = {"vision_backend", "openai_base_url", "live_model", "flash_grid_model",
           "serial_port", "airplay_name"}
_FIELDS = _PUBLIC | {"gemini_api_key", "openai_api_key"}


def _validate(values: dict[str, object]) -> dict[str, str]:
    if not values or values.keys() - _FIELDS:
        raise ValueError
    clean = {}
    for name, value in values.items():
        # dotenv expands variable references even in single quotes.
        if (not isinstance(value, str) or "${" in value
                or any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in value)):
            raise ValueError
        value = value.strip()
        if name == "vision_backend" and value not in {"openai_ocr", "live", "flash_grid"}:
            raise ValueError
        if name in {"live_model", "flash_grid_model"} and not re.fullmatch(r"[a-zA-Z0-9._-]+", value):
            raise ValueError
        if name == "openai_base_url" and value:
            url = urlsplit(value)
            if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                    or url.port == 0 or "\\" in value or any(c.isspace() for c in value)):
                raise ValueError
        clean[name] = value or ("iPhoneHub" if name == "airplay_name" else "")
    return clean


def _persist(path: Path, values: dict[str, str]) -> None:
    if path.is_symlink():
        raise OSError("Symlinked settings file")
    original = path.read_bytes().decode("utf-8") if path.exists() else ""
    updates = {name.upper(): value for name, value in values.items()}
    parts = []
    written = set()

    def assignment(key: str) -> str:
        escaped = updates[key].replace("\\", "\\\\").replace("'", "\\'")
        return f"{key}='{escaped}'"

    for binding in parse_stream(io.StringIO(original)):
        if binding.error:
            raise ValueError
        raw = binding.original.string
        if binding.key in updates:
            # Replace in place so later dotenv references still see this key.
            # Keep inline comments outside quoted (possibly multiline) values.
            key = binding.key
            prefix = raw[:len(raw) - len(raw.lstrip())]
            tail = raw.partition("=")[2]
            quoted = re.match(r"""\s*(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")""", tail)
            if quoted:
                tail = " " + tail[quoted.end():]
            comment = re.search(r"\s(#[^\r\n]*)", tail)
            parts.append(prefix)
            if key not in written:
                parts.append(assignment(key))
            if comment:
                parts.append(" " + comment[1])
            parts.append("\r\n" if raw.endswith("\r\n") else "\n")
            written.add(key)
        else:
            parts.append(raw)
    if parts and not parts[-1].endswith(("\r", "\n")):
        parts.append("\n")
    for key in updates:
        if key not in written:
            parts.append(assignment(key) + "\n")

    # Private 0600 on POSIX. Close before replacing for Windows compatibility.
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write("".join(parts).encode("utf-8"))
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


class SettingsStore:
    def __init__(self, cfg: Config, path: Path | None = None) -> None:
        cwd = Path.cwd() / ".env"
        repo = REPO_ROOT / ".env"
        self.path = path if path is not None else (cwd if cwd.exists() or not repo.exists() else repo)
        self.cfg = cfg
        self._initial = (cfg.serial_port, cfg.airplay_name)
        self._lock = threading.RLock()

    def read(self) -> dict[str, str | bool]:
        with self._lock:
            cfg = self.cfg
            secrets = (cfg.gemini_api_key, cfg.openai_api_key, cfg.web_api_token, cfg.mcp_bearer_token)
            public = {}
            for field in _PUBLIC:
                value = getattr(cfg, field)
                public[field] = "" if any(key and key in value for key in secrets) else value
            return {
                "ok": True,
                **public,
                "gemini_key_configured": bool(cfg.gemini_api_key),
                "openai_key_configured": bool(cfg.openai_api_key),
                "ocr_installed": importlib.util.find_spec("rapidocr_onnxruntime") is not None,
                "restart_required": self._initial != (cfg.serial_port, cfg.airplay_name),
            }

    def save(self, values: dict[str, object]) -> dict[str, str | bool]:
        clean = _validate(values)
        with self._lock:
            _persist(self.path, clean)
            for name, value in clean.items():
                os.environ[name.upper()] = value
                setattr(self.cfg, name, value)
            return self.read()
