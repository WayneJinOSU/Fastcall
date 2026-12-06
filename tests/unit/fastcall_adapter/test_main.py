import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastcall_adapter.main import _handle_event_result


class EventResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_terminal_event_does_not_require_call_id(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock())

        await _handle_event_result(
            "CHANNEL_HANGUP_COMPLETE", {"ack": "duplicate"},
            dispatcher, media, set(), Mock(),
        )

        dispatcher.discard_context.assert_not_awaited()
        media.run_call.assert_not_called()

    async def test_terminal_event_discards_only_resolved_call(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock())

        await _handle_event_result(
            "CHANNEL_DESTROY", {"ack": "terminal_duplicate", "call_id": "call_1"},
            dispatcher, media, set(), Mock(),
        )

        dispatcher.discard_context.assert_awaited_once_with("call_1")
        media.run_call.assert_not_called()

    async def test_duplicate_answer_does_not_start_media(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock())

        await _handle_event_result(
            "CHANNEL_ANSWER", {"ack": "duplicate"},
            dispatcher, media, set(), Mock(),
        )

        dispatcher.discard_context.assert_not_awaited()
        media.run_call.assert_not_called()
    async def test_answer_records_call_and_starts_media(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock(return_value=asyncio.sleep(0)))
        gateway = SimpleNamespace(record_call=AsyncMock())
        tasks = set()

        await _handle_event_result(
            "CHANNEL_ANSWER", {"ack": "processed", "call_id": "call_1"},
            dispatcher, media, tasks, Mock(),
            gateway=gateway, channel_uuid="channel-1",
        )
        await asyncio.gather(*tasks)

        gateway.record_call.assert_awaited_once_with("channel-1", "call_1")
        media.run_call.assert_called_once_with("call_1")

    async def test_recording_failure_does_not_block_media(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock(return_value=asyncio.sleep(0)))
        gateway = SimpleNamespace(record_call=AsyncMock(side_effect=RuntimeError("failed")))
        tasks = set()

        await _handle_event_result(
            "CHANNEL_ANSWER", {"ack": "processed", "call_id": "call_1"},
            dispatcher, media, tasks, Mock(),
            gateway=gateway, channel_uuid="channel-1",
        )
        await asyncio.gather(*tasks)

        media.run_call.assert_called_once_with("call_1")


if __name__ == "__main__":
    unittest.main()
