from __future__ import annotations

import hmac
import json
import secrets
import select
import socket
import threading
import time
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .call_detection import build_dial_goal, detect_call_timer_on_screen, find_red_hangup_button
from .controller import (
    HubController,
    RunLogger,
    VoiceCallSession,
    collect_audio_status,
    enable_bt_pairing,
    ensure_hfp_routing,
    inspect_pipewire_hfp,
)
from .manual_control import ControlDenied
from .web_ui import WEB_UI_HTML


def create_server(controller: HubController, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    token = controller.cfg.web_api_token.strip()
    loopback = host.lower() in {"127.0.0.1", "::1", "localhost"}
    if not loopback and not token and not controller.cfg.web_allow_insecure_no_auth:
        raise ValueError("WEB_API_TOKEN is required for non-loopback binds")
    session_key = secrets.token_urlsafe(32)
    stopping = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            if not token:
                return True
            auth = self.headers.get("Authorization", "")
            scheme, _, value = auth.partition(" ")
            if scheme.lower() == "bearer" and hmac.compare_digest(value.encode(), token.encode()):
                return True
            query = parse_qs(urlparse(self.path).query)
            if hmac.compare_digest(query.get("token", [""])[0].encode(), token.encode()):
                return True
            cookies = SimpleCookie()
            try:
                cookies.load(self.headers.get("Cookie", ""))
            except CookieError:
                return False
            cookie = cookies.get("hub_session")
            return cookie is not None and hmac.compare_digest(cookie.value.encode(), session_key.encode())

        def _check_request(self) -> bool:
            if not self._authorized():
                status, error = HTTPStatus.UNAUTHORIZED, "Authentication required"
            elif self.command == "POST":
                origin = self.headers.get("Origin")
                host_header = self.headers.get("Host", "")
                if origin is not None and (not host_header or origin not in (f"http://{host_header}", f"https://{host_header}")):
                    status, error = HTTPStatus.FORBIDDEN, "Invalid Origin"
                elif self.headers.get_content_type() != "application/json":
                    status, error = HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json"
                else:
                    return True
            else:
                return True
            self.close_connection = True
            self._send_json({"ok": False, "error": error}, status=status)
            return False

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 1_048_576))
            return json.loads(raw.decode("utf-8"))

        def _kvm_json(self) -> dict[str, Any]:
            def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                if len(pairs) != len(dict(pairs)):
                    raise ValueError
                return dict(pairs)

            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= 4096):
                raise ValueError
            raw = self.rfile.read(int(lengths[0]))
            if len(raw) != int(lengths[0]):
                raise ValueError
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
            if not isinstance(data, dict):
                raise ValueError
            return data

        def _kvm(self, path: str) -> None:
            # Keep the existing Web session/Bearer flow, but never accept a query credential
            # or rely on the legacy insecure non-loopback opt-out. No model key is required.
            self.close_connection = True
            host_header = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            bound_port = self.server.server_port
            local_hosts = {f"{h}:{bound_port}" for h in ("localhost", "127.0.0.1", "[::1]")}
            if bound_port == 80:
                local_hosts.update({"localhost", "127.0.0.1", "[::1]"})
            if (self.path != path or not host_header or len(self.headers.get_all("Host", [])) != 1
                    or len(self.headers.get_all("Origin", [])) > 1
                    or origin not in (None, f"http://{host_header}", f"https://{host_header}")
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")
                    or (not token and (not loopback or host_header.lower() not in local_hosts))):
                self._send_json({"ok": False, "error": "Invalid KVM origin or credentials"}, HTTPStatus.FORBIDDEN)
                return
            try:
                if self.command == "GET" and path == "/api/kvm/frame":
                    jpg, headers = controller.manual.frame()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                    self.send_header("Content-Length", str(len(jpg)))
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(jpg)
                    return
                if self.command == "GET" and path == "/api/kvm/status":
                    result = controller.manual.status()
                elif self.command == "POST" and path in {"/api/kvm/input", "/api/kvm/stop"}:
                    payload = self._kvm_json()
                    if path == "/api/kvm/input":
                        result = controller.manual.execute(payload)
                    elif payload:
                        raise ValueError
                    else:
                        result = controller.manual.stop()
                else:
                    self._send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)
                    return
            except ControlDenied as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.CONFLICT)
                return
            except (ValueError, RecursionError):
                self._send_json({"ok": False, "error": "Invalid KVM request"}, HTTPStatus.BAD_REQUEST)
                return
            except Exception:
                self._send_json({"ok": False, "error": "KVM unavailable; do not replay"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            status = HTTPStatus.OK
            if not result["ok"]:
                status = HTTPStatus.SERVICE_UNAVAILABLE if result.get("outcome_unknown") else HTTPStatus.CONFLICT
            self._send_json(result, status)

        def do_GET(self) -> None:
            if not self._check_request():
                return
            path = urlparse(self.path).path
            if path.startswith("/api/kvm/"):
                self._kvm(path)
                return
            if path in ("/", "/index.html"):
                body = WEB_UI_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                if token:
                    self.send_header("Set-Cookie", f"hub_session={session_key}; Path=/; HttpOnly; SameSite=Strict")
                    self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/status":
                self._send_json(controller.get_status())
                return

            if path == "/api/audio/status":
                self._send_json(controller.get_audio_status())
                return

            if path == "/api/runs":
                self._send_json(controller.list_runs())
                return

            if path == "/api/frame.jpg":
                jpg = controller.latest_jpeg()
                if jpg is None:
                    self._send_json({"ok": False, "error": "No live AirPlay frame"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
                return

            if path == "/api/stream.mjpg":
                boundary = b"frame"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.connection.settimeout(5.0)
                    last_frame = time.monotonic()
                    while not stopping.is_set():
                        jpg = controller.latest_jpeg()
                        if jpg:
                            last_frame = time.monotonic()
                            header = (
                                b"--" + boundary + b"\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                b"Content-Length: " + str(len(jpg)).encode("ascii") + b"\r\n\r\n"
                            )
                            self.wfile.write(header)
                            self.wfile.write(jpg)
                            self.wfile.write(b"\r\n")
                            self.wfile.flush()
                            stopping.wait(0.10)
                        else:
                            if time.monotonic() - last_frame >= 30.0:
                                return
                            # No more input is expected on this close-delimited stream.
                            if select.select([self.connection], [], [], 0.40)[0]:
                                return
                    return
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not self._check_request():
                return
            path = urlparse(self.path).path
            if path.startswith("/api/kvm/"):
                self._kvm(path)
                return
            try:
                payload = self._read_json()
            except Exception as exc:
                self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/hid":
                try:
                    res = controller.execute_hid(payload)
                    self._send_json(res, status=HTTPStatus.OK if res.get("ok", True) else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/run":
                res = controller.start_run(
                    goal=str(payload.get("goal", "")),
                    max_steps=int(payload.get("max_steps", 20)),
                    use_jev=bool(payload.get("use_jev", True)),
                    safety_confirm=payload.get("safety_confirm"),
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if path == "/api/stop":
                self._send_json(controller.stop_run())
                return

            if path == "/api/audio/bt-pair":
                res = controller.audio.enable_pairing(int(payload.get("timeout_s", 180)))
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/audio/bt-route":
                self._send_json(controller.audio.ensure_route())
                return

            if path == "/api/audio/search-test":
                try:
                    res = controller.test_web_search(str(payload.get("query", "")))
                    self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/call/start":
                res = controller.start_call(
                    brief=str(payload.get("brief", "")),
                    target=str(payload.get("target", "")),
                    channel=str(payload.get("channel", "phone")),
                    audio_mode=payload.get("audio_mode"),
                    voice=payload.get("voice"),
                    web_search=payload.get("web_search"),
                    wait_for_answer=bool(payload.get("wait_for_answer", True)),
                    ai_speak_first=bool(payload.get("ai_speak_first", True)),
                    auto_dial=bool(payload.get("auto_dial", True)),
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if path == "/api/call/stop":
                self._send_json(
                    controller.stop_call(
                        str(payload.get("reason", "stopped_by_user")),
                        hangup_device=bool(payload.get("hangup_device", False)),
                    )
                )
                return

            if path == "/api/call/hangup":
                self._send_json(controller.stop_call("user_hangup", hangup_device=True))
                return

            if path == "/api/call/open-gate":
                self._send_json(controller.open_call_gate())
                return

            if path == "/api/call/nudge":
                self._send_json(controller.nudge_call(str(payload.get("text", ""))))
                return

            if path == "/api/call/dtmf":
                self._send_json(controller.dtmf_call(str(payload.get("digits", ""))))
                return

            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

        def shutdown(self) -> None:
            stopping.set()
            super().shutdown()

        def server_close(self) -> None:
            stopping.set()
            super().server_close()

    return ReusableThreadingHTTPServer((host, port), Handler)
