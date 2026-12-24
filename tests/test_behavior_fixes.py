"""Focused regression tests for orientation enum, UTF-16 input parity, multi-field typing, and MCP call reasons."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from iphone_hub.brain import BrainReply
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.live_brain import actions
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.manual_control import ControlDenied
from iphone_hub.mcp_tools import _call_status
from iphone_hub.screen import Frame, MockScreen, encode_jpeg
from iphone_hub.telemetry import RunLogger


def _solid_jpeg(width: int, height: int, value: int = 128) -> bytes:
    img = np.full((height, width, 3), value, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_landscape_orient_enum_matches_firmware(tmp_path):
    """Firmware: 0=portrait, 1=landscape-right, 2=landscape-left, 3=upside-down."""
    landscape_path = tmp_path / "landscape.jpg"
    landscape_path.write_bytes(_solid_jpeg(800, 480, 120))
    screen = MockScreen(landscape_path)

    # orient=2 (landscape-left) must be accepted for landscape frames.
    hid_left = MockHID(ble_connected=True, orient=2)
    ctrl_left = HubController(Config(runs_dir=tmp_path, landscape_orient=2), screen=screen, hid=hid_left, mock=True)
    try:
        _, headers = ctrl_left.manual.frame()
        res = ctrl_left.manual.execute({
            "action": "tap", "x": 200, "y": 300,
            "frame_id": headers["X-Frame-Id"], "control_epoch": headers["X-Control-Epoch"],
        })
        assert res["ok"] is True
        _, headers = ctrl_left.manual.frame()
        auto = ctrl_left.auto_orient_now(control_epoch=headers["X-Control-Epoch"], frame_id=headers["X-Frame-Id"])
        assert auto["ok"] is True and auto["orient"] == 2
    finally:
        ctrl_left.close()

    # orient=3 (upside-down portrait) must be rejected for landscape frames.
    hid_upside = MockHID(ble_connected=True, orient=3)
    ctrl_upside = HubController(Config(runs_dir=tmp_path, landscape_orient=3), screen=screen, hid=hid_upside, mock=True)
    try:
        _, headers = ctrl_upside.manual.frame()
        with pytest.raises(ControlDenied, match="orientation mismatch"):
            ctrl_upside.manual.execute({
                "action": "tap", "x": 200, "y": 300,
                "frame_id": headers["X-Frame-Id"], "control_epoch": headers["X-Control-Epoch"],
            })
        # Invalid landscape_orient=3 falls back safely to 1 (landscape-right).
        _, headers = ctrl_upside.manual.frame()
        auto = ctrl_upside.auto_orient_now(control_epoch=headers["X-Control-Epoch"], frame_id=headers["X-Frame-Id"])
        assert auto["ok"] is True and auto["orient"] == 1
    finally:
        ctrl_upside.close()


def test_live_actions_enforce_utf16_unit_limit():
    assert actions({"action": "type", "text": "汉" * 128})[0].args["text"] == "汉" * 128
    assert actions({"action": "type", "text": "😀" * 64})[0].args["text"] == "😀" * 64
    with pytest.raises(ValueError, match="UTF-16"):
        actions({"action": "type", "text": "汉" * 129})
    with pytest.raises(ValueError, match="UTF-16"):
        actions({"action": "type", "text": "😀" * 65})
    with pytest.raises(ValueError, match="Invalid text"):
        actions({"action": "type", "text": "line1\nline2"})


def test_live_allows_same_text_in_distinct_fields(tmp_path):
    class _ChangingScreen(MockScreen):
        def __init__(self):
            super().__init__()
            self._v = 40
            self._bgr = np.full((400, 240, 3), self._v, dtype=np.uint8)

        def bump(self):
            self._v = (self._v + 45) % 220 + 20
            self._bgr = np.full((400, 240, 3), self._v, dtype=np.uint8)

        def grab(self, target_width: int = 540) -> Frame:
            img = self._bgr
            return Frame(img.copy(), encode_jpeg(img), 1.0, 1.0)

        def wait_fast(self, *args, **kwargs):
            self.bump()
            return self.grab(), True, "settled"

        def wait_settled(self, *args, **kwargs):
            self.bump()
            return self.grab()

    class _ScriptedLiveBrain:
        live_only = True

        def __init__(self, proposals):
            self.cfg = Config()
            self._proposals = list(proposals)

        def decide(self, **kwargs):
            prop = self._proposals.pop(0)
            return BrainReply("live-test", "", "", None, actions(prop), 10.0, 1, 1)

    screen = _ChangingScreen()
    hid = MockHID(ble_connected=True, orient=0)
    brain = _ScriptedLiveBrain([
        {"action": "tap", "x": 300, "y": 150, "label": "Title field"},
        {"action": "type", "text": "旅行", "label": "Title"},
        {"action": "tap", "x": 300, "y": 500, "label": "Body field"},
        {"action": "type", "text": "旅行", "label": "Body"},
        {"action": "done", "text": "Filled both fields"},
    ])
    logger = RunLogger(tmp_path, goal="Write title and body")
    summary = AgentLoop(
        screen=screen, hid=hid, brain=brain, tree_builder=None, logger=logger,
        cfg=LoopConfig(use_ocr=False, auto_orient=False, safety_confirm=False, max_steps=10),
    ).run("Write title and body")

    assert summary["status"] == "done"
    typed = [cmd for cmd in hid.history if cmd.startswith("w:")]
    assert typed == ["w:旅行", "w:旅行"]


def test_mcp_call_status_exposes_allowlisted_end_reason():
    cfg = Config()
    done = _call_status(
        {"call": {"state": "ended", "active": False, "call_id": "call-20261218-120000-abcd1234",
                  "end_reason": "hfp_disconnected"}},
        include=False, cfg=cfg,
    )
    assert done["end_reason"] == "hfp_disconnected"
    assert done["call_id"] == "call-20261218-120000-abcd1234"

    unknown = _call_status(
        {"call": {"state": "error", "active": False, "end_reason": "secret stack trace"}},
        include=False, cfg=cfg,
    )
    assert unknown["end_reason"] == "other"
