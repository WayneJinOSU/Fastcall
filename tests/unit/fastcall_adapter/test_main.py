import asyncio
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastcall_adapter.main import (
    _event_occurred_at, _handle_event_result, _project_communication_fact,
)
from fastcall_adapter.application.telephony_events import FreeSwitchEventPump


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

    async def test_hangup_complete_keeps_dispatch_context_until_destroy(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock())

        await _handle_event_result(
            "CHANNEL_HANGUP_COMPLETE", {"ack": "processed", "call_id": "call_1"},
            dispatcher, media, set(), Mock(),
        )

        dispatcher.discard_context.assert_not_awaited()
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
            "CHANNEL_ANSWER", {
                "ack": "awaiting_media", "call_id": "call_1", "event_id": "event-1",
            },
            dispatcher, media, tasks, Mock(),
            gateway=gateway, channel_uuid="channel-1",
        )
        await asyncio.gather(*tasks)

        gateway.record_call.assert_awaited_once_with("channel-1", "call_1")
        media.run_call.assert_called_once_with(
            "call_1", claim_event_id="event-1"
        )

    async def test_recording_failure_does_not_block_media(self):
        dispatcher = SimpleNamespace(discard_context=AsyncMock())
        media = SimpleNamespace(run_call=Mock(return_value=asyncio.sleep(0)))
        gateway = SimpleNamespace(record_call=AsyncMock(side_effect=RuntimeError("failed")))
        tasks = set()

        await _handle_event_result(
            "CHANNEL_ANSWER", {
                "ack": "awaiting_media", "call_id": "call_1", "event_id": "event-1",
            },
            dispatcher, media, tasks, Mock(),
            gateway=gateway, channel_uuid="channel-1",
        )
        await asyncio.gather(*tasks)

        media.run_call.assert_called_once_with(
            "call_1", claim_event_id="event-1"
        )

    async def test_observed_terminal_duplicate_runs_fact_callback(self):
        event = SimpleNamespace(
            id="event-row-1", event_id="event-1", event_type="CHANNEL_DESTROY",
            occurred_at=datetime.datetime(2026, 1, 1),
            payload_json={
                "instance_id": "fs-1", "stream_epoch": "epoch-1", "channel_uuid": "channel-1",
                "origination_uuid": "origin-1", "call_id": "call-1", "event_sequence": 1,
                "raw_hangup_cause": None, "raw_sip_status": None, "source_timestamp": "1",
            },
        )
        uow = SimpleNamespace(
            telephony=SimpleNamespace(list_observed_for_owner=Mock(return_value=[(event, 1)])),
            close=Mock(),
        )
        callback = AsyncMock()
        with patch("fastcall_adapter.application.telephony_events.FreeSwitchEventService") as service:
            service.return_value.handle.return_value = {
                "ack": "terminal_duplicate", "event_id": "event-1",
            }
            pump = FreeSwitchEventPump(lambda: uow, "boot-1", on_processed=callback)
            result = await pump.run_once()
        callback.assert_awaited_once()
        self.assertEqual(result, [event.id])

    def test_event_occurred_at_uses_stable_freeswitch_timestamp(self):
        event = {"Event-Date-Timestamp": "1767225600123456"}
        expected = datetime.datetime.fromtimestamp(
            1767225600, datetime.timezone.utc
        ).replace(tzinfo=None) + datetime.timedelta(microseconds=123456)

        self.assertEqual(_event_occurred_at(event), expected)
        self.assertEqual(_event_occurred_at(event), expected)

    def test_projection_failure_does_not_escape_event_processing(self):
        uow = Mock()
        with patch("fastcall_adapter.main.CommunicationFactProjector") as projector:
            projector.return_value.execute.side_effect = RuntimeError("projection unavailable")
            _project_communication_fact(lambda: uow, "event-1")
        uow.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
