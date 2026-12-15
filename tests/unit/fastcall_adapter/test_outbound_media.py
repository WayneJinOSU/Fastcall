import asyncio
import json
import unittest
from types import SimpleNamespace

from websockets.exceptions import (
    ConnectionClosedError,
    ConnectionClosedOK,
)
from unittest.mock import AsyncMock, Mock, patch

from collection_agents.session_lifecycle import SessionFastAPIWebsocketTransport, SessionLifecycle
from fastcall_adapter.application.cells import CellRegistrationError
from fastcall_adapter.application.media import AdapterMediaRuntime, _PendingMedia
from fastcall_adapter.application.media_bridge import (
    MAX_AUDIO_FRAMES,
    PCM_FRAME_BYTES,
    AgentReadyTimeout,
    MediaBackpressureOverflow,
    MediaBridge,
    PCMFrameReassembler,
)


class FakeAgentSocket:
    def __init__(self):
        self.sent = []
        self.incoming = asyncio.Queue()

    async def send(self, value):
        self.sent.append(value)

    async def recv(self):
        value = await self.incoming.get()
        if isinstance(value, Exception):
            raise value
        return value


class FakeFreeSwitchSocket:
    def __init__(self):
        self.text = []
        self.binary = []

    async def send_text(self, value):
        self.text.append(value)

    async def send_bytes(self, value):
        self.binary.append(value)

    async def receive(self):
        return await asyncio.Event().wait()


