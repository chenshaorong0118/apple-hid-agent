from unittest.mock import Mock

import numpy as np
import pytest

from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID, SerialHID
from iphone_hub.manual_control import ControlDenied, _command
from iphone_hub.screen import MockScreen


def rotation(**overrides):
    return dict(
        {"action": "rotate", "frame_id": "f", "control_epoch": "e",
         "cx": 500, "cy": 450, "radius": 210, "degrees": 21},
        **overrides,
    )


@pytest.mark.parametrize(("degrees", "arc"), [(21, "-10.5 10.5"), (-21, "10.5 -10.5")])
def test_rotate_serial(degrees, arc):
    action, args = _command(rotation(degrees=degrees))
    assert action == "rotate"
    hid = Mock(spec=SerialHID)
    SerialHID.rotate(hid, *args)
    hid.send_cmd.assert_called_once_with(f"rotate 5000 4500 2100 {arc} 600")


@pytest.mark.parametrize("change", [
    {"degrees": 0}, {"degrees": 181}, {"degrees": -181}, {"degrees": True},
    {"radius": 0}, {"radius": 451}, {"cx": 209}, {"cy": 791}, {"frame_id": ""}, {"ms": -1},
])
def test_invalid_rotation(change):
    with pytest.raises(ValueError):
        _command(rotation(**change))


def _make_hub(hid, shape=(80, 48, 3)):
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full(shape, 144, dtype=np.uint8)
    return HubController(Config(), hid=hid, screen=screen, mock=True)


def test_rotate_manual_execute_and_orientation_guard():
    hid = MockHID(orient=0)
    hub = _make_hub(hid, shape=(80, 48, 3))
    try:
        _, headers = hub.manual.frame()
        res = hub.manual.execute(
            rotation(frame_id=headers["X-Frame-Id"], control_epoch=headers["X-Control-Epoch"])
        )
        assert res["ok"] and res["action"] == "rotate" and not res["outcome_unknown"]
        assert res["outcome"] == "sent" and res["goal_verification"] == "unverified"
        assert hid.history == ["rotate 500 450 210 21 600"]

        # Landscape orient with portrait screen must be rejected before dispatch.
        hid.orient = 1
        _, headers = hub.manual.frame()
        with pytest.raises(ControlDenied, match="orientation mismatch"):
            hub.manual.execute(
                rotation(frame_id=headers["X-Frame-Id"], control_epoch=headers["X-Control-Epoch"])
            )
        assert len(hid.history) == 1
    finally:
        hub.close()


def test_rotate_denied_cleanly_when_hid_lacks_rotate():
    class NoRotateHID:
        def status_info(self):
            return {"ok": True, "ble_connected": True, "orient": 0}

        def close(self):
            pass

    hub = _make_hub(NoRotateHID(), shape=(80, 48, 3))
    try:
        _, headers = hub.manual.frame()
        with pytest.raises(ControlDenied, match="rotation unavailable"):
            hub.manual.execute(
                rotation(frame_id=headers["X-Frame-Id"], control_epoch=headers["X-Control-Epoch"])
            )
        assert hub.manual._after_unknown_ns == 0
    finally:
        hub.close()
