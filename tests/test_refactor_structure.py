"""Compatibility checks for the console loader and AgentLoop entry points."""

import runpy
from pathlib import Path

from iphone_hub import loop, web_ui


def test_console_inlines_static_assets_from_either_entry_point(monkeypatch, tmp_path):
    module = Path(web_ui.__file__).resolve()
    static = module.parent / "static"
    template = (static / "index.html").read_text(encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    html = runpy.run_path(str(module))["WEB_UI_HTML"]
    assert html == web_ui.WEB_UI_HTML
    for tag, filename in (("style", "style.css"), ("script", "app.js")):
        marker = f"/*__{tag.upper()}__*/"
        assert template.count(marker) == 1
        assert marker not in html
        asset = (static / filename).read_text(encoding="utf-8")
        assert asset.strip()
        assert f"<{tag}>\n{asset}</{tag}>" in html
    assert "Quick Setup" in html
    for element in ("setup-status", "kvm-panel", "kvm-toggle", "kvm-send"):
        assert f'id="{element}"' in html


def test_loop_compatibility_exports():
    for name in (
        "AgentLoop", "LoopConfig", "PageChanged", "_ObservedTap", "_ineligible_target",
        "_same_sig", "require_live_screen", "frames_changed", "wait_settled_jpeg",
    ):
        assert callable(getattr(loop, name)), name
    for name in (
        "run", "_emit", "_is_stopped", "_resume_static", "_check_input", "_sync_orientation",
        "_start_prep", "_record_tree", "_get_frame_and_tree", "_resolve_target", "_action_sig",
        "_confirm_high_risk", "_settle", "_open_app", "_find_text", "_execute_one", "_live",
        "_pixels", "_action_frame", "_observe_tap", "_dispatch_observed", "_settled_action",
    ):
        assert callable(getattr(loop.AgentLoop, name)), name
