"""Run with the *installed bare wheel's* venv Python -I, outside the checkout.

Synthetic screen/serial only. The child executes the installed console script and
checks its loaded modules before exiting, after an actual mock HTTP round trip.
"""

import json
import os
import runpy
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection
from importlib.metadata import metadata
from importlib.resources import files
from importlib.util import find_spec
from pathlib import Path

ABSENT = ("openai", "websockets", "onnxruntime", "rapidocr_onnxruntime", "mcp")
LAZY_HUB_MODULES = ("iphone_hub.bt_audio", "iphone_hub.audio_pipewire", "iphone_hub.voice", "iphone_hub.live_brain")
CONSOLE = Path(sys.executable).with_name("hub")


def main() -> None:
    assert "PYTHONPATH" not in os.environ
    assert metadata("iphone-hub")["License-Expression"] == "GPL-3.0-or-later"
    assert Path(files("iphone_hub")).resolve().is_relative_to(Path(sys.prefix).resolve())
    assert all(find_spec(mod) is None for mod in ABSENT), "Not a bare Core wheel environment"
    assert all((files("iphone_hub") / "static" / name).read_bytes()
               for name in ("index.html", "app.js", "style.css"))
    subprocess.run([CONSOLE, "--help"], check=True, stdout=subprocess.DEVNULL)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    # Running the published console wrapper lets us audit the daemon's module
    # set at clean shutdown as well as testing the wheel's actual entry point.
    headers = {"Authorization": "Bearer " + secrets.token_urlsafe(32)}

    def request(path, body=None):
        conn = HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            conn.request("POST" if body is not None else "GET", path,
                         json.dumps(body) if body is not None else None,
                         headers={**headers, "Content-Type": "application/json"})
            resp = conn.getresponse()
            data = resp.read()
            assert resp.status == 200, (path, resp.status)
            return resp.headers, data
        finally:
            conn.close()

    with tempfile.TemporaryDirectory() as temp:
        env = {"HOME": temp, "PATH": os.environ.get("PATH", ""),
               "WEB_API_TOKEN": headers["Authorization"][7:], "PYTHONNOUSERSITE": "1"}
        proc = subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), "--run-console",
                                 "serve", "--mock", "--host", "127.0.0.1", "--port", str(port)],
                                cwd=temp, env=env)
        try:
            deadline = time.monotonic() + 12
            while True:
                if proc.poll() is not None:
                    raise RuntimeError(f"hub serve exited with {proc.returncode}")
                try:
                    _, data = request("/api/kvm/status")
                    break
                except ConnectionRefusedError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            assert json.loads(data)["ready"] is True
            assert json.loads(data)["control_capabilities"]["operator_device_confirmation"] is False
            # The real Web Console polls general status as well as KVM frames.
            _, data = request("/api/status")
            assert json.loads(data)["control_capabilities"]["operator_device_confirmation"] is False
            extensions = json.loads(data)["extensions"]
            assert not extensions["voice"]["enabled"] and not extensions["vision"]["enabled"]
            hdr, frame = request("/api/kvm/frame")
            assert hdr.get_content_type() == "image/jpeg" and frame.startswith(b"\xff\xd8")
            _, result = request("/api/kvm/input", {"action": "tap", "x": 200, "y": 400,
                                "control_epoch": hdr["X-Control-Epoch"], "frame_id": hdr["X-Frame-Id"]})
            assert json.loads(result)["outcome"] == "sent"
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
            try:
                status = proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        assert status == 0, f"hub serve exited with {status}"


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run-console"]:
        sys.argv = [str(CONSOLE), *sys.argv[2:]]
        try:
            runpy.run_path(str(CONSOLE), run_name="__main__")
        finally:
            assert set(sys.modules).isdisjoint((*ABSENT, *LAZY_HUB_MODULES)), "Core imported an optional extension"
    else:
        main()
