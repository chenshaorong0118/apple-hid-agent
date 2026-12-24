from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field, replace
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]


VISION_BACKENDS = {"live", "flash_grid", "openai_grid"}
THINKING_LEVELS = {"", "MINIMAL", "LOW", "MEDIUM", "HIGH"}
OPENAI_URL = "https://api.openai.com/v1"
GEMINI_URL = "https://generativelanguage.googleapis.com"


# Settings writes also update process-wide environment variables.
CONFIG_LOCK = threading.RLock()


def origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname or "", port


def resolve_openai_grid(cfg: Config) -> tuple[str, str]:
    base = cfg.openai_base_url or OPENAI_URL
    url = cfg.openai_grid_base_url or base
    if cfg.openai_grid_api_key:
        return url, cfg.openai_grid_api_key
    target = origin(url)
    if target[1] in {"127.0.0.1", "localhost", "::1"}:
        return url, "local-no-key"
    if cfg.openai_grid_base_url and target != origin(base):
        raise RuntimeError("OPENAI_GRID_API_KEY is required for a custom OPENAI_GRID_BASE_URL")
    return url, cfg.openai_api_key


@dataclass
class Config:
    openai_api_key: str = field(default="", repr=False)
    openai_base_url: str = ""
    voice_model: str = "gpt-realtime-2.1"
    voice_name: str = "marin"
    voice_language: str = "zh"
    voice_web_search: bool = True
    voice_search_model: str = "gpt-6-luna"
    audio_mode: str = "off"
    serial_port: str = ""
    serial_baud: int = 115200
    airplay_name: str = "iPhoneHub"
    screen_width: int = 540
    runs_dir: Path = Path("runs")
    auto_orient: bool = True
    landscape_orient: int = 1
    web_host: str = "127.0.0.1"
    web_port: int = 8765
    web_api_token: str = field(default="", repr=False)
    web_allow_insecure_no_auth: bool = False
    mcp_bearer_token: str = field(default="", repr=False)
    mcp_port: int = 8766
    memory_enabled: bool = False
    memory_device: str = "default"

    gemini_api_key: str = field(default="", repr=False)
    vision_backend: str = "flash_grid"
    live_grid_recovery: bool = False
    live_model: str = "gemini-4-live"
    live_media_resolution: str = "MEDIA_RESOLUTION_MEDIUM"
    flash_grid_model: str = "gemini-3.1-flash-lite"
    fast_settle_enabled: bool = True
    save_debug_frames: bool = False

    gemini_base_url: str = ""
    gemini_thinking_level: str = ""
    openai_grid_model: str = ""
    openai_grid_base_url: str = ""
    openai_grid_api_key: str = field(default="", repr=False)

    def snapshot(self) -> Config:
        with CONFIG_LOCK:
            return replace(self)

    @property
    def openai_grid_key_configured(self) -> bool:
        try:
            return bool(resolve_openai_grid(self)[1])
        except (RuntimeError, ValueError):
            return False

    def public_value(self, value: str) -> str:
        """Suppress a credential accidentally copied into a public setting."""
        # Retired credentials may still exist in an old dotenv file. Never echo them.
        secrets = (
            self.gemini_api_key, self.openai_api_key, self.openai_grid_api_key,
            self.web_api_token, self.mcp_bearer_token,
            os.getenv("JEV_API_KEY", ""), os.getenv("OPENROUTER_API_KEY", ""),
        )
        return "" if any(key and key in value for key in secrets) else value

    @classmethod
    def load(cls, env_path: Path | None = None) -> "Config":
        loaded_from: Path | None = None
        if env_path is not None:
            if env_path.exists():
                load_dotenv(env_path, override=False)
                loaded_from = env_path
        else:
            cwd_env = Path.cwd() / ".env"
            repo_env = REPO_ROOT / ".env"
            if cwd_env.exists():
                load_dotenv(cwd_env, override=False)
                loaded_from = cwd_env
            elif repo_env.exists():
                load_dotenv(repo_env, override=False)
                loaded_from = repo_env

        runs_raw = os.getenv("RUNS_DIR", "runs").strip() or "runs"
        runs_path = Path(runs_raw)
        if not runs_path.is_absolute() and loaded_from is not None:
            runs_path = loaded_from.parent / runs_path

        # Only the HTTP MCP transport should fail on an invalid MCP port.
        mcp_port = os.getenv("MCP_PORT", "8766").strip()
        return cls(
            **_vision_env(), **_voice_env(),
            serial_port=os.getenv("SERIAL_PORT", "").strip(),
            serial_baud=int(os.getenv("SERIAL_BAUD", "115200")),
            airplay_name=os.getenv("AIRPLAY_NAME", "iPhoneHub").strip() or "iPhoneHub",
            screen_width=int(os.getenv("SCREEN_WIDTH", "540")),
            runs_dir=runs_path,
            auto_orient=os.getenv("AUTO_ORIENT", "1").strip() not in {"0", "false", "False"},
            landscape_orient=int(os.getenv("LANDSCAPE_ORIENT", "1")) % 4,
            web_host=os.getenv("WEB_HOST", "127.0.0.1").strip() or "127.0.0.1",
            web_api_token=os.getenv("WEB_API_TOKEN", "").strip(),
            web_allow_insecure_no_auth=os.getenv("WEB_ALLOW_INSECURE_NO_AUTH", "").strip() == "1",
            web_port=int(os.getenv("WEB_PORT", "8765")),
            mcp_bearer_token=os.getenv("MCP_BEARER_TOKEN", "").strip(),
            mcp_port=int(mcp_port) if len(mcp_port) <= 5 and mcp_port.isdecimal() else 0,
            memory_enabled=os.getenv("IPHONE_HUB_MEMORY_ENABLED", "").strip().lower() in {"1", "true"},
            memory_device=os.getenv("IPHONE_HUB_MEMORY_DEVICE", "default").strip(),
        )

