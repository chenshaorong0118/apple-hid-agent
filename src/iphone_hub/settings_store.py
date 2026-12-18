"""Validate and persist local console settings while keeping credentials write-only."""

from __future__ import annotations

import importlib.util
import io
import os
import re
import tempfile
import unicodedata
from pathlib import Path

from dotenv.parser import parse_stream

from .config import (
    DECISIONS_PROVIDERS, JEV_URL, OCR_BACKENDS, REPO_ROOT, THINKING_LEVELS, VISION_BACKENDS,
    CONFIG_LOCK, GEMINI_URL, OPENAI_URL, Config, origin, resolve_jev_key,
)
from .provider_http import endpoint, validate_model

_MODELS = {"gemini_fast_model", "gemini_plan_model", "openai_grid_model", "gemini_decisions_model", "jev_model"}
_ENDPOINTS = {
    "openai_base_url": ("openai_api_key", OPENAI_URL),
    "openai_grid_base_url": ("openai_grid_api_key", ""),
    "gemini_base_url": ("gemini_api_key", GEMINI_URL),
    "jev_base_url": ("jev_api_key", JEV_URL),
}
_URLS = set(_ENDPOINTS)
_PUBLIC = _MODELS | _URLS | {"vision_backend", "live_model", "flash_grid_model", "serial_port",
                             "airplay_name", "decisions_provider", "gemini_thinking_level"}
_FIELDS = _PUBLIC | {key for key, _ in _ENDPOINTS.values()}


def _validate(values: dict[str, object]) -> dict[str, str]:
    if not values or values.keys() - _FIELDS:
        raise ValueError
    clean = {}
    for name, value in values.items():
        # dotenv expands variable references even in single quotes.
        if (not isinstance(value, str) or "${" in value
                or any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in value)):
            raise ValueError
        if name in _MODELS and (value or name != "openai_grid_model"):
            validate_model(value)
        value = value.strip()
        if name == "decisions_provider" and value not in DECISIONS_PROVIDERS:
            raise ValueError
        if name == "gemini_thinking_level":
            value = value.upper()
            if value not in THINKING_LEVELS:
                raise ValueError
        if name == "vision_backend" and value not in OCR_BACKENDS | VISION_BACKENDS:
            raise ValueError
        if name in {"live_model", "flash_grid_model"} and not re.fullmatch(r"[a-zA-Z0-9._-]+", value):
            raise ValueError
        if name in _URLS and value:
            endpoint(value)
        if name == "jev_base_url" and not value:
            value = JEV_URL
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
        self._jev_key = cfg.jev_api_key
        if not os.getenv("JEV_API_KEY", "").strip() and cfg.jev_api_key == resolve_jev_key(
            "", cfg.jev_base_url, cfg.decisions_provider
        ):
            self._jev_key = ""

    def read(self) -> dict[str, str | bool | list[str]]:
        with CONFIG_LOCK:
            cfg = self.cfg
            public = {name: cfg.public_value(getattr(cfg, name)) for name in _PUBLIC}
            return {
                "ok": True,
                "cleared_keys": [],
                **public,
                "jev_key_configured": bool(cfg.jev_api_key),
                "gemini_key_configured": bool(cfg.gemini_api_key),
                "openai_key_configured": bool(cfg.openai_api_key),
                "openai_grid_key_configured": cfg.openai_grid_key_configured,
                "ocr_installed": importlib.util.find_spec("rapidocr_onnxruntime") is not None,
                "restart_required": self._initial != (cfg.serial_port, cfg.airplay_name),
            }

    def save(self, values: dict[str, object]) -> dict[str, str | bool | list[str]]:
        clean = _validate(values)
        with CONFIG_LOCK:
            cleared = []
            for name, (key, default) in _ENDPOINTS.items():
                if name not in clean or clean.get(key):
                    continue
                old = getattr(self.cfg, name) or default
                new = clean[name] or default
                if origin(old) != origin(new):
                    if getattr(self.cfg, key):
                        cleared.append(key)
                    clean[key] = ""
            _persist(self.path, clean)
            for name, value in clean.items():
                os.environ[name.upper()] = value
                setattr(self.cfg, name, value)
            if clean.keys() & {"jev_api_key", "jev_base_url", "decisions_provider"}:
                self._jev_key = clean.get("jev_api_key", self._jev_key)
                self.cfg.jev_api_key = resolve_jev_key(
                    self._jev_key, self.cfg.jev_base_url, self.cfg.decisions_provider
                )
            return {**self.read(), "cleared_keys": cleared}
