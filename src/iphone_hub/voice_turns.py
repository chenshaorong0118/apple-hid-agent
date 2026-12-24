"""Realtime turns, interruption, tool dispatch and farewell confirmation."""

from __future__ import annotations

import asyncio
from typing import Any


class VoiceTurns:
    # Resolve dependencies on the session module at use time so late overrides apply.
    def _clear_pending_turn(self) -> None:
        self._pending_turn = ""
        if self._turn_retry is not None:
            self._turn_retry.cancel()
            self._turn_retry = None

    def _can_retry(self) -> bool:
        return (self._transport_open() and self.gate_state == "live" and self._route_ready()
                and not self._tool_tasks and not self._end_call_task and not self._ending_call)

    async def _retry_unanswered(self, item_id: str, delay: float | None = None) -> None:
        from . import voice

        await voice.asyncio.sleep(voice._RETRY_DELAY_S if delay is None else delay)
        if (not item_id or self._pending_turn != item_id or self._turn_retry is not voice.asyncio.current_task()
                or not self._can_retry() or self._response_active):
            return
        # Consume before yielding. Never replay input, re-dial, or hang up on silence.
        self._pending_turn = ""
        self._emit("turn", phase="retry_unanswered")
        await self._send_ws({"type": "response.create"})

    def _is_farewell(self, response: dict[str, Any]) -> bool:
        if not self._farewell_tag:
            # Legacy local (no phone) callbacks may use event-only acknowledgements.
            return self.cfg.audio_mode == "local" and not response
        metadata = response.get("metadata")
        return (bool(response.get("id")) and isinstance(metadata, dict)
                and metadata.get("farewell") == self._farewell_tag)

    async def _ws_recv_loop(self) -> None:
        from . import voice

        assert self._ws is not None
        async for raw in self._ws:
            if self._stop_req.is_set():
                break
            msg = voice.json.loads(raw)
            etype = msg.get("type", "")

            if etype == "input_audio_buffer.committed":
                item_id = msg.get("item_id")
                if isinstance(item_id, str) and item_id in self._committed:
                    continue
                self._clear_pending_turn()
                # Bound memory without ever re-arming a duplicate after eviction.
                # Beyond the cap, normal automatic VAD continues without retries.
                if isinstance(item_id, str) and 0 < len(item_id) <= 256 and len(self._committed) < 4096:
                    self._committed.add(item_id)
                    if self._can_retry() and (not self._response_active or self._discard_response):
                        self._pending_turn = item_id
            elif etype == "response.created":
                # Transcription is asynchronous and may finish AFTER the normal response.
                response = msg.get("response") or {}
                response_id = response.get("id", "")
                if response_id and response_id in self._responses:
                    continue
                if response_id:
                    self._responses.append(response_id)
                self._clear_pending_turn()
                if self._ending_call:
                    # A VAD/tool reply can race the explicitly requested farewell.
                    if self._farewell_id is not None or not self._is_farewell(response):
                        continue
                    self._farewell_id = response_id
                self._response_active = True
                self._response_id = response_id
                self._discard_response = False
                self._ai_delta_buf = ""
            elif etype == "response.done":
                response = msg.get("response") or {}
                if not self._response_active:
                    # A final without a matching start cannot prove a missing reply.
                    if response.get("id") not in self._responses:
                        self._clear_pending_turn()
                    continue
                if response.get("id", "") != self._response_id:
                    continue  # Late cancellation of an earlier reply.
                self._response_active = False
                self._discard_response = True
                if (self._response_id == self._farewell_id and self._goodbye_done_ev is not None
                        and not self._goodbye_done_ev.is_set()):
                    self._farewell_complete = self._is_farewell(response) and (
                        not response or response.get("status") == "completed"
                    )
                    self._goodbye_done_ev.set()
            elif etype == "input_audio_buffer.speech_started":
                if self._ending_call:
                    continue
                # VAD owns interrupt_response; a second cancel may hit the next turn.
                self._discard_response = True
                self._flush_tx_queue()
            elif etype.startswith("response.") and (
                self._discard_response or msg.get("response_id", "") != self._response_id
            ):
                continue  # No late audio, transcript or device action from a retired response.
            elif etype in ("response.audio.delta", "response.output_audio.delta"):
                # Also suppress retries for legacy id-less audio without a start event.
                self._clear_pending_turn()
                b64 = msg.get("delta", "")
                if b64:
                    await self._enqueue_audio(voice.base64.b64decode(b64))
            elif etype in ("response.audio_transcript.delta", "response.output_audio_transcript.delta"):
                self._ai_delta_buf += msg.get("delta", "")
            elif etype in ("response.audio_transcript.done", "response.output_audio_transcript.done"):
                text = (msg.get("transcript") or self._ai_delta_buf).strip()
                self._ai_delta_buf = ""
                if text:
                    item = {"role": "ai", "text": text, "ts": round(voice.time.time(), 2)}
                    with self._lock:
                        self.transcript.append(item)
                    self._emit("transcript", **item)
            elif etype == "conversation.item.input_audio_transcription.completed":
                text = (msg.get("transcript") or "").strip()
                if text:
                    item_id = msg.get("item_id")
                    if isinstance(item_id, str) and item_id:
                        if item_id in self._transcribed:
                            continue
                        self._transcribed.append(item_id)
                    if (self._pending_turn and self._pending_turn == item_id
                            and self._turn_retry is None and self._can_retry()):
                        self._turn_retry = voice.asyncio.create_task(self._retry_unanswered(self._pending_turn))
                        self._turn_retry.add_done_callback(self._tool_done)
                    item = {"role": "caller", "text": text, "ts": round(voice.time.time(), 2)}
                    with self._lock:
                        self.transcript.append(item)
                    self._emit("transcript", **item)
            elif etype == "response.function_call_arguments.done":
                self._clear_pending_turn()
                if msg.get("name") == "end_call":
                    if self._end_call_task is None:
                        self._end_call_task = voice.asyncio.create_task(self._handle_tool_call(msg))
                else:
                    task = voice.asyncio.create_task(self._handle_tool_call(msg))
                    self._tool_tasks.add(task)
                    task.add_done_callback(self._tool_done)
            elif etype == "error":
                err = msg.get("error") or {}
                if err.get("code") == "response_cancel_not_active":
                    continue
                self._clear_pending_turn()
                self._emit("voice_error", error=str(err))

    def _tool_done(self, task: asyncio.Task[None]) -> None:
        self._tool_tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()):
            self._emit("tool_error", error=str(exc))

    async def _finish_tools(self) -> None:
        from . import voice

        self._clear_pending_turn()
        pending = list(self._tool_tasks)
        for task in pending:
            task.cancel()
        await voice.asyncio.gather(*pending, return_exceptions=True)
        # Closing the WebSocket wakes the receiver before device hangup completes.
        if self._end_call_task is not None:
            if self.end_reason == "hfp_disconnected" or not self._farewell_complete:
                # EOF, stop or worker error before a matching successful farewell:
                # never let a timer turn this into a native hang-up.
                self._end_call_task.cancel()
                await voice.asyncio.gather(self._end_call_task, return_exceptions=True)
            else:
                await self._end_call_task

    async def _handle_tool_call(self, msg: dict[str, Any]) -> None:
        from . import voice

        call_id = msg.get("call_id", "")
        name = msg.get("name", "")
        raw_args = msg.get("arguments") or "{}"
        try:
            args = voice.json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except Exception:
            args = {}

        result: dict[str, Any]
        if name == "web_search" and not self.cfg.web_search_enabled:
            # The advertised tool list isn't an authorization boundary.
            result = {"ok": False, "error": "Web search disabled"}
        elif name == "web_search":
            query = str(args.get("query", "")).strip()
            self._emit("web_search_start", query=query)
            try:
                result = await voice.asyncio.to_thread(
                    voice.perform_web_search,
                    query,
                    api_key=self.cfg.api_key,
                    base_url=self.cfg.base_url,
                    model=self.cfg.search_model,
                )
            except Exception as exc:
                result = {"ok": False, "query": query, "answer": f"搜索失败：{exc}", "ms": 0.0}
            with self._lock:
                self.searches.append(result)
                self.transcript.append(
                    {"role": "search", "text": f"{query} → {result.get('answer', '')}", "ms": result.get("ms"), "ts": round(voice.time.time(), 2)}
                )
            self._emit("web_search_done", **result)
            result = {
                **result,
                "instruction": "请立刻把搜索到的结果用自然简洁的口语告诉对方，并继续自然交流；切勿在还没向对方口头播报结果前就调用 end_call。",
            }

        elif name == "press_dtmf":
            digits = str(args.get("digits", "")).strip()
            await self._async_dtmf(digits)
            result = {"ok": True, "digits": digits}

        elif name == "end_call":
            if self._ending_call or self._stop_req.is_set():
                return
            summary = str(args.get("summary", "")).strip()
            with self._lock:
                if self._stop_req.is_set():
                    return
                self.summary_text = summary
            self._ending_call = True
            self._goodbye_done_ev = voice.asyncio.Event()
            self._emit("ai_end_call", summary=summary)
            result = {
                "ok": True,
                "instruction": "请立刻用一句完整、热情自然的中文向对方礼貌道别（例如：好的没关系，以后有需要随时联系我，祝您生活愉快，拜拜！），说完这句话后系统会自动挂断。",
            }
            if call_id and self._ws is not None:
                await self._send_ws(
                    {
                        "type": "conversation.item.create",
                        "item": {"type": "function_call_output", "call_id": call_id, "output": voice.json.dumps(result, ensure_ascii=False)},
                    }
                )
                self._farewell_tag = voice.uuid4().hex
                await self._send_ws({
                    "type": "response.create", "response": {"metadata": {"farewell": self._farewell_tag}},
                })
            # Wait for the NEW farewell response to start and complete, then drain Bluetooth SCO audio
            try:
                await voice.asyncio.wait_for(self._goodbye_done_ev.wait(), timeout=8.0)
            except voice.asyncio.TimeoutError:
                pass
            drain_deadline = voice.time.perf_counter() + 5.0
            while self._tx_inflight or (self._tx_queue is not None and not self._tx_queue.empty()):
                if self._stop_req.is_set():
                    return
                if voice.time.perf_counter() >= drain_deadline:
                    self._farewell_complete = False
                    break
                await voice.asyncio.sleep(0.05)
            if not self._farewell_complete:
                await self._async_stop("farewell_unconfirmed")
                return
            await voice.asyncio.sleep(0.85)
            if self._stop_req.is_set():
                return
            if not self._route_ready():
                await self._async_stop("farewell_unconfirmed")
                return
            await self._async_stop("ai_completed")
            if self.on_end_call is not None:
                try:
                    await voice.asyncio.to_thread(self.on_end_call, summary)
                except Exception as exc:
                    self._emit("hangup_error", error=str(exc))
            return
        else:
            result = {"ok": False, "error": f"unknown tool {name}"}

        if call_id and self._ws is not None:
            await self._send_ws(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": voice.json.dumps(result, ensure_ascii=False),
                    },
                }
            )
            await self._send_ws({"type": "response.create"})

    async def _async_nudge(self, text: str) -> None:
        from . import voice

        if self._ws is None or not self._route_ready() or self._ending_call:
            return
        self._clear_pending_turn()
        self._emit("nudge", text=text)
        with self._lock:
            self.transcript.append({"role": "nudge", "text": text, "ts": round(voice.time.time(), 2)})
        if self._response_active and not self._discard_response:
            self._discard_response = True
            self._flush_tx_queue()
            await self._send_ws({"type": "response.cancel"})
        await self._send_ws(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"[导演耳语指令，请立刻自然地按此指示回复对方，不要提及指令本身] {text}"}],
                },
            }
        )
        await self._send_ws({"type": "response.create"})

    async def _async_dtmf(self, digits: str) -> None:
        from . import voice

        pcm = voice.generate_dtmf_pcm24(digits)
        if pcm:
            await self._enqueue_audio(pcm)
            with self._lock:
                self.transcript.append({"role": "dtmf", "text": f"DTMF: {digits}", "ts": round(voice.time.time(), 2)})
            self._emit("dtmf", digits=digits)

    async def _async_stop(self, reason: str) -> None:
        self._clear_pending_turn()
        self._stop_req.set()
        with self._lock:
            if not self.end_reason:
                self.end_reason = reason
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