class MediaTests(unittest.TestCase):
    def test_pipeline_disconnect_keeps_fastcall_websocket_open(self):
        async def scenario():
            websocket = Mock()
            websocket.close = AsyncMock()
            transport = SessionFastAPIWebsocketTransport(websocket, Mock())
            await transport._client.disconnect()
            self.assertTrue(transport._client.is_closing)
            websocket.close.assert_not_awaited()

        asyncio.run(scenario())

    def test_session_ack_ignores_binary_audio(self):
        async def scenario():
            websocket = Mock()
            websocket.send_json = AsyncMock()
            websocket.receive = AsyncMock(side_effect=[
                {"type": "websocket.receive", "bytes": b"\x00" * 320},
                {"type": "websocket.receive", "text": json.dumps({
                    "event": "ack", "event_id": "agent:call_1:1:completed"
                })},
            ])
            lifecycle = SessionLifecycle(websocket, "call_1", 1, "sha256:test")
            await lifecycle.completed()
            self.assertEqual(lifecycle.state, "completed")

        asyncio.run(scenario())

    def test_reassembler_does_not_depend_on_message_boundaries(self):
        reassembler = PCMFrameReassembler()
        frame = bytes(range(256)) + bytes(range(64))
        self.assertEqual(reassembler.feed(frame[:1]), [])
        self.assertEqual(reassembler.feed(frame[1:319]), [])
        self.assertEqual(reassembler.feed(frame[319:] + b"x"), [frame])
        self.assertEqual(reassembler.buffer, b"x")

    def test_pre_ready_audio_is_bounded_and_flushed_after_answer(self):
        async def scenario():
            agent = FakeAgentSocket()
            bridge = MediaBridge(FakeFreeSwitchSocket(), agent, "call_1")
            reassembler = PCMFrameReassembler()
            for index in range(MAX_AUDIO_FRAMES + 1):
                await bridge.accept_caller_bytes(bytes([index]) * 320, reassembler)
            self.assertEqual(len(bridge.pre_ready_frames), MAX_AUDIO_FRAMES)
            self.assertEqual(bridge.dropped_caller_frames, 1)
            self.assertEqual(agent.sent, [])
            await bridge.mark_ready()
            answer = json.loads(agent.sent[0])
            self.assertEqual(answer["action"], "answer")
            self.assertEqual(bridge.caller_frames.qsize(), MAX_AUDIO_FRAMES)
            self.assertEqual(bridge.caller_frames.get_nowait()[0], 1)

        asyncio.run(scenario())

    def test_agent_output_overflow_drops_oldest_frame_without_blocking(self):
        async def scenario():
            bridge = MediaBridge(FakeFreeSwitchSocket(), FakeAgentSocket(), "call_1")
            await bridge.accept_agent_bytes(b"a" * 160)
            await bridge.accept_agent_bytes(b"b" * 160)
            self.assertEqual(bridge.agent_frames.get_nowait(), b"a" * 160 + b"b" * 160)
            await bridge.accept_agent_bytes(b"x" * (MAX_AUDIO_FRAMES * PCM_FRAME_BYTES))
            await bridge.accept_agent_bytes(b"y" * PCM_FRAME_BYTES)
            self.assertEqual(bridge.agent_frames.qsize(), MAX_AUDIO_FRAMES)
            self.assertEqual(bridge.dropped_agent_frames, 1)
            self.assertEqual(bridge.agent_frames.get_nowait(), b"x" * PCM_FRAME_BYTES)

        asyncio.run(scenario())

    def test_agent_output_burst_does_not_wait_for_consumer(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1")
            await bridge.accept_agent_bytes(b"x" * (MAX_AUDIO_FRAMES * PCM_FRAME_BYTES))
            sender = asyncio.create_task(bridge._freeswitch_send())
            await asyncio.wait_for(
                bridge.accept_agent_bytes(b"y" * PCM_FRAME_BYTES), timeout=0.1,
            )
            for _ in range(10):
                if fs.binary:
                    break
                await asyncio.sleep(0)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            self.assertLessEqual(bridge.agent_frames.qsize(), MAX_AUDIO_FRAMES)
            self.assertEqual(bridge.dropped_agent_frames, 1)
            self.assertGreater(len(fs.binary), 0)

        asyncio.run(scenario())

    def test_backpressure_watchdog_fails_when_send_is_stuck(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            async def send_bytes(data):
                await asyncio.Event().wait()
            fs.send_bytes = send_bytes
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1", backpressure_timeout_sec=0.05)
            await bridge.accept_agent_bytes(b"x" * (MAX_AUDIO_FRAMES * PCM_FRAME_BYTES))

            async def produce():
                while True:
                    if not bridge.agent_frames.full():
                        bridge.agent_frames.put_nowait(b"y" * PCM_FRAME_BYTES)
                    await asyncio.sleep(0.005)

            producer = asyncio.create_task(produce())
            with self.assertRaises(MediaBackpressureOverflow):
                await asyncio.wait_for(bridge.run(), timeout=0.2)
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            self.assertTrue(bridge.finished.is_set())

        asyncio.run(scenario())

    def test_backpressure_watchdog_allows_continuous_output_progress(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            async def send_bytes(data):
                await asyncio.sleep(0.005)
            fs.send_bytes = send_bytes
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1", backpressure_timeout_sec=0.02)
            await bridge.accept_agent_bytes(b"x" * (MAX_AUDIO_FRAMES * PCM_FRAME_BYTES))

            async def produce():
                while True:
                    if not bridge.agent_frames.full():
                        bridge.agent_frames.put_nowait(b"y" * PCM_FRAME_BYTES)
                    await asyncio.sleep(0.005)

            task = asyncio.create_task(bridge.run())
            producer = asyncio.create_task(produce())
            await asyncio.sleep(0.1)
            self.assertFalse(task.done())
            self.assertGreater(bridge.last_output_at, 0)
            task.cancel()
            producer.cancel()
            await asyncio.gather(task, producer, return_exceptions=True)

        asyncio.run(scenario())

    def test_freeswitch_write_failure_is_idempotent_after_hangup(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            fs.send_bytes = AsyncMock(side_effect=RuntimeError("disconnected"))
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1")
            bridge.hangup_requested = True
            await bridge.accept_agent_bytes(b"a" * 320)
            await bridge._freeswitch_send()

        asyncio.run(scenario())

    def test_agent_output_is_forwarded_without_second_pacing_clock(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            sent = asyncio.Event()

            async def send_bytes(data):
                fs.binary.append(data)
                if len(fs.binary) == 2:
                    sent.set()

            fs.send_bytes = send_bytes
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1")
            with patch(
                "fastcall_adapter.application.media_bridge.asyncio.sleep",
                new_callable=AsyncMock,
            ) as sleep:
                task = asyncio.create_task(bridge._freeswitch_send())
                await bridge.accept_agent_bytes(b"a" * 640)
                await asyncio.wait_for(sent.wait(), timeout=1)
                sleep.assert_not_awaited()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            header = json.loads(fs.text[0])
            self.assertEqual(header, {"type": "rawAudio", "data": {"sampleRate": 8000}})
            self.assertEqual(fs.binary, [b"a" * 320, b"a" * 320])

        asyncio.run(scenario())

    def test_ready_before_freeswitch_connection_flushes_bridge_on_attach(self):
        async def scenario():
            agent = FakeAgentSocket()
            runtime = AdapterMediaRuntime(None, None, None, "ws://unused", "token")
            pending = _PendingMedia(1, agent, ready_received=True)
            future = asyncio.get_running_loop().create_future()
            runtime._pending["call_1"] = pending
            runtime._ready_futures["call_1"] = future
            attach = asyncio.create_task(runtime.attach_freeswitch("call_1", FakeFreeSwitchSocket()))
            await asyncio.sleep(0)
            bridge = pending.bridge
            self.assertTrue(bridge.ready.is_set())
            self.assertEqual(json.loads(agent.sent[0])["action"], "answer")
            bridge.finished.set()
            await attach

        asyncio.run(scenario())

    def test_agent_hangup_keeps_receiving_until_session_completed(self):
        async def scenario():
            agent = FakeAgentSocket()
            on_hangup = AsyncMock()
            on_agent_event = AsyncMock()
            bridge = MediaBridge(
                FakeFreeSwitchSocket(), agent, "call_1",
                on_hangup=on_hangup, on_agent_event=on_agent_event,
            )
            receive = asyncio.create_task(bridge._agent_receive())
            await agent.incoming.put(json.dumps({"action": "hangup", "data": {"code": 480}}))
            await asyncio.sleep(0.01)
            self.assertFalse(receive.done())
            on_hangup.assert_awaited_once_with(480)
            await agent.incoming.put(b"x" * (MAX_AUDIO_FRAMES * PCM_FRAME_BYTES * 2))
            await agent.incoming.put(json.dumps({"event": "session.completed"}))
            await receive
            self.assertEqual(bridge.agent_frames.qsize(), 0)
            self.assertTrue(bridge.hangup_requested)
            self.assertTrue(bridge._agent_completed.is_set())

        asyncio.run(scenario())

    def test_large_audio_burst_does_not_delay_hangup_or_completion(self):
        async def scenario():
            agent = FakeAgentSocket()
            on_hangup = AsyncMock()
            bridge = MediaBridge(
                FakeFreeSwitchSocket(), agent, "call_1",
                on_hangup=on_hangup, on_agent_event=AsyncMock(),
            )
            frame_count = 35 * 50
            await agent.incoming.put(b"x" * (frame_count * PCM_FRAME_BYTES))
            await agent.incoming.put(json.dumps({"action": "hangup", "data": {"code": 480}}))
            await agent.incoming.put(json.dumps({"event": "session.completed"}))
            await asyncio.wait_for(bridge._agent_receive(), timeout=0.5)
            on_hangup.assert_awaited_once_with(480)
            self.assertEqual(bridge.agent_frames.qsize(), MAX_AUDIO_FRAMES)
            self.assertEqual(
                bridge.dropped_agent_frames, frame_count - MAX_AUDIO_FRAMES
            )
            self.assertTrue(bridge._agent_completed.is_set())

        asyncio.run(scenario())

    def test_agent_send_close_does_not_beat_queued_session_completed(self):
        async def scenario():
            agent = FakeAgentSocket()
            send_attempted = asyncio.Event()

            async def send(value):
                if isinstance(value, bytes):
                    send_attempted.set()
                    raise ConnectionClosedError(None, None, None)
                await agent.send(value)

            agent.send = send
            on_agent_event = AsyncMock()
            bridge = MediaBridge(
                FakeFreeSwitchSocket(), agent, "call_1", on_agent_event=on_agent_event,
            )
            bridge.ready.set()
            await bridge.caller_frames.put(b"x" * PCM_FRAME_BYTES)
            run_task = asyncio.create_task(bridge.run())
            await asyncio.wait_for(send_attempted.wait(), timeout=1)
            await asyncio.sleep(0)
            self.assertFalse(run_task.done())
            await agent.incoming.put(json.dumps({"event": "session.completed"}))
            await asyncio.wait_for(run_task, timeout=2)
            self.assertTrue(bridge._agent_completed.is_set())
            on_agent_event.assert_awaited_once()

        asyncio.run(scenario())

    def test_agent_hangup_allows_close_without_session_completed(self):
        async def scenario():
            agent = FakeAgentSocket()
            on_hangup = AsyncMock()
            bridge = MediaBridge(
                FakeFreeSwitchSocket(), agent, "call_1", on_hangup=on_hangup,
            )
            await agent.incoming.put(json.dumps({"action": "hangup", "data": {"code": 480}}))
            await agent.incoming.put(ConnectionClosedOK(None, None))
            await asyncio.wait_for(bridge.run(), timeout=1)
            on_hangup.assert_awaited_once_with(480)

        asyncio.run(scenario())

    def test_active_agent_close_ok_is_still_a_provider_failure(self):
        async def scenario():
            agent = FakeAgentSocket()
            bridge = MediaBridge(FakeFreeSwitchSocket(), agent, "call_1")
            await agent.incoming.put(ConnectionClosedOK(None, None))
            with self.assertRaises(ConnectionClosedOK):
                await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_freeswitch_disconnect_wins_over_output_close(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            fs.receive = AsyncMock(return_value={
                "type": "websocket.disconnect", "code": 1000, "reason": "normal",
            })
            fs.send_bytes = AsyncMock(side_effect=RuntimeError("disconnected"))
            agent = FakeAgentSocket()
            bridge = MediaBridge(fs, agent, "call_1")
            bridge.ready.set()
            await bridge.agent_frames.put(b"x" * PCM_FRAME_BYTES)
            await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_completed_ack_close_still_hangs_up_channel(self):
        async def scenario():
            agent = FakeAgentSocket()
            agent.send = AsyncMock(
                side_effect=ConnectionClosedOK(None, None)
            )
            gateway = SimpleNamespace(kill_channel=AsyncMock())
            call = SimpleNamespace(status="talking", freeswitch_uuid="channel-1")
            uow = SimpleNamespace(
                calls=SimpleNamespace(get=Mock(return_value=call)), close=Mock(),
            )
            runtime = AdapterMediaRuntime(
                Mock(return_value=uow), Mock(), gateway, "ws://unused", "token"
            )
            runtime._pending["call_1"] = _PendingMedia(1, agent)
            event = {
                "event": "session.completed", "event_id": "event-completed",
                "claim_generation": 1, "agent_version": "agent-test",
                "occurred_at": "2026-12-15T00:00:00Z", "detail": {},
            }
            with patch(
                "fastcall_adapter.application.media.AgentSessionUseCase"
            ) as session_use_case:
                session_use_case.return_value.handle.return_value = {"ack": "processed"}
                self.assertTrue(await runtime._agent_event("call_1", event))
            gateway.kill_channel.assert_awaited_once_with("channel-1", "480")

        asyncio.run(scenario())

    def test_freeswitch_send_failure_is_not_left_waiting_without_disconnect(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            fs.send_bytes = AsyncMock(side_effect=RuntimeError("write failed"))
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1")
            await bridge.agent_frames.put(b"x" * PCM_FRAME_BYTES)
            with patch(
                "fastcall_adapter.application.media_bridge.SEND_CLOSE_GRACE_SEC", 0.01
            ):
                with self.assertRaisesRegex(RuntimeError, "write failed"):
                    await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_normal_receive_does_not_hide_watchdog_failure(self):
        async def scenario():
            bridge = MediaBridge(FakeFreeSwitchSocket(), FakeAgentSocket(), "call_1")
            with patch.object(
                bridge, "_agent_receive", new_callable=AsyncMock
            ), patch.object(
                bridge, "_ready_watchdog", new_callable=AsyncMock,
                side_effect=AgentReadyTimeout("not ready"),
            ):
                with self.assertRaises(AgentReadyTimeout):
                    await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_watchdog_failure_during_sender_grace_is_not_hidden(self):
        async def scenario():
            agent = FakeAgentSocket()
            agent.send = AsyncMock(
                side_effect=ConnectionClosedError(None, None, None)
            )
            bridge = MediaBridge(FakeFreeSwitchSocket(), agent, "call_1")

            async def fail_ready():
                await asyncio.sleep(0.01)
                raise AgentReadyTimeout("not ready")

            bridge._ready_watchdog = fail_ready
            await bridge.caller_frames.put(b"x" * PCM_FRAME_BYTES)
            with self.assertRaises(AgentReadyTimeout):
                await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_watchdog_after_normal_receive_during_sender_grace_is_not_hidden(self):
        async def scenario():
            agent = FakeAgentSocket()
            agent.send = AsyncMock(
                side_effect=ConnectionClosedError(None, None, None)
            )
            bridge = MediaBridge(FakeFreeSwitchSocket(), agent, "call_1")

            async def finish_freeswitch():
                await asyncio.sleep(0.01)

            async def fail_ready():
                await asyncio.sleep(0.02)
                raise AgentReadyTimeout("not ready")

            bridge._freeswitch_receive = finish_freeswitch
            bridge._ready_watchdog = fail_ready
            await bridge.caller_frames.put(b"x" * PCM_FRAME_BYTES)
            with self.assertRaises(AgentReadyTimeout):
                await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_watchdog_after_simultaneous_sender_and_receive_is_not_hidden(self):
        async def scenario():
            agent = FakeAgentSocket()
            agent.send = AsyncMock(
                side_effect=ConnectionClosedError(None, None, None)
            )
            fs = FakeFreeSwitchSocket()
            fs.receive = AsyncMock(return_value={"type": "websocket.disconnect"})
            bridge = MediaBridge(fs, agent, "call_1")

            async def fail_ready():
                await asyncio.sleep(0.02)
                raise AgentReadyTimeout("not ready")

            bridge._ready_watchdog = fail_ready
            await bridge.caller_frames.put(b"x" * PCM_FRAME_BYTES)
            with self.assertRaises(AgentReadyTimeout):
                await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_normal_receive_does_not_hide_unrelated_freeswitch_write_error(self):
        async def scenario():
            fs = FakeFreeSwitchSocket()
            fs.receive = AsyncMock(return_value={"type": "websocket.disconnect"})
            fs.send_bytes = AsyncMock(side_effect=RuntimeError("write failed"))
            bridge = MediaBridge(fs, FakeAgentSocket(), "call_1")
            await bridge.agent_frames.put(b"x" * PCM_FRAME_BYTES)
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                await asyncio.wait_for(bridge.run(), timeout=1)

        asyncio.run(scenario())

    def test_terminal_duplicate_still_acknowledges_without_hanging_up(self):
        async def scenario():
            agent = FakeAgentSocket()
            gateway = SimpleNamespace(kill_channel=AsyncMock())
            runtime = AdapterMediaRuntime(
                Mock(), Mock(), gateway, "ws://unused", "token"
            )
            runtime._pending["call_1"] = _PendingMedia(1, agent)
            event = {
                "event": "session.completed", "event_id": "event-completed",
                "claim_generation": 1, "agent_version": "agent-test",
                "occurred_at": "2026-12-15T00:00:00Z", "detail": {},
            }
            with patch(
                "fastcall_adapter.application.media.AgentSessionUseCase"
            ) as session_use_case:
                session_use_case.return_value.handle.return_value = {
                    "ack": "terminal_duplicate"
                }
                await runtime._agent_event("call_1", event)
            self.assertEqual(json.loads(agent.sent[0]), {
                "event": "ack", "event_id": "event-completed",
            })
            gateway.kill_channel.assert_not_awaited()

        asyncio.run(scenario())

    def test_completed_hangup_bounds_blocked_ack(self):
        async def scenario():
            agent = FakeAgentSocket()

            async def blocked_send(value):
                await asyncio.Event().wait()

            agent.send = AsyncMock(side_effect=blocked_send)
            hangup_finished = asyncio.Event()
            gateway = SimpleNamespace(kill_channel=AsyncMock(
                side_effect=lambda *args: hangup_finished.set()
            ))
            call = SimpleNamespace(status="talking", freeswitch_uuid="channel-1")
            uow = SimpleNamespace(
                calls=SimpleNamespace(get=Mock(return_value=call)), close=Mock(),
            )
            runtime = AdapterMediaRuntime(
                Mock(return_value=uow), Mock(), gateway, "ws://unused", "token"
            )
            runtime._pending["call_1"] = _PendingMedia(1, agent)
            event = {
                "event": "session.completed", "event_id": "event-completed",
                "claim_generation": 1, "agent_version": "agent-test",
                "occurred_at": "2026-12-15T00:00:00Z", "detail": {},
            }
            with patch(
                "fastcall_adapter.application.media.AgentSessionUseCase"
            ) as session_use_case, patch(
                "fastcall_adapter.application.media.AGENT_ACK_TIMEOUT_SEC", 0.01
            ):
                session_use_case.return_value.handle.return_value = {"ack": "processed"}
                self.assertTrue(await runtime._agent_event("call_1", event))
            self.assertTrue(hangup_finished.is_set())
            gateway.kill_channel.assert_awaited_once_with("channel-1", "480")

        asyncio.run(scenario())

    def test_ready_watchdog_does_not_finish_media_after_ready(self):
        async def scenario():
            bridge = MediaBridge(FakeFreeSwitchSocket(), FakeAgentSocket(), "call_1")
            await bridge.mark_ready()
            watchdog = asyncio.create_task(bridge._ready_watchdog())
            await asyncio.sleep(0.01)
            self.assertFalse(watchdog.done())
            bridge.finished.set()
            await watchdog

        asyncio.run(scenario())

    def test_ready_watchdog_times_out(self):
        async def scenario():
            bridge = MediaBridge(
                FakeFreeSwitchSocket(), FakeAgentSocket(), "call_1", ready_timeout_sec=0.01
            )
            with self.assertRaises(AgentReadyTimeout):
                await bridge._ready_watchdog()

        asyncio.run(scenario())

    def test_normal_media_completion_does_not_fail_call_when_terminal_is_delayed(self):
        async def scenario():
            call = SimpleNamespace(status="talking", freeswitch_uuid="channel-1")
            uow = SimpleNamespace(
                calls=SimpleNamespace(get=Mock(return_value=call)), close=Mock(),
            )
            gateway = SimpleNamespace(start_media=AsyncMock(), stop_media=AsyncMock())
            runtime = AdapterMediaRuntime(
                Mock(return_value=uow), Mock(), gateway, "ws://agent/ws-v2", "token"
            )
            agent = FakeAgentSocket()
            agent.recv = AsyncMock(return_value="{}")
            agent.close = AsyncMock()
            runtime._agent_event = AsyncMock()
            runtime._wait_for_terminal = AsyncMock(return_value=False)
            runtime._fail_call = AsyncMock()

            async def start_media(*args):
                asyncio.create_task(runtime.attach_freeswitch("call_1", FakeFreeSwitchSocket()))
                await asyncio.sleep(0)

            async def bridge_run(bridge):
                bridge.finished.set()

            gateway.start_media.side_effect = start_media
            with patch(
                "fastcall_adapter.application.media.AgentSessionUseCase"
            ) as session_use_case, patch(
                "fastcall_adapter.application.media.websockets.connect",
                new_callable=AsyncMock, return_value=agent,
            ), patch.object(MediaBridge, "run", bridge_run):
                session_use_case.return_value.claim.return_value = {
                    "claim_generation": 1, "start_payload": {},
                }
                await runtime.run_call("call_1")

            runtime._wait_for_terminal.assert_awaited_once_with("call_1")
            runtime._fail_call.assert_not_awaited()
            gateway.stop_media.assert_awaited_once_with("channel-1")
            agent.close.assert_awaited_once()

        asyncio.run(scenario())

    def test_media_completion_waits_for_delayed_terminal_event(self):
        async def scenario():
            runtime = object.__new__(AdapterMediaRuntime)
            statuses = iter(("talking", "succeeded"))
            uows = []

            def uow_factory():
                uow = SimpleNamespace(
                    calls=SimpleNamespace(get=Mock(
                        side_effect=lambda call_id: SimpleNamespace(status=next(statuses))
                    )),
                    close=Mock(),
                )
                uows.append(uow)
                return uow

            runtime.uow_factory = uow_factory
            with patch("fastcall_adapter.application.media.asyncio.sleep", new_callable=AsyncMock):
                self.assertTrue(await runtime._wait_for_terminal("call_1"))
            self.assertEqual(len(uows), 2)
            self.assertTrue(all(uow.close.called for uow in uows))

        asyncio.run(scenario())

    def test_media_completion_times_out_while_call_is_active(self):
        async def scenario():
            runtime = object.__new__(AdapterMediaRuntime)
            uow = SimpleNamespace(
                calls=SimpleNamespace(get=Mock(return_value=SimpleNamespace(status="talking"))),
                close=Mock(),
            )
            runtime.uow_factory = Mock(return_value=uow)
            self.assertFalse(await runtime._wait_for_terminal("call_1", timeout_seconds=0))
            uow.close.assert_called_once()

        asyncio.run(scenario())

    def test_stale_registration_stops_media_hangup_before_esl(self):
        async def scenario():
            runtime = object.__new__(AdapterMediaRuntime)
            runtime.cell_registration = SimpleNamespace(
                assert_current=AsyncMock(side_effect=CellRegistrationError("stale"))
            )
            runtime.uow_factory = Mock()
            runtime.gateway = Mock()
            with self.assertRaises(CellRegistrationError):
                await runtime._hangup("call_1", "NORMAL_CLEARING")
            runtime.uow_factory.assert_not_called()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
