"""Call lifecycle, dial readiness and verified device hangup for HubController."""

from __future__ import annotations

import threading
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable

from .action_result import outcome
from .voice import VoiceCallSession
from .writer_lease import as_writer

if TYPE_CHECKING:
    from .controller import HubController


def _voice_write(method: Callable) -> Callable:
    """Check before any voice side effects, not only the eventual device tap."""
    @wraps(method)
    def guarded(self: HubController, *args: Any, **kwargs: Any) -> dict[str, Any]:
        from . import controller

        starting = method.__name__ == "start_call"
        stopping = method.__name__ == "stop_call"
        signal_only = stopping and not kwargs.get("hangup_device", False)
        owner = None
        created = False
        result = {}
        try:
            with self._job_lock:
                self.lease.check_locked()
                if starting or (stopping and not signal_only and self.writers.active is None):
                    owner = self.writers.claim_locked("call")
                    created = True
                elif not (signal_only and self.manual.inhibited.is_set()):
                    owner = self.writers.check_locked(voice=True)
                    if owner is None and not stopping:
                        raise controller.ControlDenied("No active call writer")
            with as_writer(owner), self.lease.mutation(stopping=signal_only, voice=True):
                result = method(self, *args, **kwargs)
                if starting and result["ok"]:
                    return {**result, "writer_token": owner.token, "control_epoch": owner.epoch}
                return result
        except controller.LeaseDenied as exc:
            return {"ok": False, "read_only": True, "error": str(exc)}
        except controller.ControlDenied as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            stopped_here = stopping and owner is not None and owner.stopping_thread is threading.current_thread()
            if owner is not None and ((created and not result.get("ok")) or (stopping and created) or stopped_here):
                with self._job_lock:
                    self.writers.release_locked(owner)
    return guarded


