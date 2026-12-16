from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]


def hfp_enabled():
    setting = os.getenv("HFP_ENABLED", "auto").strip().lower()
    if not sys.platform.startswith("linux"):
        return False
    if setting == "auto":
        root = Path.home() / ".config"
        return (root / "pipewire/pipewire.conf.d/50-iphone-hub-audio.conf").is_file() and (
            root / "wireplumber/wireplumber.conf.d/50-iphone-hub-bt.conf").is_file()
    return setting in {"true", "1", "on", "yes"}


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
    voice_supported: bool = True
    hfp_enabled: bool = True
    hid_backend: str = "serial"
    hid_peer: str = ""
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
    live_model: str = "gemini-4-live"
    live_media_resolution: str = "MEDIA_RESOLUTION_MEDIUM"
    flash_grid_model: str = "gemini-3.1-flash-lite"
    fast_settle_enabled: bool = False

    @property
    def model_key(self):
        return "OPENAI_API_KEY" if self.vision_backend == "openai_ocr" else "GEMINI_API_KEY"

    @property
    def model_configured(self):
        return bool(self.openai_api_key if self.vision_backend == "openai_ocr" else self.gemini_api_key)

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
            gemini_api_key=(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip(),
            vision_backend=os.getenv("VISION_BACKEND", "openai_ocr").strip().lower(),
            live_model=os.getenv("LIVE_MODEL", "gemini-4-live"),
            live_media_resolution=os.getenv("LIVE_MEDIA_RESOLUTION", "MEDIA_RESOLUTION_MEDIUM"),
            flash_grid_model=os.getenv("FLASH_GRID_MODEL", "gemini-3.1-flash-lite"),
            fast_settle_enabled=os.getenv("FAST_SETTLE_ENABLED", "0").lower() in {"1", "true", "yes"},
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
            voice_supported=sys.platform.startswith("linux"),
            hfp_enabled=hfp_enabled(),
            hid_backend=os.getenv("HID_BACKEND", "serial").strip().lower(),
            hid_peer=os.getenv("HID_PEER", "").strip(),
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
