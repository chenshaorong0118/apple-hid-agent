"""Provider selection shared by direct runs and daemon jobs."""

from dataclasses import replace

from .brain import GeminiOCRBrain, OpenAIBrain
from .config import Config, OCR_BACKENDS, VISION_BACKENDS
from .decisions import decisions_provider, make_decisions_client
from .live_brain import GeminiLiveBrain, make_vision_brain


def make_backends(cfg: Config, *, use_jev=True, via_mcp=False, auto_dial=False,
                  brain=None, jev=None, openai_brain=OpenAIBrain, luna=None):
    # Auto-dial relies on OCR even when ordinary tasks are vision-only.
    if auto_dial and cfg.vision_backend in VISION_BACKENDS:
        cfg = replace(cfg, vision_backend="openai_ocr")
    if cfg.vision_backend in VISION_BACKENDS:
        if brain is None:
            brain = GeminiLiveBrain(cfg, via_mcp=True) if via_mcp else make_vision_brain(cfg)
        return brain, None, False
    if cfg.vision_backend not in OCR_BACKENDS:
        raise ValueError("Invalid VISION_BACKEND")
    if brain is None:
        if cfg.vision_backend == "gemini_ocr":
            brain = GeminiOCRBrain(cfg)
        else:
            brain = openai_brain(api_key=cfg.openai_api_key, base_url=cfg.openai_base_url,
                                 fast_model=cfg.fast_model, plan_model=cfg.plan_model)
    if jev is None and use_jev:
        jev = make_decisions_client(cfg, luna=luna)
    return brain, jev, True


def model_status(cfg: Config) -> dict:
    """Describe active screen models without constructing clients or exposing credentials."""
    backend = cfg.vision_backend
    fast, plan = {
        "gemini_ocr": (cfg.gemini_fast_model, cfg.gemini_plan_model),
        "openai_grid": (cfg.openai_grid_model or cfg.fast_model,) * 2,
        "flash_grid": (cfg.flash_grid_model,) * 2,
        "live": (cfg.live_model,) * 2,
    }.get(backend, (cfg.fast_model, cfg.plan_model))
    provider = decisions_provider(cfg) if backend in OCR_BACKENDS else "none"
    model = {
        "gemini": cfg.gemini_decisions_model if cfg.gemini_api_key else "",
        "openai": cfg.decisions_model if cfg.openai_api_key else "",
        "jev": cfg.jev_model if cfg.jev_api_key else "",
    }.get(provider, "")
    return {
        "decisions_enabled": bool(model),
        "decisions_model": cfg.public_value(model),
        "fast_model": cfg.public_value(fast),
        "plan_model": cfg.public_value(plan),
        "api_configured": (cfg.openai_grid_key_configured if backend == "openai_grid"
                           else bool(cfg.openai_api_key if backend == "openai_ocr" else cfg.gemini_api_key)),
    }