class ControllerCall:
    # Read the original module at call time, including its legacy server override hook.
    def get_audio_status(self, call_id: str | None = None) -> dict[str, Any]:
        from . import controller

        if self._mock_audio:
            base: dict[str, Any] = {
                "bluetooth": {"controller": {"ok": True, "name": "mock", "powered": True, "hfp_hf_supported": True}, "devices": [], "connected_devices": []},
                "pipewire": {"ok": True, "virtual_sinks_ready": True, "hfp_call_active": False,
                             "from_phone_ready": False, "to_phone_ready": False},
                "hfp_link_ready": False,
                "bt_audio_ready": True,
            }
        else:
            with self._call_lock:
                owner = self._call
                active = owner is not None and owner.snapshot()["active"]
                bridge = self.audio if active else self._idle_audio
            base = bridge.status()
            if active and isinstance(bridge, controller.PipeWireAudioBridge) and bridge.disconnected:
                owner.disconnect_hfp()
        with self._call_lock:
            stale = not self._mock_audio and owner is not self._call
            if stale:
                # A delayed poll belongs to a different call. Keep the host
                # diagnostics, never attribute its phone/route to the new owner.
                base = {**base, "hfp_link_ready": None,
                        "bluetooth": {**(base.get("bluetooth") or {}), "selected_address": None},
                        "pipewire": {**(base.get("pipewire") or {}), "hfp_call_active": None,
                                     "from_phone_ready": None, "to_phone_ready": None,
                                     "hfp_inputs": [], "hfp_outputs": []}}
            call_snap = self._call.snapshot() if self._call is not None else {"active": False, "state": "idle", "transcript": [], "searches": []}
            call_evs = list(self._call_events)[-40:]
            if call_id is not None and call_id != call_snap.get("call_id"):
                call_snap, call_evs = self._call_history.get(call_id, ({}, []))
            bt = base.get("bluetooth") or {}
            if not self._mock_audio and not stale and "selected_address" in bt:
                self.links.hfp({"selected_address": bt["selected_address"], "hfp_link_ready": base.get("hfp_link_ready"),
                                "route_conflict": (base.get("pipewire") or {}).get("route_conflict"),
                                "pipewire_ok": (base.get("pipewire") or {}).get("ok", True)})
        base["voice_config"] = {
            "model": self.cfg.voice_model,
            "voice": self.cfg.voice_name,
            "language": self.cfg.voice_language,
            "web_search": self.cfg.voice_web_search,
            "search_model": self.cfg.voice_search_model,
            "audio_mode": self.cfg.audio_mode,
        }
        base["call"] = call_snap
        base["call_events"] = call_evs
        return base

    def _await_dial_ready(
        self, call_id: str, stop: threading.Event, *, owner: VoiceCallSession | None = None,
    ) -> None:
        from . import controller

        deadline = controller.time.monotonic() + 20
        session = owner if owner is not None else self._call
        while not stop.is_set() and controller.time.monotonic() < deadline:
            with self._call_lock:
                if session is None or self._call is not session or session.call_id != call_id:
                    raise RuntimeError("通话已取消，未拨号")
                state = session.snapshot()
            if state["state"] == "connecting":
                stop.wait(0.1)
                continue
            if state["state"] not in ("armed", "live") or not state["active"]:
                break
            if state["audio_mode"] == "bluetooth":
                # Require a selected signaling connection, not SCO (often opens after dialing).
                bridge = self.audio
                audio = bridge.status()
                bt = audio.get("bluetooth") or {}
                phones = [p.get("mac") for p in bt.get("connected_devices", [])
                          if p.get("paired") is True and p.get("hfp_ag") is True and p.get("connected") is True]
                if (audio.get("bt_audio_ready") is not True or audio.get("hfp_link_ready") is not True
                        or (isinstance(bridge, controller.PipeWireAudioBridge) and bridge.disconnected)
                        or (audio.get("pipewire") or {}).get("route_conflict")
                        or not bt.get("selected_address") or phones != [bt["selected_address"]]):
                    raise RuntimeError("手机免提未连接，未拨号")
            elif state["audio_mode"] not in ("usb", "local"):
                raise RuntimeError("未知音频模式，未拨号")

            # Never hold _call_lock across a blocking probe; recheck after it.
            with self._call_lock:
                if self._call is not session:
                    raise RuntimeError("通话已取消，未拨号")
                current = session.snapshot()
                if (
                    current["active"] and current["state"] in ("armed", "live")
                    and current.get("end_reason") != "hfp_disconnected"
                    and not stop.is_set() and controller.time.monotonic() < deadline
                ):
                    return
            break
        raise RuntimeError("语音会话未就绪或已停止，未拨号")

    @_voice_write
    def start_call(
        self,
        *,
        brief: str,
        target: str = "",
        channel: str = "phone",
        audio_mode: str | None = None,
        voice: str | None = None,
        web_search: bool | None = None,
        wait_for_answer: bool = True,
        ai_speak_first: bool = True,
        auto_dial: bool = True,
    ) -> dict[str, Any]:
        from . import controller

        with self._job_lock:
            writer = self.writers.check_locked(voice=True)
            if writer is None:
                return {"ok": False, "error": "Control stopped"}
            call_epoch = writer.epoch
            if not self.mock and auto_dial and target.strip() and channel.strip().lower() != "manual":
                self.links.require_locked()
        brief = brief.strip()
        if not brief:
            return {"ok": False, "error": "请填写通话任务说明 (brief)"}
        call_cfg = self.cfg.snapshot()
        if not call_cfg.openai_api_key and not self.mock:
            return {"ok": False, "error": "OPENAI_API_KEY 未配置"}
        with self._call_lock:
            if self._closed:
                return {"ok": False, "error": "Controller closed"}
            if self._starting_call is not None or (self._call is not None and self._call.snapshot().get("active")):
                return {"ok": False, "error": "已有正在进行的 AI 语音通话，请先结束当前通话"}
        vcfg = controller.VoiceCallConfig(
            brief=brief,
            api_key=call_cfg.openai_api_key,
            base_url=call_cfg.openai_base_url,
            model=call_cfg.voice_model,
            voice=(voice or call_cfg.voice_name),
            language=call_cfg.voice_language,
            web_search_enabled=call_cfg.voice_web_search if web_search is None else bool(web_search),
            search_model=call_cfg.voice_search_model,
            audio_mode=(audio_mode or call_cfg.audio_mode),
            wait_for_answer=bool(wait_for_answer),
            ai_speak_first=bool(ai_speak_first),
            target=target.strip(),
            runs_dir=call_cfg.runs_dir,
        )

        def _on_call_ev(ev: dict[str, Any]) -> None:
            with self._call_lock:
                if self._call is not session:
                    return
                if ev.get("event") == "hfp_disconnected" and self._dial_run_id is not None:
                    self.stop_run(owner=(session.call_id, self._dial_run_id))
                    self._dial_run_id = None
                if ev.get("event") == "bt_route" and "selected_address" in ev:
                    self.links.hfp(ev)
                if ev.get("event") == "hfp_disconnected":
                    self.links.hfp({})
                    with self._job_lock:
                        self.writers.release_locked(writer)
                self._call_events.append(ev)

        def _closed() -> None:
            with self._job_lock:
                if not writer.stopping:
                    self.writers.release_locked(writer, interrupt=self._run_owner is writer)

        # An old asynchronous farewell must not hang up a new call or outlive manual stop.
        def _on_ai_end(_summary: str) -> None:
            if not self.mock and vcfg.audio_mode == "bluetooth" and session.end_reason != "hfp_disconnected":
                with as_writer(writer):
                    res = self.hangup_call_on_device(force=False, epoch=call_epoch, owner=session)
                _on_call_ev({"event": "auto_hangup", "ts": round(controller.time.time(), 3), **res})

        def _check_ui_answered() -> str | None:
            if self.mock:
                return None
            raw = self._screen.latest_jpeg()
            if not raw:
                return None
            arr = controller.np.frombuffer(raw, dtype=controller.np.uint8)
            bgr = controller.cv2.imdecode(arr, controller.cv2.IMREAD_COLOR)
            if bgr is None:
                return None
            return controller._dependency("detect_call_timer_on_screen")(bgr, self._get_tree_builder())

        audio = self._idle_audio
        if isinstance(audio, controller.PipeWireAudioBridge) and not self.mock and vcfg.audio_mode == "bluetooth":
            audio = audio.for_call()
        session = controller._dependency("VoiceCallSession")(
            vcfg,
            on_event=_on_call_ev,
            audio_bridge=audio,
            audio_stream_factory=self._audio_stream_factory,
            on_end_call=_on_ai_end,
            check_ui_answered=_check_ui_answered if not self.mock else None,
        )
        with self._call_lock:
            previous = self._call.snapshot() if self._call is not None else None
            with self._job_lock:
                if self._closed or call_epoch != self.manual._epoch or self.manual.inhibited.is_set():
                    error = "Control stopped"
                elif self._starting_call is not None or (previous and previous["active"]):
                    error = "Call already active"
                else:
                    error = None
                    if previous:
                        self._call_history[previous["call_id"]] = (previous, list(self._call_events)[-40:])
                        if len(self._call_history) > 16:
                            self._call_history.popitem(last=False)
                    self._call_events.clear()
                    self.audio = audio
                    self._call = self._starting_call = session
                    writer.session = session
                    session.writer_revoked = writer.revoked
                    session.writer_ready = lambda: self.writers.voice_ready(writer)
                    session.on_closed = _closed
                    self._dial_run_id = None
        if error:
            self._request_voice_stop(session, "start_failed")
            return {"ok": False, "error": error}

        dial_result = None
        try:
            if not self.mock:
                session.start()
            else:
                session.state = "armed" if wait_for_answer else "live"
                session.gate_state = session.state

            if self.manual.epoch != call_epoch or self._call is not session:
                raise RuntimeError("Control stopped")
            if auto_dial and target.strip() and channel.strip().lower() != "manual":
                dial_result = self.start_run(
                    controller._dependency("build_dial_goal")(target, channel=channel), max_steps=15, use_jev=True,
                    safety_confirm=False, call_id=session.call_id, call_epoch=call_epoch,
                )
                if not dial_result.get("ok"):
                    raise RuntimeError(dial_result.get("error") or "Dial run failed")
            with self._call_lock, self._job_lock:
                if self.manual._epoch != call_epoch or self._call is not session:
                    raise RuntimeError("Control stopped")
                self._dial_run_id = dial_result["run_id"] if dial_result else None
                self._starting_call = None
        except Exception as exc:
            with self._call_lock:
                cancelled = self.manual.epoch != call_epoch or self._call is not session
                if self._call is session:
                    self._call = None
                self._starting_call = None
            if dial_result and dial_result.get("ok"):
                self.stop_run(owner=(session.call_id, dial_result["run_id"]))
            if cancelled:
                self._request_voice_stop(session, "manual_stop")
            else:
                session.stop(reason="start_failed")
            return {"ok": False, "error": "Control stopped" if cancelled else str(exc)}

        return {
            "ok": True,
            "call_id": session.call_id,
            "audio_mode": vcfg.audio_mode,
            "voice_model": vcfg.model,
            "web_search": vcfg.web_search_enabled,
            "dial": dial_result,
        }

    @staticmethod
    def _request_voice_stop(session: VoiceCallSession, reason: str) -> None:
        # Native sessions signal synchronously. Older adapters may join in stop().
        if hasattr(type(session), "request_stop"):
            session.request_stop(reason)
        else:
            threading.Thread(target=session.stop, kwargs={"reason": reason}, daemon=True).start()

    @_voice_write
    def stop_call(self, reason: str = "stopped_by_user", *, hangup_device: bool = False,
                  call_id: str | None = None, wait: bool = True) -> dict[str, Any]:
        epoch = self.manual.epoch
        with self._call_lock:
            owner = self._call
            if call_id is not None and (owner is None or owner.call_id != call_id
                                        or (owner is not self._starting_call and not owner.snapshot()["active"])):
                return {"ok": False, "message": "Call no longer current"}
            with self._job_lock:
                if self.writers.active is not None:
                    writer = self.writers.check_locked(voice=True)
                    if writer.session is not None and writer.session is not owner:
                        return {"ok": False, "message": "Call no longer current"}
                    if writer.stopping:
                        return {"ok": False, "message": "Call already stopping"}
                    writer.stopping_thread = threading.current_thread()
            call_id = owner.call_id if owner is not None else None
            if owner is not None:
                if owner is self._starting_call:
                    self._call = None
                if self._dial_run_id is not None:
                    self.stop_run(owner=(owner.call_id, self._dial_run_id))
                    self._dial_run_id = None
        if owner is not None:
            if wait:
                owner.stop(reason=reason)
            else:
                self._request_voice_stop(owner, reason)
            if self.mock:
                owner.state = "ended"
        hangup_res = self.hangup_call_on_device(force=True, epoch=epoch, owner=owner) if hangup_device else None
        if call_id is None and hangup_res is None:
            return {"ok": False, "message": "No active call"}
        return {"ok": True, "call_id": call_id, "hangup": hangup_res}

    def hangup_call_on_device(
        self, *, force: bool = True, epoch: str | None = None, owner: VoiceCallSession | None = None,
    ) -> dict[str, Any]:
        from . import controller

        try:
            with self.manual.reserve(epoch) as (current, _):
                result = self._hangup(force, current, owner)
        except controller.ControlDenied as exc:
            result = {"ok": False, "hung_up": None, "error": str(exc), "attempts": []}
        steps = result["attempts"]
        confirmed = result.get("hung_up") is True or result.get("already_ended") is True
        last = steps[-1] if steps else outcome("tap", "rejected")
        return {**result, "outcome": None if confirmed and not steps else last["outcome"],
                "outcome_unknown": last["outcome_unknown"],
                "observation": ("ready" if result.get("hung_up") is not None else
                                "unavailable" if steps and last["ok"] else "not_attempted"),
                "goal_verification": "verified" if confirmed else "unverified"}

    def _hangup(self, force: bool, epoch: str, owner: VoiceCallSession | None) -> dict[str, Any]:
        """
        Verified Hang-Up with visual or OCR targets:
          Stage 1: OpenCV red circular Hang Up button centroid in bottom third (works on Phone/WeChat/FaceTime)
          Stage 2: OCR label ("挂断" / "Hang Up" / "End Call") fallback tap above label
          Mock only: canonical bottom-center (500, 840) fallback tap
        SCO loss alone never confirms the native phone has hung up.
        """
        from . import controller

        with self._job_lock:
            writer = self.writers.check_locked()
            bridge = self.audio
            audio = bridge if writer and writer.session is not None else self._idle_audio
        selected_address = None
        if owner is None:
            owner = self._call

        def _current() -> bool:
            return epoch == self.manual.epoch and owner is self._call and bridge is self.audio

        def _call_state(*, confirming: bool = False) -> str | None:
            nonlocal selected_address
            try:
                pw = audio.inspect_hfp()
                if not _current():
                    return None
                self.links.hfp(pw)
                if (not _current() or pw.get("pipewire_ok") is not True
                        or pw.get("hfp_link_ready", True) is not True or pw.get("route_conflict")):
                    return None
                if selected_address is not None and selected_address != pw.get("selected_address"):
                    return None
                selected_address = pw.get("selected_address")
                if pw.get("native_call_active") is False:
                    return "ended"
                if pw.get("hfp_call_active") is True:
                    return "routed"
                if pw.get("hfp_call_active") is False:
                    # Absent duplex does not imply SCO release (e.g. a one-way route).
                    if confirming and (pw.get("native_call_active") is True or
                                       pw.get("transport_state", "idle") != "idle" or
                                       pw.get("from_phone_ready", False) is not False or
                                       pw.get("to_phone_ready", False) is not False or
                                       pw.get("hfp_inputs") or pw.get("hfp_outputs")):
                        return None
                    return "no_duplex"
            except Exception:
                pass
            return None

        if not self.mock:
            initial = _call_state()
            if initial is None:
                return {"ok": False, "hung_up": None, "error": "PipeWire call state unknown", "attempts": []}
            if initial == "ended":
                return {"ok": True, "hung_up": True, "already_ended": True, "attempts": []}

        attempts: list[dict[str, Any]] = []

        def _visual_release(after_ns: int, deadline: float) -> bool | None:
            # The phone may redraw before the HID ACK arrives. Only after success,
            # accept a producer timestamp newer than dispatch, never a cached VFR frame.
            try:
                while True:
                    sample = self._screen.live_jpeg()
                    if (not _current() or sample.generation != generation or
                            not 0 <= controller.time.time_ns() - sample.mtime_ns <= controller.MAX_FRAME_AGE_S * 1e9):
                        return None
                    if sample.mtime_ns > after_ns:
                        break
                    if controller.time.perf_counter() >= deadline:
                        return None
                    controller.time.sleep(0.05)
                bgr = controller.cv2.imdecode(controller.np.frombuffer(sample.raw, controller.np.uint8), controller.cv2.IMREAD_COLOR)
                if bgr is None or bgr.max() < 8:
                    return None
                bgr = controller.resize_to_width(bgr, self.cfg.screen_width)
                if frame.bgr.shape != bgr.shape or controller._dependency("find_red_hangup_button")(bgr) is not None:
                    return None
                # The pickup detector requires a red button. Check its timer ROI
                # independently, and do not reuse a cached tree from before the tap.
                h, w = bgr.shape[:2]
                builder = self._get_tree_builder()
                crop = bgr[int(h * 0.05):int(h * 0.15), int(w * 0.30):int(w * 0.70)]
                timer = builder.build(crop, use_cache=False)
                if any(controller._CALL_TIMER_RE.search(e.label) for e in timer.elements):
                    return None
                controls = builder.build(bgr[int(h * 0.65):], use_cache=False)
                if any(controls.find_text_elements(label)[1] for label in controller._HANGUP_LABELS):
                    return None
                controller.require_live_screen(self._screen, generation)
                if _current() and 0 <= controller.time.time_ns() - sample.mtime_ns <= controller.MAX_FRAME_AGE_S * 1e9:
                    return True
            except Exception:
                pass  # Unknown OCR, probe, or frame identity cannot prove absence.
            return None

        def _wait_hangup(after_ns: int, max_s: float = 1.4) -> bool | None:
            if self.mock:
                return True
            deadline = controller.time.perf_counter() + max_s
            while True:
                state = _call_state(confirming=True)
                if state is None:
                    return None
                if state == "ended":
                    return True
                if state == "no_duplex":
                    return _visual_release(after_ns, deadline)
                if controller.time.perf_counter() >= deadline:
                    return False
                controller.time.sleep(0.20)

        def _stop(error: str) -> dict[str, Any]:
            return {"ok": False, "hung_up": None, "error": error, "attempts": attempts}

        try:
            generation = controller.require_live_screen(self._screen).get("frame_generation", "0")
            frame = self._screen.grab(target_width=self.cfg.screen_width)
            if frame is None:
                return _stop("No AirPlay frame")
            ticket = self.manual.hangup_ticket(frame.source)
        except Exception as exc:
            return _stop(str(exc))

        def _tap(stage: str, spot: tuple[int, int]) -> dict[str, Any]:
            def still_present(sample) -> bool:
                if not _current():
                    return False
                if self.mock:
                    return True
                image = controller.cv2.imdecode(controller.np.frombuffer(sample.raw, controller.np.uint8),
                                                controller.cv2.IMREAD_COLOR)
                if image is None:
                    return False
                current = controller.resize_to_width(image, self.cfg.screen_width)
                if frame.bgr.shape != current.shape or controller.frames_changed(frame.bgr, current, threshold=12)[0]:
                    return False
                if stage == "red_button":
                    target = controller._dependency("find_red_hangup_button")(current)
                else:
                    tree = self._get_tree_builder().build(current, use_cache=False)
                    _, pairs = tree.find_text_elements(stage.removeprefix("ocr:"))
                    target = next(((e.cx, max(660, e.cy - 55)) for e, _ in pairs if e.cy >= 650), None)
                return bool(target and all(abs(a - b) <= 10 for a, b in zip(target, spot)) and _current())

            try:
                if not self.mock:
                    state = _call_state()
                    if state is None:
                        return _stop("PipeWire call state unknown")
                    if state == "ended":
                        return {"ok": True, "hung_up": True, "already_ended": True, "attempts": attempts}
                controller.require_live_screen(self._screen, generation)
                after_ns, res = self.manual.verified_tap(ticket, spot, still_present)
            except controller.ControlDenied as exc:
                return _stop(str(exc))
            except Exception:
                return _stop("Cannot verify hangup target; tap withheld")
            attempts.append({"stage": stage, "spot": spot, **res})
            if not res["ok"]:
                return _stop("Hangup tap not confirmed; no further taps")
            try:
                ended = _wait_hangup(after_ns)
            except Exception:
                return _stop("Hangup tap acknowledged. Observation unavailable.")
            if ended is None or not _current():
                return _stop("Hangup not confirmed; no further taps")
            return {"ok": ended, "hung_up": ended, "stage": stage, "attempts": attempts}


        red_spot = controller._dependency("find_red_hangup_button")(frame.bgr)
        if red_spot is not None:
            return _tap("red_button", red_spot)

        try:
            tree = self._get_tree_builder().build(frame.bgr)
        except Exception:
            return _stop("Hangup OCR unavailable")
        for lbl in controller._HANGUP_LABELS:
            status, pairs = tree.find_text_elements(lbl)
            hits = [e for e, _ in pairs if e.cy >= 650] if status != "none" else []
            if hits:
                elem = hits[0]
                return _tap(f"ocr:{lbl}", (elem.cx, max(660, elem.cy - 55)))
        if self.mock:
            return _tap("fallback_center_500_840", (500, 840))

        return _stop("No hangup control detected; hangup not confirmed")

    def _voice_session(self) -> VoiceCallSession:
        from . import controller

        # No blocking third-party callback under the call or admission lock.
        with self._call_lock, self._job_lock:
            writer = self.writers.check_locked(voice=True)
            if writer is None or writer.stopping or self._call is None or writer.session is not self._call:
                raise controller.ControlDenied("No active call")
            return self._call

    @_voice_write
    def open_call_gate(self) -> dict[str, Any]:
        session = self._voice_session()
        return {"ok": session.open_gate_now("manual"), "call_id": session.call_id}

    @_voice_write
    def nudge_call(self, text: str) -> dict[str, Any]:
        session = self._voice_session()
        return {"ok": session.nudge(text), "call_id": session.call_id}

    @_voice_write
    def dtmf_call(self, digits: str) -> dict[str, Any]:
        session = self._voice_session()
        return {"ok": session.send_dtmf(digits), "call_id": session.call_id}

    def test_web_search(self, query: str) -> dict[str, Any]:
        from . import controller

        query = query.strip()
        if not query:
            return {"ok": False, "error": "Query cannot be empty"}
        if self.mock:
            return {"ok": True, "query": query, "answer": f"[mock] search result for {query}", "ms": 5.0, "model": self.cfg.voice_search_model}
        return controller.perform_web_search(
            query,
            api_key=self.cfg.openai_api_key,
            base_url=self.cfg.openai_base_url,
            model=self.cfg.voice_search_model,
        )
