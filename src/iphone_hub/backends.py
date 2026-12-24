"""Select an explicit vision backend only when a vision task is started."""

from .config import Config, VISION_BACKENDS


def make_backends(cfg: Config, *, via_mcp: bool = False, brain=None):
    if cfg.vision_backend not in VISION_BACKENDS:
        raise ValueError("Invalid VISION_BACKEND; choose flash_grid, openai_grid or live")
    if brain is not None:
        return brain
    try:
        from .live_brain import make_vision_brain
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.split(".")[0] in {"openai", "websockets"}:
            raise RuntimeError("Vision dependencies are missing; install iphone-hub[vision]") from exc
        raise
    return make_vision_brain(cfg, via_mcp=via_mcp)


def model_status(cfg: Config) -> dict:
    """Describe the selected model without importing or constructing clients."""
    model = {
        "openai_grid": cfg.openai_grid_model or "gpt-6-luna",
        "flash_grid": cfg.flash_grid_model,
        "live": cfg.live_model,
    }.get(cfg.vision_backend, "")
    return {
        "vision_backend": cfg.vision_backend if cfg.vision_backend in VISION_BACKENDS else "invalid",
        "vision_model": cfg.public_value(model),
        "api_configured": (cfg.openai_grid_key_configured if cfg.vision_backend == "openai_grid"
                           else cfg.vision_backend in {"flash_grid", "live"} and bool(cfg.gemini_api_key)),
    }
