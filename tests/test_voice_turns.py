"""Scripted Realtime events and synthetic calls. No device, model key or network."""
import asyncio
import base64
import json
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from iphone_hub import voice
from iphone_hub.voice import FRAME_BYTES, VoiceCallConfig, VoiceCallSession


def commit(key):
    return {"type": "input_audio_buffer.committed", "item_id": key}


def final(key, text="请继续"):
    return {"type": "conversation.item.input_audio_transcription.completed", "item_id": key, "transcript": text}


def response(key, status=None):
    if status is None:
        return {"type": "response.created", "response": {"id": key}}
    return {"type": "response.done", "response": {"id": key, "status": status}}


def audio(key, data):
    return {"type": "response.output_audio.delta", "response_id": key, "delta": base64.b64encode(data).decode()}


def speech():
    return {"type": "input_audio_buffer.speech_started"}


async def ticks():
    # Yield to pending event handlers and the zero-delay test retry, not wall-time heuristics.
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.fixture
def call(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "_RETRY_DELAY_S", 0, raising=False)
    cfg = VoiceCallConfig("offline", "", runs_dir=tmp_path, wait_for_answer=False, ai_speak_first=False)
    bridge = Mock()
    bridge.ensure_route.return_value = {
        "hfp_call_active": True, "hfp_link_ready": True, "from_phone_ready": True, "to_phone_ready": True,
    }
    stream = AsyncMock()
    stream.read_pcm.side_effect = lambda n: b""
    v = VoiceCallSession(cfg, audio_bridge=bridge, audio_stream=stream, on_end_call=Mock())
    v.hfp_active = True
    ws = MagicMock()
    ws.recv = AsyncMock(side_effect=['{"type":"session.created"}', '{"type":"session.updated"}'])
    ws.send = AsyncMock()
    ws.close = AsyncMock()
    v._ws = ws
    return v


def sent(v):
    return [json.loads(c.args[0]) for c in v._ws.send.await_args_list]


async def feed(v, *messages):
    async def events():
        for message in messages:
            yield json.dumps(message)
        await ticks()

    v._ws.__aiter__.side_effect = events
    await v._ws_recv_loop()


def test_disabled_search_denies_tool_without_recording_arguments(call):
    call.cfg.web_search_enabled = False
    call.on_event = Mock()
    with patch.object(voice, "perform_web_search") as search:
        asyncio.run(call._handle_tool_call({"name": "web_search", "call_id": "x",
                                            "arguments": {"query": "private"}}))
        search.assert_not_called()
    messages = sent(call)
    assert not json.loads(messages[0]["item"]["output"])["ok"]
    assert "private" not in str(messages) and not call.searches and not call.transcript
    call.on_event.assert_not_called()


def test_bounded_history_keeps_cursor_and_metadata_totals(call):
    call.transcript.extend({"text": str(i)} for i in range(100))
    call.searches.extend({"query": str(i)} for i in range(25))
    snap = call.snapshot()
    assert len(call.transcript) == 80 and len(call.searches) == 20
    assert [entry["seq"] for entry in snap["transcript"]] == list(range(21, 101))
    assert snap["searches"][0] == {"query": "5"}
    call.request_stop("stopped_by_user")
    call._run_thread()
    meta = json.loads((call.run_dir / "call_summary.json").read_text())
    assert meta["transcript_count"] == 100 and meta["search_count"] == 25


