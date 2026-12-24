"""HFP routing, answer gating and duplex PCM queues."""

from __future__ import annotations

from typing import Any


class VoiceAudio:
    # Resolve dependencies on the session module at use time so late overrides apply.
    def _route_ready(self) -> bool:
        from . import voice

        if self._stop_req.is_set() or (self.writer_revoked is not None and self.writer_revoked.is_set()):
            return False
        if self.cfg.audio_mode != "bluetooth":
            return True
        bridge = self._audio_bridge
        return self.hfp_active is True and not (isinstance(bridge, voice.PipeWireAudioBridge) and bridge.disconnected)

    def _clear_audio(self) -> None:
        with self._lock:
            self.hfp_active = self.hfp_link_ready = None
            self.caller_rms = self.ai_rms = 0.0
            self.gate_state = "closed"
        self._gate.reset()
        self._flush_tx_queue()

    def disconnect_hfp(self) -> None:
        """Terminal for this call only. No device hangup and no resume after reconnect."""
        with self._lock:
            if self._stop_req.is_set() or self.end_reason == "hfp_disconnected":
                return
            self._stop_req.set()
            self.end_reason = "hfp_disconnected"
            self.hfp_active = self.hfp_link_ready = None
            self.caller_rms = self.ai_rms = 0.0
            self.gate_state = "closed"
        self._signal_worker()
        self._emit("hfp_disconnected")

    def _observe_route(self, res: dict[str, Any]) -> None:
        from . import voice

        active = res.get("hfp_call_active")
        link = res.get("hfp_link_ready")
        if "hfp_link_ready" not in res and not isinstance(self._audio_bridge, voice.PipeWireAudioBridge):
            # Older explicitly injected stream providers have one duplex flag.
            link = active
        elif res.get("from_phone_ready") is not True or res.get("to_phone_ready") is not True:
            active = None if active is None else False
        with self._lock:
            if self._stop_req.is_set():
                return
            previous = self.hfp_active
            lost = link is not True or (previous is True and active is not True)
            if not lost:
                self.hfp_link_ready, self.hfp_active = True, active
        if lost:
            self.disconnect_hfp()
            self._clear_audio()
            return
        if previous != active or res.get("actions"):
            self._emit("bt_route", **res)

    async def _bt_router_loop(self) -> None:
        from . import voice

        while not self._stop_req.is_set():
            try:
                res = await voice.asyncio.to_thread(self._audio_bridge.ensure_route)
                self._observe_route(res)
            except Exception:
                self.disconnect_hfp()
                return
            if self._route_ready() and not self.cfg.wait_for_answer and self.gate_state == "armed":
                await self._activate_live("wait_for_answer_disabled")
            await voice.asyncio.sleep(0.75)

    async def _ui_answer_loop(self) -> None:
        """Fast (<35ms) top-center call timer detector (00:00 / 00:01) to open gate immediately on pickup."""
        from . import voice

        while not self._stop_req.is_set() and self.gate_state == "armed":
            if self._route_ready():
                try:
                    reason = await voice.asyncio.to_thread(self.check_ui_answered)  # type: ignore[arg-type]
                    if reason and self.gate_state == "armed":
                        await self._activate_live(reason)
                        return
                except Exception:
                    pass
            await voice.asyncio.sleep(0.35)

    async def _activate_live(self, reason: str, preroll: bytes = b"") -> None:
        from . import voice

        with self._lock:
            if not self._route_ready() or self.gate_state != "armed":
                return
            self.gate_state = "live"
            self.state = "live"
        self._emit("gate_opened", reason=reason)
        if preroll and self._ws is not None:
            await self._send_ws(
                {"type": "input_audio_buffer.append", "audio": voice.base64.b64encode(preroll).decode("ascii")}
            )
        # If callee already spoke in preroll ("哈喽"/"喂"), let semantic_vad reply directly without
        # sending a colliding nudge that would be cancelled by speech_started barge-in.
        if self.cfg.ai_speak_first and not (reason.startswith("speech_detected") and preroll):
            await self._async_nudge("电话刚刚接通，对方已经拿起电话，请立刻自然简短地打招呼并直接推进通话任务。")

    async def _rx_audio_loop(self) -> None:
        from . import voice

        assert self._audio_stream is not None
        while not self._stop_req.is_set():
            chunk = await self._audio_stream.read_pcm(voice.FRAME_BYTES)
            if not chunk:
                if self._stop_req.is_set():
                    return
                raise RuntimeError("pw-cat RX: unexpected EOF")
            with self._lock:
                if not self._route_ready():
                    continue
                self.caller_rms = voice.pcm16_rms(chunk)
            if self.gate_state == "armed":
                reason = self._gate.feed(chunk)
                if reason:
                    preroll = self._gate.take_preroll()
                    await self._activate_live(reason, preroll=preroll)
                continue
            if self._ws is not None:
                await self._send_ws(
                    {"type": "input_audio_buffer.append", "audio": voice.base64.b64encode(chunk).decode("ascii")}
                )

    async def _tx_audio_loop(self) -> None:
        from . import voice

        assert self._audio_stream is not None and self._tx_queue is not None
        while not self._stop_req.is_set():
            pcm = await self._tx_queue.get()
            with self._lock:
                if not pcm or not self._route_ready():
                    continue
                self.ai_rms = voice.pcm16_rms(pcm)
            epoch = self._tx_epoch
            self._tx_inflight = True
            try:
                # A write may complete synchronously; yield between 20 ms slices.
                # A barge-in cannot recall audio already handed to the driver.
                for offset in range(0, len(pcm), voice.FRAME_BYTES):
                    if epoch != self._tx_epoch or not self._route_ready():
                        break
                    if self.writer_ready is not None and not self.writer_ready():
                        self.request_stop(reason="writer_revoked")
                        return
                    chunk = pcm[offset:offset + voice.FRAME_BYTES]
                    deadline = voice.time.monotonic() + len(chunk) / (2 * voice.SAMPLE_RATE)
                    await self._audio_stream.write_pcm(chunk)
                    await voice.asyncio.sleep(max(0.0, deadline - voice.time.monotonic()))
            except OSError as exc:
                if self._stop_req.is_set():
                    return
                raise RuntimeError(f"pw-cat TX: stream failed: {exc}") from exc
            finally:
                self._tx_inflight = False

    def _flush_tx_queue(self) -> None:
        # An interruption, lost route or overrun also retires the old reply timer.
        from . import voice

        self._clear_pending_turn()
        self._tx_epoch += 1
        if self._tx_queue is None:
            return
        while not self._tx_queue.empty():
            try:
                self._tx_queue.get_nowait()
            except voice.asyncio.QueueEmpty:
                break

    async def _enqueue_audio(self, pcm: bytes) -> None:
        from . import voice

        if self._tx_queue is None or not pcm or not self._route_ready():
            return
        try:
            self._tx_queue.put_nowait(pcm)
        except voice.asyncio.QueueFull:
            self._flush_tx_queue()
            self._tx_queue.put_nowait(pcm)