def _vision_env() -> dict:
    # Keep invalid optional settings as data. Only entering this extension may
    # reject them; merely constructing the device or serving KVM must succeed.
    return dict(
        vision_backend=os.getenv("VISION_BACKEND", "flash_grid").strip().lower(),
        gemini_thinking_level=os.getenv("GEMINI_THINKING_LEVEL", "").strip().upper(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", os.getenv("GOOGLE_API_KEY", "")).strip(),
        gemini_base_url=os.getenv("GEMINI_BASE_URL", "").strip(),
        openai_grid_model=os.getenv("OPENAI_GRID_MODEL", "").strip(),
        openai_grid_base_url=os.getenv("OPENAI_GRID_BASE_URL", "").strip(),
        openai_grid_api_key=os.getenv("OPENAI_GRID_API_KEY", "").strip(),
        live_grid_recovery=os.getenv("LIVE_GRID_RECOVERY") == "1",
        live_model=os.getenv("LIVE_MODEL", Config.live_model).strip() or Config.live_model,
        live_media_resolution=os.getenv("LIVE_MEDIA_RESOLUTION", Config.live_media_resolution).strip(),
        flash_grid_model=os.getenv("FLASH_GRID_MODEL", Config.flash_grid_model).strip() or Config.flash_grid_model,
        fast_settle_enabled=os.getenv("FAST_SETTLE_ENABLED", "1").strip().lower() in {"1", "true", "yes"},
        save_debug_frames=os.getenv("SAVE_DEBUG_FRAMES", "").lower() in {"1", "true", "yes"},
    )


def _voice_env() -> dict:
    return dict(
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "").strip(),
        voice_model=os.getenv("VOICE_MODEL", Config.voice_model).strip() or Config.voice_model,
        voice_name=os.getenv("VOICE_NAME", Config.voice_name).strip() or Config.voice_name,
        voice_language=os.getenv("VOICE_LANGUAGE", Config.voice_language).strip() or Config.voice_language,
        voice_web_search=os.getenv("VOICE_WEB_SEARCH", "1").strip().lower() not in {"0", "false"},
        voice_search_model=os.getenv("VOICE_SEARCH_MODEL", Config.voice_search_model).strip() or Config.voice_search_model,
        audio_mode=os.getenv("AUDIO_MODE", "off").strip().lower() or "off",
    )


def extension_error(cfg: Config, feature: str, *, require_provider: bool = False) -> str:
    """Probe installed transports without importing a provider or starting I/O."""
    if feature == "vision":
        if cfg.vision_backend not in VISION_BACKENDS:
            return "Unsupported VISION_BACKEND. Select flash_grid, openai_grid or live."
    elif feature == "voice":
        if cfg.audio_mode == "off":
            return "Voice disabled. Install iphone-hub[voice] and set AUDIO_MODE=bluetooth."
        if cfg.audio_mode not in {"bluetooth", "local", "usb"}:
            return "Invalid AUDIO_MODE. Select off, bluetooth, usb or local."
    else:
        raise ValueError("Unknown extension")
    from .provider_http import endpoint, validate_model
    try:
        if feature == "voice":
            validate_model(cfg.voice_model)
            if cfg.voice_web_search:
                validate_model(cfg.voice_search_model)
            endpoint(cfg.openai_base_url or OPENAI_URL)
        elif cfg.vision_backend == "openai_grid":
            validate_model(cfg.openai_grid_model or "gpt-6-luna")
            endpoint(cfg.openai_grid_base_url or cfg.openai_base_url or OPENAI_URL)
        else:
            validate_model(cfg.live_model if cfg.vision_backend == "live" else cfg.flash_grid_model)
            endpoint(cfg.gemini_base_url or GEMINI_URL)
            if cfg.vision_backend == "live" and (cfg.gemini_base_url or GEMINI_URL).rstrip("/") != GEMINI_URL:
                return "Gemini Live uses the official endpoint. Use flash_grid for a custom GEMINI_BASE_URL."
            if cfg.gemini_thinking_level not in THINKING_LEVELS:
                return "Invalid GEMINI_THINKING_LEVEL."
    except ValueError:
        return f"Invalid {feature} model name or endpoint. Check its configuration."
    if any(find_spec(name) is None for name in ("openai", "websockets")):
        return f"Optional {feature} dependencies missing. Install with: pip install 'iphone-hub[{feature}]'"
    return provider_key_error(cfg, feature) if require_provider else ""


def provider_key_error(cfg: Config, feature: str) -> str:
    """Credential readiness for the selected transport, without importing its client."""
    if feature == "voice":
        return "" if cfg.openai_api_key else "Configure OPENAI_API_KEY to start a voice call."
    if cfg.vision_backend == "openai_grid":
        if not cfg.openai_grid_key_configured:
            return "Configure OPENAI_GRID_API_KEY for the selected endpoint (or OPENAI_API_KEY for the main endpoint)."
    elif not cfg.gemini_api_key:
        return "Configure GEMINI_API_KEY for the selected Gemini vision backend."
    return ""
