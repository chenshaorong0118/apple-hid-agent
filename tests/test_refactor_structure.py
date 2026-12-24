"""Compatibility checks for module boundaries and documented entry points."""

import ast
import asyncio
import inspect
import re
import runpy
from pathlib import Path
from unittest.mock import Mock

from iphone_hub import controller, loop, server, voice, voice_prompts, web_ui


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


def test_voice_and_controller_exports():
    assert controller.HubController is server.HubController
    assert voice.VoiceCallConfig is controller.VoiceCallConfig is voice_prompts.VoiceCallConfig
    assert voice.perform_web_search is controller.perform_web_search is voice_prompts.perform_web_search
    assert voice.AudioStreamFactory is controller.AudioStreamFactory
    assert voice.VoiceCallSession is controller.VoiceCallSession is server.VoiceCallSession
    for name in ("_RETRY_DELAY_S", "FRAME_BYTES", "PipeWireAudioStream", "PipeWireAudioBridge",
                 "generate_dtmf_pcm24", "pcm16_rms", "websockets", "asyncio"):
        assert hasattr(voice, name), name
    for name in ("_dependency", "_voice_write", "_CALL_TIMER_RE", "_HANGUP_LABELS",
                 "RunLogger", "build_dial_goal", "find_red_hangup_button", "detect_call_timer_on_screen"):
        assert hasattr(controller, name), name


def test_call_signatures():
    session = voice.VoiceCallSession
    hub = controller.HubController
    for method, expected in (
        (session._observe_route, "(self, res)"),
        (session._activate_live, "(self, reason, preroll=b'')"),
        (session._retry_unanswered, "(self, item_id, delay=None)"),
        (session._handle_tool_call, "(self, msg)"),
        (hub._await_dial_ready, "(self, call_id, stop, *, owner=None)"),
        (hub.start_call, "(self, *, brief, target='', channel='phone', audio_mode=None, voice=None, "
                         "web_search=None, wait_for_answer=True, ai_speak_first=True, auto_dial=True)"),
        (hub.stop_call, "(self, reason='stopped_by_user', *, hangup_device=False, call_id=None, wait=True)"),
        (hub.hangup_call_on_device, "(self, *, force=True, epoch=None, owner=None)"),
        (hub._hangup, "(self, force, epoch, owner)"),
    ):
        params = [p.replace(annotation=inspect.Parameter.empty) for p in inspect.signature(method).parameters.values()]
        assert str(inspect.Signature(params)) == expected, method
    for method in (session._rx_audio_loop, session._tx_audio_loop, session._ws_recv_loop, session._handle_tool_call):
        assert inspect.iscoroutinefunction(method)


def test_late_search_override_reaches_tool_dispatch(monkeypatch, tmp_path):
    cfg = voice.VoiceCallConfig(brief="offline", api_key="fake", runs_dir=tmp_path)
    session = voice.VoiceCallSession(cfg)
    search = Mock(return_value={"ok": True, "answer": "offline"})
    monkeypatch.setattr(voice, "perform_web_search", search)
    asyncio.run(session._handle_tool_call({"name": "web_search", "arguments": {"query": "example"}}))
    search.assert_called_once_with("example", api_key=cfg.api_key, base_url=cfg.base_url, model=cfg.search_model)


def test_architecture_paths():
    root = Path(__file__).resolve().parents[1]
    package = root / "src/iphone_hub"
    doc = root / "docs/architecture.md"
    assert doc.is_file()
    paths = set(re.findall(r"`([^`\n]+\.(?:py|ino|html|css|js))`", doc.read_text(encoding="utf-8")))
    assert {"voice.py", "voice_audio.py", "voice_turns.py", "controller.py", "controller_call.py"} <= paths
    for path in paths:
        base = root if path.startswith(("tests/", "firmware/", "src/")) else package
        assert (base / path).is_file(), path


def test_only_device_session_constructs_a_physical_serial_driver():
    package = Path(controller.__file__).resolve().parent
    constructors = []
    for path in package.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            if getattr(call.func, "id", None) == "SerialHID" or getattr(call.func, "attr", None) == "SerialHID":
                constructors.append(path.relative_to(package).as_posix())
    assert constructors == ["device_session.py"]