def test_three_turns_real_worker_recovers_second_turn_once(call):
    ws, stream = call._ws, call._audio_stream
    inbound = b"\x05\0" * (FRAME_BYTES // 2)
    frames = [bytes([i, 0]) * (FRAME_BYTES // 2) for i in range(1, 4)]
    heard = asyncio.Queue()
    captured = asyncio.Event()

    async def read(n):
        assert n == FRAME_BYTES
        if stream.read_pcm.await_count == 1:
            return inbound
        await asyncio.Event().wait()

    async def send(raw):
        msg = json.loads(raw)
        if msg["type"] == "input_audio_buffer.append":
            assert base64.b64decode(msg["audio"]) == inbound
            captured.set()

    async def events():
        await asyncio.wait_for(captured.wait(), 2)
        for i, key in enumerate(("a", "b", "c")):
            yield json.dumps(speech())
            yield json.dumps(commit(key))
            yield json.dumps(final(key))
            if key == "b":  # No automatic response. Duplicated ASR cannot trigger two retries.
                yield json.dumps(final(key))
                await ticks()
                if not any(json.loads(c.args[0])["type"] == "response.create" for c in ws.send.await_args_list):
                    return  # The missing second reply stays missing without an explicit fallback.
            yield json.dumps(response(key))
            yield json.dumps(audio(key, frames[i]))
            yield json.dumps(response(key, "completed"))
            assert await asyncio.wait_for(heard.get(), 2) == frames[i]

    stream.read_pcm.side_effect = read
    stream.write_pcm.side_effect = heard.put_nowait
    ws.send.side_effect = send
    ws.__aiter__.side_effect = events
    with patch("iphone_hub.voice.websockets.connect") as connect:
        connect.return_value.__aenter__.return_value = ws
        call.start()
        call._thread.join(4)
    assert not call._thread.is_alive()
    assert call.state == "ended" and call.end_reason == "completed", call.end_reason
    outgoing = [json.loads(c.args[0]) for c in ws.send.await_args_list]
    assert [m for m in outgoing if m["type"].startswith("response.")] == [{"type": "response.create"}]
    assert len([m for m in outgoing if m["type"] == "input_audio_buffer.append"]) == 1
    assert [c.args[0] for c in stream.write_pcm.await_args_list] == frames
    assert [m["text"] for m in call.transcript if m["role"] == "caller"] == ["请继续"] * 3
    stream.close.assert_awaited_once_with()
    call.on_end_call.assert_not_called()


def test_completed_response_before_its_transcript_does_not_repeat(call):
    asyncio.run(feed(call, commit("a"), response("ra"), response("ra", "completed"), final("a")))
    assert sent(call) == []


def test_out_of_order_identical_text_old_and_redelivered_items(call):
    async def scenario():
        await feed(call, commit("a"), commit("b"), final("b"), final("a"))
        assert sent(call) == [{"type": "response.create"}]
        await feed(call, final("b"), commit("b"), final("b"), commit("a"), final("a"))
        assert sent(call) == [{"type": "response.create"}]

    asyncio.run(scenario())


@pytest.mark.parametrize("later", [
    "normal", "uncommitted", "silence", "stopped", "no_hfp", "armed", "interrupt",
    "ending", "next_commit", "busy_tool", "nudge", "ambiguous", "error", "legacy_audio",
])
def test_never_prompt_from_ineligible_or_superseded_input(call, later):
    async def scenario():
        async def script():
            yield json.dumps(commit("a"))
            yield json.dumps(final("z" if later == "uncommitted" else "a", "  " if later == "silence" else "你好"))
            if later == "normal":
                yield json.dumps(response("r"))
                yield json.dumps(response("r", "completed"))
            elif later == "ambiguous":
                yield json.dumps(response("unknown", "completed"))
            elif later == "legacy_audio":
                yield json.dumps(audio("", bytes(FRAME_BYTES)))
            elif later == "error":
                yield json.dumps({"type": "error", "error": {"code": "unavailable"}})
            elif later == "stopped":
                call._stop_req.set()
            elif later == "no_hfp":
                call.hfp_active = False
            elif later == "armed":
                call.gate_state = "armed"
            elif later == "interrupt":
                yield json.dumps(speech())
            elif later == "ending":
                call._ending_call = True
            elif later == "next_commit":
                yield json.dumps(commit("b"))
            elif later == "busy_tool":
                call._tool_tasks.add(asyncio.create_task(asyncio.Event().wait()))
            elif later == "nudge":
                await call._async_nudge("请继续")
            await ticks()

        call._ws.__aiter__.side_effect = script
        await call._ws_recv_loop()
        await call._finish_tools()
        if later == "nudge":
            assert [r["type"] for r in sent(call)] == ["conversation.item.create", "response.create"]
        else:
            assert sent(call) == []
        call.on_end_call.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["usb", "local"])
def test_non_bluetooth_turn_does_not_need_hfp(call, mode):
    call.cfg.audio_mode = mode
    call.hfp_active = False
    asyncio.run(feed(call, commit("a"), final("a")))
    assert sent(call) == [{"type": "response.create"}]


def test_lost_route_or_retired_session_cannot_revive_a_retry(call):
    async def scenario():
        async def events():
            yield json.dumps(commit("a"))
            yield json.dumps(final("a"))
            call.hfp_active = False
            call._flush_tx_queue()
            call.hfp_active = True
            yield json.dumps(final("a"))
            yield json.dumps(commit("b"))
            yield json.dumps(final("b"))
            call.stop()
            await ticks()

        call._ws.__aiter__.side_effect = events
        await call._ws_recv_loop()
        assert sent(call) == []

    asyncio.run(scenario())


@pytest.mark.parametrize("key", ["hfp_link_ready", "from_phone_ready", "to_phone_ready"])
def test_observed_disconnect_cannot_rearm_old_turn_on_route_recovery(call, key):
    async def scenario():
        ready = call._audio_bridge.ensure_route.return_value

        async def script():
            yield json.dumps(commit("a"))
            yield json.dumps(final("a"))
            # The final was eligible. Retire the call before its delayed send.
            call._observe_route({**ready, key: False})
            call._observe_route(ready)
            await ticks()

        call._ws.__aiter__.side_effect = script
        await call._ws_recv_loop()
        assert call.end_reason == "hfp_disconnected" and call.gate_state == "closed"
        assert sent(call) == []
        call.on_end_call.assert_not_called()
        # A new call owns its own turn IDs even when the item ID is reused.
        new = VoiceCallSession(call.cfg, audio_bridge=call._audio_bridge, audio_stream=AsyncMock())
        new._observe_route(ready)
        new._ws = MagicMock()
        new._ws.send = AsyncMock()
        await feed(new, commit("a"), final("a"))
        assert sent(new) == [{"type": "response.create"}]
        assert sent(call) == []

    asyncio.run(scenario())


def test_suspended_retry_is_cancelled_on_barge_in(call):
    async def scenario():
        started, released = asyncio.Event(), asyncio.Event()
        sent_messages = []

        async def send(raw):
            started.set()
            await released.wait()
            sent_messages.append(raw)

        call._ws.send.side_effect = send
        await feed(call, commit("1"), final("1"))
        assert started.is_set()
        await feed(call, speech())
        released.set()
        await ticks()
        assert sent_messages == []

    asyncio.run(scenario())


def test_vad_already_owns_cancel_but_explicit_nudge_still_interrupts(call):
    async def scenario():
        await feed(call, response("a"), speech(), response("a", "cancelled"), response("b"))
        assert sent(call) == []
        await call._async_nudge("确认")
        assert [m["type"] for m in sent(call)] == ["response.cancel", "conversation.item.create", "response.create"]

    asyncio.run(scenario())


def test_interrupt_stops_already_dequeued_pcm_and_late_response_events(call):
    async def scenario():
        call._tx_queue = asyncio.Queue()
        first_write, release, new_write = asyncio.Event(), asyncio.Event(), asyncio.Event()
        old, new = b"\x11\0" * 24000, b"\x22\0" * 480
        chunks = []

        async def write(data):
            chunks.append(data)
            if not first_write.is_set():
                first_write.set()
                await release.wait()
            elif data == new:
                new_write.set()

        call._audio_stream.write_pcm.side_effect = write
        tx = asyncio.create_task(call._tx_audio_loop())
        await feed(call, response("r1"), audio("r1", old))
        await asyncio.wait_for(first_write.wait(), 1)
        stale_tool = {"type": "response.function_call_arguments.done", "name": "end_call", "response_id": "r1"}
        await feed(call, speech(), audio("r1", old), response("r2"), response("r1", "cancelled"),
                   response("r1"), audio("r1", old), stale_tool, audio("r2", new))
        release.set()
        await asyncio.wait_for(new_write.wait(), 1)
        tx.cancel()
        await asyncio.gather(tx, return_exceptions=True)
        assert chunks == [old[:FRAME_BYTES], new]
        assert call._response_active and not sent(call)
        assert call._end_call_task is None

    asyncio.run(scenario())


def test_explicit_dtmf_is_still_played_without_a_model_turn(call):
    async def scenario():
        call._tx_queue = asyncio.Queue()
        await call._async_dtmf("1")
        assert call._tx_queue.get_nowait() == voice.generate_dtmf_pcm24("1")
        assert sent(call) == []

    asyncio.run(scenario())


def test_chunked_output_preserves_samples_and_tail(call):
    async def scenario():
        call._tx_queue = asyncio.Queue()
        data = b"\x11\0" * (FRAME_BYTES + 7)
        chunks = []

        async def write(chunk):
            chunks.append(chunk)
            if sum(map(len, chunks)) >= len(data):
                call._stop_req.set()

        call._audio_stream.write_pcm.side_effect = write
        await call._enqueue_audio(data)
        await asyncio.wait_for(call._tx_audio_loop(), 1)
        assert list(map(len, chunks)) == [FRAME_BYTES, FRAME_BYTES, 14]
        assert b"".join(chunks) == data

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["cancelled", "failed", "missing_tag", "completed"])
def test_farewell_ignores_old_done_and_only_completed_current_response_can_hang_up(call, status):
    async def scenario():
        await feed(call, {"type": "response.function_call_arguments.done", "name": "end_call", "call_id": "tool"})
        tag = sent(call)[-1].get("response", {}).get("metadata", {})
        await feed(call, response("unrelated"), response("unrelated", "completed"))
        assert not call._goodbye_done_ev.is_set()
        assert tag["farewell"]
        start, done = response("bye"), response("bye", "completed" if status == "missing_tag" else status)
        start["response"]["metadata"] = tag
        if status != "missing_tag":
            done["response"]["metadata"] = tag
        await feed(call, start, response("old", "completed"))
        assert not call._goodbye_done_ev.is_set()
        await feed(call, done)
        await asyncio.wait_for(call._finish_tools(), 2)
        if status == "completed":
            call.on_end_call.assert_called_once_with("")
        else:
            call.on_end_call.assert_not_called()
        assert [m["type"] for m in sent(call)] == ["conversation.item.create", "response.create"]

    asyncio.run(scenario())


def test_verified_farewell_in_live_worker_waits_for_local_pcm_before_hangup(call):
    ws, stream = call._ws, call._audio_stream
    closed, requested = asyncio.Event(), asyncio.Event()
    order = []

    async def receive(n):
        await asyncio.Event().wait()

    async def send(raw):
        if json.loads(raw)["type"] == "response.create":
            requested.set()

    async def events():
        yield json.dumps(response("tool-response"))
        yield json.dumps({"type": "response.function_call_arguments.done", "name": "end_call",
                          "call_id": "tool", "response_id": "tool-response"})
        yield json.dumps(response("tool-response", "completed"))
        await asyncio.wait_for(requested.wait(), 2)
        tag = sent(call)[-1].get("response", {}).get("metadata")
        for status in (None, "completed"):
            message = response("bye", status)
            message["response"]["metadata"] = tag
            yield json.dumps(message)
            if status is None:
                yield json.dumps(audio("bye", bytes(FRAME_BYTES * 2)))
        await asyncio.wait_for(closed.wait(), 2)

    stream.read_pcm.side_effect = receive
    stream.write_pcm.side_effect = lambda data: order.append(len(data))
    ws.send.side_effect = send
    ws.close.side_effect = closed.set
    ws.__aiter__.side_effect = events
    call.on_end_call.side_effect = lambda summary: order.append("hangup")
    with patch("iphone_hub.voice.websockets.connect") as connect:
        connect.return_value.__aenter__.return_value = ws
        call.start()
        call._thread.join(4)
    assert not call._thread.is_alive()
    assert order == [FRAME_BYTES, FRAME_BYTES, "hangup"]
    assert call.state == "ended" and call.end_reason == "ai_completed", call.end_reason
    stream.close.assert_awaited_once_with()


@pytest.mark.parametrize("exit_path", [
    "eof", "bad_message", "stop", "stop_during_end", "eof_during_end", "premature_eof_during_end",
    "eof_race", "bad_message_race",
])
def test_worker_cleans_up_retry_and_async_generators_even_on_failure(call, monkeypatch, exit_path):
    # Emulate a stream with an open generator and a child task after start.
    race = exit_path.endswith("_race")
    monkeypatch.setattr(voice, "_RETRY_DELAY_S", 0 if race else 60, raising=False)
    ws, stream = call._ws, call._audio_stream
    closed = []

    async def source():
        try:
            yield b""
        finally:
            closed.append("source")

    async def child():
        try:
            await asyncio.Event().wait()
        finally:
            closed.append("child")

    async def start():
        stream.source = source()
        await anext(stream.source)
        stream.child = asyncio.create_task(child())

    async def read(n):
        await asyncio.Event().wait()

    async def events():
        yield json.dumps(commit("a"))
        yield json.dumps(final("a"))
        if not race:  # Or let EOF/error coincide with the retry deadline.
            await ticks()
        if exit_path.endswith("_during_end"):
            yield json.dumps({"type": "response.function_call_arguments.done", "name": "end_call", "call_id": "tool"})
            await ticks()
            if exit_path == "premature_eof_during_end":
                for status in (None, "completed"):
                    message = response("bye", status)
                    message["response"]["metadata"] = sent(call)[-1].get("response", {}).get("metadata")
                    yield json.dumps(message)
        if exit_path.startswith("bad_message"):
            yield "{"
        elif exit_path.startswith("stop"):
            call.stop()

    stream.start.side_effect = start
    stream.read_pcm.side_effect = read
    ws.__aiter__.side_effect = events
    with patch("iphone_hub.voice.websockets.connect") as connect:
        connect.return_value.__aenter__.return_value = ws
        call.start()
        call._thread.join(4)
    assert not call._thread.is_alive()
    assert call.state == ("error" if exit_path.startswith("bad_message") else "ended"), call.end_reason
    assert sorted(closed) == ["child", "source"]
    assert stream.child.cancelled()
    stream.close.assert_awaited_once_with()
    creates = [c for c in ws.send.await_args_list if json.loads(c.args[0])["type"] == "response.create"]
    assert len(creates) == int(exit_path.endswith("_during_end"))  # only the requested farewell
    call.on_end_call.assert_not_called()
