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
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import controller as _controller
from .controller import HubController
from .device_memory import DeviceMemory
from .action_result import ControlDenied, outcome
from .request_schema import decode_object, validate_operation
from .settings_store import SettingsStore
from .web_ui import WEB_UI_HTML
from .writer_lease import as_writer

__all__ = ["HubController", "create_server"]


def __getattr__(name: str):
    # Historical integration hooks are optional; importing the server is not.
    if name in {"RunLogger", "VoiceCallSession", "find_red_hangup_button", "collect_audio_status",
                "enable_bt_pairing", "ensure_hfp_routing", "inspect_pipewire_hfp"}:
        return getattr(_controller, name)
    raise AttributeError(name)


_OPERATOR_META = '<meta id="hub-operator-token" name="hub-operator-token" content="">'


def create_server(controller: HubController, host: str = "127.0.0.1", port: int = 8765,
                  *, settings_path: Path | None = None) -> ThreadingHTTPServer:
    token = controller.cfg.web_api_token.strip()
    loopback = host.lower() in {"127.0.0.1", "::1", "localhost"}
    if not loopback and not token and not controller.cfg.web_allow_insecure_no_auth:
        raise ValueError("WEB_API_TOKEN is required for non-loopback binds")
    controller.device.claim()
    session_key = secrets.token_urlsafe(32)
    operator_secret = secrets.token_urlsafe(24)
    stopping = threading.Event()
    memory = DeviceMemory(controller.cfg)
    settings = SettingsStore(controller.cfg, settings_path)

    def writer_request(method):
        def handle(handler):
            token = handler.headers.get("X-Writer-Token")
            with as_writer(token if isinstance(token, str) else None):
                return method(handler)
        return handle

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            try:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                if isinstance(data, dict) and data.get("writer_token"):
                    controller.writers.delivery_failed(data["writer_token"])
                elif self.command == "POST" and status == HTTPStatus.OK:
                    # The daemon cannot tell whether a disconnected writer saw this
                    # acknowledgment. Do not let its old queue issue further input.
                    controller.writers.delivery_failed(self.headers.get("X-Writer-Token"))
                raise
            if (self.command == "POST" and status >= 400 and self.close_connection
                    and not self._read_body and self.headers.get("Content-Length")):
                # Reject immediately, then give Windows a bounded chance to drain an
                # already-sent body. Closing with unread bytes can reset the 4xx.
                try:
                    self.connection.shutdown(socket.SHUT_WR)
                    self.connection.settimeout(0.15)
                    self.rfile.read1(64 * 1024)
                except OSError:
                    pass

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

        def _local_hosts(self) -> set[str]:
            bound_port = self.server.server_port
            local_hosts = {f"{h}:{bound_port}" for h in ("localhost", "127.0.0.1", "[::1]")}
            if bound_port == 80:
                local_hosts.update({"localhost", "127.0.0.1", "[::1]"})
            return local_hosts

        def _check_request(self) -> bool:
            self._read_body = False
            host_header = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            local_only = loopback and not token
            if local_only:
                host_header = host_header.lower()
                if origin is not None:
                    origin = origin.lower()
            bad_origin = origin is not None and (
                not host_header or origin not in (f"http://{host_header}", f"https://{host_header}")
            )
            if local_only and (
                len(self.headers.get_all("Host", [])) != 1 or host_header not in self._local_hosts()
                or len(self.headers.get_all("Origin", [])) > 1 or bad_origin
            ):
                status, error = HTTPStatus.FORBIDDEN, "Invalid Host or Origin"
            elif not self._authorized():
                status, error = HTTPStatus.UNAUTHORIZED, "Authentication required"
            elif self.command == "POST":
                self.close_connection = True
                if (bad_origin or self.path != urlparse(self.path).path or not host_header
                        or (loopback and host_header.lower() not in self._local_hosts())
                        or (not loopback and not token)
                        or len(self.headers.get_all("Host", [])) != 1
                        or any(len(self.headers.get_all(field, [])) > 1 for field in (
                            "Origin", "Authorization", "Cookie", "Sec-Fetch-Site", "X-Writer-Token"))
                        or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")):
                    status, error = HTTPStatus.FORBIDDEN, "Invalid origin or credentials"
                elif len(self.headers.get_all("Content-Type", [])) != 1 or self.headers.get_content_type() != "application/json":
                    status, error = HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json"
                else:
                    return True
            else:
                return True
            self.close_connection = True
            self._send_json({"ok": False, "error": error}, status=status)
            return False

        def _read_json(self) -> dict[str, Any]:
            return self._kvm_json(limit=4096 if self.path == "/api/hid" else 16 * 1024)

        def _kvm_json(self, limit: int = 4096) -> dict[str, Any]:
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= limit):
                raise ValueError
            self._read_body = True
            raw = self.rfile.read(int(lengths[0]))
            if len(raw) != int(lengths[0]):
                raise ValueError
            return decode_object(raw)

        def _list_cancelled(self) -> bool:
            # KVM closes after one request: EOF or unexpected extra input is a veto,
            # not proof that the external MCP transport is still connected.
            try:
                return stopping.is_set() or bool(select.select([self.connection], [], [], 0)[0])
            except (OSError, ValueError):
                return True

        def _memory(self, op: str, local_hosts: set[str]) -> None:
            owner = op == "owner"
            auth = self.headers.get_all("Authorization", [])
            if (not loopback or self.client_address[0] not in {"127.0.0.1", "::1"}
                    or self.headers["Host"].lower() not in local_hosts
                    or (owner and (not token or len(auth) != 1 or "Cookie" in self.headers
                                   or not hmac.compare_digest(auth[0].encode(), ("Bearer " + token).encode())))):
                self._send_json({"ok": False, "error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                return
            payload = self._kvm_json(limit=64 * 1024)
            if op in {"write", "owner"}:
                with controller.lease.mutation():
                    result = memory.handle("write", payload, owner=owner)
            else:
                result = memory.handle(op, payload)
            self._send_json(result, HTTPStatus.OK if result["ok"] else HTTPStatus.CONFLICT)

        def _settings(self) -> None:
            try:
                if self.command == "POST":
                    payload = self._kvm_json(limit=16 * 1024)
                    with controller.lease.mutation():
                        result = settings.save(payload)
                else:
                    result = settings.read()
            except ControlDenied:
                self._send_json({"ok": False, "error": "Control denied"}, HTTPStatus.CONFLICT)
            except (ValueError, RecursionError):
                self._send_json({"ok": False, "error": "Invalid settings"}, HTTPStatus.BAD_REQUEST)
            except Exception:
                self._send_json({"ok": False, "error": "Settings unavailable"}, HTTPStatus.SERVICE_UNAVAILABLE)
            else:
                self._send_json(result)

        def _console_request(self, path: str) -> None:
            # Keep the existing Web session/Bearer flow, but never accept a query credential
            # or rely on the legacy insecure non-loopback opt-out. No model key is required.
            self.close_connection = True
            host_header = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            local_hosts = self._local_hosts()
            is_settings = path == "/api/settings"
            if (self.path != path or not host_header or len(self.headers.get_all("Host", [])) != 1
                    or len(self.headers.get_all("Origin", [])) > 1
                    or origin not in (None, f"http://{host_header}", f"https://{host_header}")
                    or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none")
                    or len(self.headers.get_all("Sec-Fetch-Site", [])) > 1
                    or (is_settings and self.client_address[0] not in {"127.0.0.1", "::1"})
                    or ((is_settings or not token) and (not loopback or host_header.lower() not in local_hosts))):
                self._send_json({"ok": False, "error": "Invalid origin or credentials"}, HTTPStatus.FORBIDDEN)
                return
            if is_settings:
                self._settings()
                return
            try:
                if self.command == "GET" and path == "/api/kvm/frame":
                    pool = self.headers.get("X-Ticket-Pool")
                    if pool not in ("web", "observer"):
                        pool = "control"
                    jpg, headers = controller.manual.frame(pool=pool)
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
                elif self.command == "POST" and path in {
                    "/api/kvm/memory/list", "/api/kvm/memory/read", "/api/kvm/memory/write", "/api/kvm/memory/owner",
                }:
                    self._memory(path.rsplit("/", 1)[-1], local_hosts)
                    return
                elif self.command == "POST" and path == "/api/kvm/writer":
                    result = controller.writers.update(self._kvm_json(limit=512))
                elif self.command == "POST" and path in {"/api/kvm/rearm", "/api/kvm/confirm-device"}:
                    # Require an independent host credential, even with a valid Web
                    # session or API token. No rearm through LAN or the MCP allowlist.
                    auth = self._kvm_json(limit=512)
                    secret = auth.get("operator_token")
                    if (self.client_address[0] not in {"127.0.0.1", "::1"}
                            or host_header.lower() not in local_hosts
                            or not self.server.rearm_token or not isinstance(secret, str)
                            or not secret.isascii()
                            or not hmac.compare_digest(secret.encode(), self.server.rearm_token)):
                        self._send_json({"ok": False, "error": "Operator access required"}, HTTPStatus.FORBIDDEN)
                        return
                    if stopping.is_set():
                        raise ValueError
                    if path == "/api/kvm/confirm-device":
                        if (set(auth) != {"operator_token", "control_epoch", "frame_id"}
                                or not isinstance(auth.get("frame_id"), str)):
                            raise ValueError
                        result = controller.manual.confirm_device(auth["control_epoch"], auth["frame_id"])
                    else:
                        if set(auth) != {"operator_token", "control_epoch"}:
                            raise ValueError
                        result = controller.manual.rearm(auth["control_epoch"])
                elif self.command == "POST" and path == "/api/kvm/lease":
                    result = controller.lease.update(self._kvm_json())
                elif self.command == "POST" and path == "/api/kvm/read-list":
                    result = controller.manual.read_list(self._kvm_json(), cancelled=self._list_cancelled)
                    # An admitted list is an observation batch, possibly partial.
                    # Keep the acknowledged swipe count and any earlier safe images.
                    if not self._list_cancelled():
                        self._send_json(result)
                    else:
                        controller.writers.delivery_failed(self.headers.get("X-Writer-Token"))
                    return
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
                denied = outcome("input", "rejected", str(exc))
                denied.pop("action")  # Admission failed before any named dispatch.
                self._send_json(denied, HTTPStatus.CONFLICT)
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

        @writer_request
        def do_GET(self) -> None:
            if not self._check_request():
                return
            path = urlparse(self.path).path
            if path == "/api/settings" or path.startswith("/api/kvm/"):
                self._console_request(path)
                return
            if path in ("/", "/index.html"):
                html = WEB_UI_HTML
                host_header = self.headers.get("Host", "").lower()
                if (self.client_address[0] in {"127.0.0.1", "::1"}
                        and host_header in self._local_hosts()
                        and self.server.rearm_token):
                    injected = f'<meta id="hub-operator-token" name="hub-operator-token" content="{self.server.rearm_token.decode("ascii")}">'
                    html = html.replace(_OPERATOR_META, injected, 1)
                body = html.encode("utf-8")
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
                query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                self._send_json(controller.get_status(run_id=query.get("run_id", [None])[0]))
                return

            if path == "/api/audio/status":
                query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                self._send_json(controller.get_audio_status(call_id=query.get("call_id", [None])[0]))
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

        @writer_request
        def do_POST(self) -> None:
            if not self._check_request():
                return
            path = urlparse(self.path).path
            if path == "/api/settings" or path.startswith("/api/kvm/"):
                self._console_request(path)
                return
            try:
                payload = self._read_json()
                validate_operation(path, payload)
            except (ValueError, RecursionError, TypeError):
                self._send_json(outcome("request", "rejected", "Invalid request"), status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/hid":
                try:
                    res = controller.execute_hid(payload)
                except Exception:
                    res = outcome("input", "outcome_unknown", "HID unavailable. Do not replay.")
                status = HTTPStatus.OK if res.get("ok") else (
                    HTTPStatus.SERVICE_UNAVAILABLE if res.get("outcome_unknown") else HTTPStatus.BAD_REQUEST)
                self._send_json(res, status=status)
                return

            if path == "/api/run":
                res = controller.start_run(
                    goal=str(payload.get("goal", "")),
                    max_steps=int(payload.get("max_steps", 20)),
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if path == "/api/stop":
                self._send_json(controller.stop_run(run_id=payload.get("run_id")))
                return

            if path in {"/api/audio/bt-pair", "/api/audio/bt-route", "/api/audio/search-test"}:
                try:
                    with controller.lease.mutation():
                        if not controller.voice_enabled:
                            self._send_json({"ok": False, "error": controller.voice_error}, HTTPStatus.CONFLICT)
                            return
                        if path == "/api/audio/bt-pair":
                            res = controller.audio.enable_pairing(int(payload.get("timeout_s", 180)))
                            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR
                        elif path == "/api/audio/bt-route":
                            res = controller.audio.ensure_route()
                            status = HTTPStatus.OK
                        else:
                            res = controller.test_web_search(str(payload.get("query", "")))
                            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                except ControlDenied:
                    res, status = {"ok": False, "error": "Read-only lease"}, HTTPStatus.CONFLICT
                except Exception:
                    res, status = {"ok": False, "error": "Audio unavailable"}, HTTPStatus.INTERNAL_SERVER_ERROR
                self._send_json(res, status)
                return

            if path == "/api/call/start":
                res = controller.start_call(
                    brief=str(payload.get("brief", "")),
                    target=str(payload.get("target", "")),
                    channel=str(payload.get("channel", "manual")),
                    audio_mode=payload.get("audio_mode"),
                    voice=payload.get("voice"),
                    web_search=payload.get("web_search"),
                    wait_for_answer=bool(payload.get("wait_for_answer", True)),
                    ai_speak_first=bool(payload.get("ai_speak_first", True)),
                    auto_dial=bool(payload.get("auto_dial", False)),
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if path == "/api/call/stop":
                self._send_json(
                    controller.stop_call(
                        str(payload.get("reason", "stopped_by_user")),
                        hangup_device=bool(payload.get("hangup_device", False)),
                        call_id=payload.get("call_id"),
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
        rearm_token = operator_secret.encode("ascii")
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
