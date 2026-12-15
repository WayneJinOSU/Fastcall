import asyncio
import json
import queue
import tempfile
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from starlette.websockets import WebSocketDisconnect, WebSocketState

from collection_agents.bots.realtime.orchestrator import _finalize_realtime_call
from collection_agents.bots.standard.lifecycle import finalize_call
from collection_agents.transport.outbound_pcm_recorder import (
    OutboundPcmRecorder,
    create_outbound_pcm_recorder,
)
from collection_agents.transport.websocket_safe_send import (
    harden_pipecat_websocket_transport,
)


class FakeWebSocket:
    def __init__(self):
        self.client_state = WebSocketState.CONNECTED
        self.application_state = WebSocketState.CONNECTED
        self.send_bytes = AsyncMock()
        self.send_text = AsyncMock()


class OutboundPcmRecorderTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_pcm_is_written_in_order_and_text_is_excluded(self):
        payloads = [b"\x01\x00\x02\x00", b"\x03\x00\x04\x00"]
        websocket = FakeWebSocket()
        client = SimpleNamespace(_websocket=websocket, _closing=False)
        transport = SimpleNamespace(_client=client)

        with tempfile.TemporaryDirectory() as directory:
            recorder = OutboundPcmRecorder("call_test-1", directory)
            self.assertTrue(
                harden_pipecat_websocket_transport(transport, pcm_recorder=recorder)
            )

            await client.send('{"action":"answer"}')
            await client.send(payloads[0])
            await client.send(payloads[1])
            await recorder.close()

            with wave.open(str(recorder.path), "rb") as captured:
                self.assertEqual(captured.getframerate(), 8000)
                self.assertEqual(captured.getnchannels(), 1)
                self.assertEqual(captured.getsampwidth(), 2)
                self.assertEqual(captured.readframes(captured.getnframes()), b"".join(payloads))

            metadata = json.loads(recorder.metadata_path.read_text())
            self.assertEqual(metadata["status"], "complete")
            self.assertEqual(metadata["sent_message_count"], 2)
            self.assertEqual(metadata["recorded_message_count"], 2)
            self.assertEqual(metadata["sent_bytes"], 8)
            self.assertEqual(metadata["recorded_bytes"], 8)
            self.assertEqual(metadata["dropped_message_count"], 0)
            self.assertIsNotNone(metadata["first_message_at"])
            self.assertEqual(
                [message["sequence"] for message in metadata["messages"]],
                [1, 2],
            )
            self.assertTrue(all(message["recorded"] for message in metadata["messages"]))
            self.assertEqual(metadata["messages"][0]["monotonic_offset_seconds"], 0)
            self.assertGreaterEqual(
                metadata["messages"][1]["monotonic_offset_seconds"], 0
            )

    async def test_failed_and_disconnected_pcm_sends_are_not_recorded(self):
        websocket = FakeWebSocket()
        websocket.send_bytes.side_effect = WebSocketDisconnect()
        client = SimpleNamespace(_websocket=websocket, _closing=False)
        transport = SimpleNamespace(_client=client)
        recorder = Mock()
        harden_pipecat_websocket_transport(transport, pcm_recorder=recorder)

        await client.send(b"failed")
        await client.send(b"skipped")

        self.assertEqual([call.args[0] for call in recorder.mark_failed.call_args_list], [b"failed"])
        self.assertEqual([call.args[0] for call in recorder.mark_skipped.call_args_list], [b"skipped"])
        recorder.record.assert_not_called()

    async def test_send_gaps_are_in_the_timeline_and_mark_capture_degraded(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = OutboundPcmRecorder("call-send-gap", directory)
            recorder.record(b"written")
            recorder.mark_failed(b"failed")
            recorder.mark_skipped(b"skipped")
            await recorder.close()
            metadata = json.loads(recorder.metadata_path.read_text())
            self.assertEqual(metadata["status"], "degraded")
            self.assertEqual(metadata["message_attempt_count"], 3)
            self.assertEqual(
                [message["status"] for message in metadata["messages"]],
                ["recorded", "failed", "skipped"],
            )

    async def test_capture_is_opt_in(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(create_outbound_pcm_recorder("call-1"))

    async def test_sessions_of_the_same_call_do_not_share_files(self):
        with tempfile.TemporaryDirectory() as directory:
            first = OutboundPcmRecorder("call-retry", directory)
            second = OutboundPcmRecorder("call-retry", directory)
            self.assertNotEqual(first.path, second.path)
            first.record(b"\x01\x00")
            second.record(b"\x02\x00")
            await first.close()
            await second.close()
            with wave.open(str(first.path), "rb") as captured:
                self.assertEqual(captured.readframes(1), b"\x01\x00")
            with wave.open(str(second.path), "rb") as captured:
                self.assertEqual(captured.readframes(1), b"\x02\x00")

    async def test_queue_overflow_is_counted_without_blocking_the_sender(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = OutboundPcmRecorder("call-full", directory)
            with patch.object(recorder._queue, "put_nowait", side_effect=queue.Full):
                recorder.record(b"not-written")
            await recorder.close()
            metadata = json.loads(recorder.metadata_path.read_text())
            self.assertEqual(metadata["status"], "degraded")
            self.assertEqual(metadata["dropped_message_count"], 1)
            self.assertFalse(metadata["messages"][0]["recorded"])

    async def test_write_failure_marks_capture_degraded(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = OutboundPcmRecorder("call-write-error", directory)
            with patch.object(recorder._wave, "writeframes", side_effect=OSError("disk")):
                recorder.record(b"not-written")
                await recorder.close()
            metadata = json.loads(recorder.metadata_path.read_text())
            self.assertEqual(metadata["status"], "degraded")
            self.assertEqual(metadata["write_error_count"], 1)
            self.assertEqual(metadata["dropped_message_count"], 1)

    async def test_close_timeout_does_not_hold_call_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = OutboundPcmRecorder("call-slow-close", directory)
            release = threading.Event()
            original_join = recorder._thread.join

            def blocked_join():
                release.wait(1)
                original_join()

            with patch.object(recorder._thread, "join", side_effect=blocked_join):
                with patch(
                    "collection_agents.transport.outbound_pcm_recorder.CLOSE_TIMEOUT_SECONDS",
                    0.01,
                ):
                    await recorder.close()
            self.assertTrue(recorder.close_timed_out)
            release.set()
            for _ in range(100):
                if recorder.metadata_path.exists():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(recorder.metadata_path.exists())

    async def test_standard_finalization_closes_capture(self):
        recorder = SimpleNamespace(close=AsyncMock())
        session_context = {
            "websocket_client": None,
            "outbound_pcm_recorder": recorder,
        }
        with patch(
            "collection_agents.bots.standard.lifecycle.send_hangup_signal",
            AsyncMock(),
        ), patch(
            "collection_agents.bots.standard.lifecycle.persist_call_artifacts",
            AsyncMock(),
        ):
            await finalize_call({}, {}, session_context, None, None, None)

        recorder.close.assert_awaited_once_with()

    async def test_realtime_finalization_closes_capture(self):
        recorder = SimpleNamespace(close=AsyncMock())
        session_context = {
            "websocket_client": None,
            "outbound_pcm_recorder": recorder,
        }
        with patch(
            "collection_agents.bots.realtime.orchestrator.send_hangup_signal",
            AsyncMock(),
        ), patch(
            "collection_agents.bots.realtime.orchestrator.persist_call_artifacts",
            AsyncMock(),
        ):
            await _finalize_realtime_call({}, {}, session_context, None, None, None)

        recorder.close.assert_awaited_once_with()


if __name__ == "__main__":
    unittest.main()
