from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]


OCR_BACKENDS = {"openai_ocr", "gemini_ocr"}
VISION_BACKENDS = {"live", "flash_grid", "openai_grid"}
DECISIONS_PROVIDERS = {"auto", "openai", "gemini", "jev", "none"}
THINKING_LEVELS = {"", "MINIMAL", "LOW", "MEDIUM", "HIGH"}
OPENAI_URL = "https://api.openai.com/v1"
GEMINI_URL = "https://generativelanguage.googleapis.com"
JEV_URL = "https://api.typesafe.ai/v1/systemone"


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


def is_openrouter(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def jev_model_for(url: str, model: str) -> str:
    if is_openrouter(url):
        return model or "typesafe/jev-latest"
    if model in ("~typesafe/jev-latest", "typesafe/jev-latest"):
        return "jev-latest"
    return model or "jev-latest"


def resolve_jev_key(key: str, url: str, provider: str) -> str:
    if key:
        return key
    if is_openrouter(url):
        return os.getenv("OPENROUTER_API_KEY", "").strip()
    return ""


@dataclass
class Config:
    openai_api_key: str = ""
    openai_base_url: str = ""
    fast_model: str = "gpt-6-luna"
    plan_model: str = "gpt-6.2-sol"
    decisions_enabled: bool = True
    decisions_model: str = "gpt-6-luna"
    decisions_threshold: float = 0.72
    decisions_done_threshold: float = 0.90
    voice_model: str = "gpt-realtime-2.1"
    voice_name: str = "marin"
    voice_language: str = "zh"
    voice_web_search: bool = True
    voice_search_model: str = "gpt-6-luna"
    audio_mode: str = "bluetooth"
    serial_port: str = ""
    serial_baud: int = 115200
    airplay_name: str = "iPhoneHub"
    screen_width: int = 540
    runs_dir: Path = Path("runs")
    safety_confirm: bool = True
    auto_orient: bool = True
    landscape_orient: int = 1
    web_host: str = "127.0.0.1"
    web_port: int = 8765
    web_api_token: str = ""
    web_allow_insecure_no_auth: bool = False
    mcp_bearer_token: str = field(default="", repr=False)
    mcp_port: int = 8766
    memory_enabled: bool = False
    memory_device: str = "default"
    action_cache_enabled: bool = False

    gemini_api_key: str = field(default="", repr=False)
    vision_backend: str = "openai_ocr"
    live_grid_recovery: bool = False
    live_model: str = "gemini-4-live"
    live_media_resolution: str = "MEDIA_RESOLUTION_MEDIUM"
    flash_grid_model: str = "gemini-3.1-flash-lite"
    fast_settle_enabled: bool = False
    save_debug_frames: bool = False

    gemini_base_url: str = ""
    gemini_fast_model: str = "gemini-3.8-flash"
    gemini_plan_model: str = "gemini-3.8-flash"
    gemini_thinking_level: str = ""
    openai_grid_model: str = ""
    openai_grid_base_url: str = ""
    openai_grid_api_key: str = field(default="", repr=False)
    decisions_provider: str = "auto"
    gemini_decisions_model: str = "gemini-decision-2"
    jev_api_key: str = field(default="", repr=False)
    jev_base_url: str = JEV_URL
    jev_model: str = ""

    def snapshot(self) -> Config:
        with CONFIG_LOCK:
            return replace(self)

    @property
    def openai_grid_key_configured(self) -> bool:
        try:
            return bool(resolve_openai_grid(self)[1])
        except (RuntimeError, ValueError):
            return False

    def __post_init__(self):
        self.jev_model = jev_model_for(self.jev_base_url, self.jev_model)

    def public_value(self, value: str) -> str:
        """Suppress a credential accidentally copied into a public setting."""
        secrets = (self.jev_api_key, self.gemini_api_key, self.openai_api_key, self.openai_grid_api_key,
                   self.web_api_token, self.mcp_bearer_token)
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
        provider = os.getenv("DECISIONS_PROVIDER", "").strip().lower() or "auto"
        jev_url = os.getenv("JEV_BASE_URL", "").strip() or JEV_URL
        return cls(
            decisions_provider=provider,
            gemini_base_url=os.getenv("GEMINI_BASE_URL", "").strip(),
            gemini_fast_model=os.getenv("GEMINI_FAST_MODEL", "").strip() or cls.gemini_fast_model,
            gemini_plan_model=os.getenv("GEMINI_PLAN_MODEL", "").strip() or cls.gemini_plan_model,
            gemini_thinking_level=os.getenv("GEMINI_THINKING_LEVEL", "").strip().upper(),
            openai_grid_model=os.getenv("OPENAI_GRID_MODEL", "").strip(),
            openai_grid_base_url=os.getenv("OPENAI_GRID_BASE_URL", "").strip(),
            openai_grid_api_key=os.getenv("OPENAI_GRID_API_KEY", "").strip(),
            gemini_decisions_model=os.getenv("GEMINI_DECISIONS_MODEL", "").strip() or cls.gemini_decisions_model,
            jev_base_url=jev_url,
            jev_api_key=resolve_jev_key(os.getenv("JEV_API_KEY", "").strip(), jev_url, provider),
            jev_model=os.getenv("JEV_MODEL", "").strip() or cls.jev_model,
            gemini_api_key=(os.getenv("GEMINI_API_KEY", os.getenv("GOOGLE_API_KEY", ""))).strip(),
            vision_backend=os.getenv("VISION_BACKEND", "openai_ocr").strip().lower(),
            live_grid_recovery=os.getenv("LIVE_GRID_RECOVERY") == "1",
            live_model=os.getenv("LIVE_MODEL", "gemini-4-live"),
            live_media_resolution=os.getenv("LIVE_MEDIA_RESOLUTION", "MEDIA_RESOLUTION_MEDIUM"),
            flash_grid_model=os.getenv("FLASH_GRID_MODEL", "gemini-3.1-flash-lite"),
            fast_settle_enabled=os.getenv("FAST_SETTLE_ENABLED", "0").lower() in {"1", "true", "yes"},
            save_debug_frames=os.getenv("SAVE_DEBUG_FRAMES", "0").strip().lower() in {"1", "true", "yes"},
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "").strip(),
            fast_model=os.getenv("FAST_MODEL", "gpt-6-luna").strip() or "gpt-6-luna",
            plan_model=os.getenv("PLAN_MODEL", "gpt-6.2-sol").strip() or "gpt-6.2-sol",
            decisions_enabled=os.getenv("DECISIONS_ENABLED", "1").strip() not in {"0", "false", "False"},
            decisions_model=os.getenv("DECISIONS_MODEL", "gpt-6-luna").strip() or "gpt-6-luna",
            decisions_threshold=float(os.getenv("DECISIONS_THRESHOLD", "0.72")),
            decisions_done_threshold=float(os.getenv("DECISIONS_DONE_THRESHOLD", "0.90")),
            voice_model=os.getenv("VOICE_MODEL", "gpt-realtime-2.1").strip() or "gpt-realtime-2.1",
            voice_name=os.getenv("VOICE_NAME", "marin").strip() or "marin",
            voice_language=os.getenv("VOICE_LANGUAGE", "zh").strip() or "zh",
            voice_web_search=os.getenv("VOICE_WEB_SEARCH", "1").strip() not in {"0", "false", "False"},
            voice_search_model=os.getenv("VOICE_SEARCH_MODEL", "gpt-6-luna").strip() or "gpt-6-luna",
            audio_mode=os.getenv("AUDIO_MODE", "bluetooth").strip() or "bluetooth",
            serial_port=os.getenv("SERIAL_PORT", "").strip(),
            serial_baud=int(os.getenv("SERIAL_BAUD", "115200")),
            airplay_name=os.getenv("AIRPLAY_NAME", "iPhoneHub").strip() or "iPhoneHub",
            screen_width=int(os.getenv("SCREEN_WIDTH", "540")),
            runs_dir=runs_path,
            safety_confirm=os.getenv("SAFETY_CONFIRM", "1").strip() not in {"0", "false", "False"},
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
            action_cache_enabled=os.getenv("IPHONE_HUB_ACTION_CACHE_ENABLED") == "1",
        )
