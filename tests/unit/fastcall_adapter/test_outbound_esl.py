import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastcall_adapter.infrastructure.gateways.esl import ESLError, ESLConnection, FreeSwitchESL


class FakeCommands:
    def __init__(self):
        self.calls = []

    async def command(self, value):
        self.calls.append(value)
        return {"Reply-Text": "+OK Job-UUID: job-1"}


class FreeSwitchESLTests(unittest.TestCase):
    def test_removed_loopback_mode_is_rejected(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/media",
            dial_mode="loopback",
        )
        commands = FakeCommands()
        gateway.commands = commands
        with self.assertRaisesRegex(ESLError, "Unsupported FreeSWITCH dial mode"):
            asyncio.run(gateway.originate("call_1", "origin_1", "+12025550101", "task_1", "contact_1"))
        self.assertEqual(commands.calls, [])

    def test_record_call_writes_wav_to_freeswitch_log_volume(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/media"
        )
        commands = FakeCommands()
        gateway.commands = commands
        channel_uuid = "origin_4c7e95e8c60c43b39546c53fca029004"

        path = asyncio.run(gateway.record_call(channel_uuid, "call_1"))

        self.assertEqual(path, "/var/log/freeswitch/fastcall-call_1.wav")
        self.assertEqual(
            commands.calls,
            [f"api uuid_record {channel_uuid} start {path}"],
        )

    def test_media_uses_bearer_header_without_url_token(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier",
            "ws://adapter/internal/media?token=legacy-secret", dial_mode="loopback",
            media_token="media-secret",
        )
        commands = FakeCommands()
        gateway.commands = commands
        asyncio.run(gateway.start_media("channel-1", "call-1", 1))
        self.assertEqual(len(commands.calls), 3)
        self.assertIn(
            'STREAM_EXTRA_HEADERS {"Authorization":"Bearer media-secret"}',
            commands.calls[0],
        )
        self.assertEqual(
            "api uuid_preprocess channel-1 r_echo_cancel=1600",
            commands.calls[1],
        )
        self.assertIn("/internal/media/call-1 ", commands.calls[2])
        self.assertNotIn("token=", commands.calls[2])

    def test_media_echo_cancellation_can_be_disabled(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/internal/media",
            media_token="media-secret", echo_cancel_tail_samples=0,
        )
        commands = FakeCommands()
        gateway.commands = commands

        asyncio.run(gateway.start_media("channel-1", "call-1", 1))

        self.assertEqual(len(commands.calls), 2)
        self.assertNotIn("uuid_preprocess", commands.calls[0])
        self.assertNotIn("uuid_preprocess", commands.calls[1])

    def test_media_fails_when_echo_cancellation_cannot_start(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/internal/media",
            media_token="media-secret",
        )
        commands = FakeCommands()

        async def command(value):
            commands.calls.append(value)
            if "uuid_preprocess" in value:
                return {"Reply-Text": "-ERR unsupported"}
            return {"Reply-Text": "+OK"}

        commands.command = command
        gateway.commands = commands

        with self.assertRaisesRegex(ESLError, "Unable to enable FreeSWITCH echo cancellation"):
            asyncio.run(gateway.start_media("channel-1", "call-1", 1))
        self.assertEqual(len(commands.calls), 2)
        self.assertNotIn("uuid_audio_stream", commands.calls[-1])

    def test_api_response_body_is_normalized(self):
        connection = ESLConnection("localhost", 8021, "secret")
        connection.writer = Mock()
        connection.writer.drain = AsyncMock()
        connection.read_message = AsyncMock(return_value={"_body": "true"})
        response = asyncio.run(connection.command("api uuid_exists channel-1"))
        self.assertEqual(response["Reply-Text"], "true")

    def test_channel_exists_rejects_unknown_esl_response(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "carrier", "ws://adapter/media")
        gateway.commands.command = AsyncMock(return_value={"Reply-Text": "-ERR Operation Failed"})
        with self.assertRaisesRegex(ESLError, "verify FreeSWITCH channel state"):
            asyncio.run(gateway.channel_exists("channel-1"))

    def test_stop_media_is_idempotent_when_channel_has_ended(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "carrier", "ws://adapter/media")
        gateway.commands.command = AsyncMock(return_value={"Reply-Text": "-ERR Operation Failed"})
        gateway.channel_exists = AsyncMock(return_value=False)
        asyncio.run(gateway.stop_media("ended-channel"))
        gateway.channel_exists.assert_awaited_once_with("ended-channel")

    def test_event_plain_body_headers_are_parsed(self):
        connection = ESLConnection("localhost", 8021, "secret")
        body = "Event-Name: CHANNEL_ANSWER\nUnique-ID: origin-1\n"
        lines = [
            b"Content-Type: text/event-plain\r\n",
            f"Content-Length: {len(body.encode())}\r\n".encode(),
            b"\r\n",
        ]
        connection.reader = Mock()
        connection.reader.readline = AsyncMock(side_effect=lines)
        connection.reader.readexactly = AsyncMock(return_value=body.encode())
        message = asyncio.run(connection.read_message())
        self.assertEqual(message["Event-Name"], "CHANNEL_ANSWER")
        self.assertEqual(message["Unique-ID"], "origin-1")

    def test_command_timeout_resets_connection_before_retry(self):
        async def scenario():
            connection = ESLConnection("localhost", 8021, "secret", command_timeout=0.01)
            writer = Mock()
            writer.drain = AsyncMock()
            writer.wait_closed = AsyncMock()
            connection.writer = writer

            async def never_respond():
                await asyncio.Event().wait()

            connection.read_message = AsyncMock(side_effect=never_respond)
            with self.assertRaises(asyncio.TimeoutError):
                await connection.command("api status")
            writer.close.assert_called_once()
            self.assertIsNone(connection.writer)

            connection.writer = None
            connection.read_message = AsyncMock(return_value={"Reply-Text": "+OK"})

            async def reconnect():
                connection.writer = writer

            connection.connect = AsyncMock(side_effect=reconnect)
            response = await connection.command("api status")
            self.assertEqual(response["Reply-Text"], "+OK")
            connection.connect.assert_awaited_once()

        asyncio.run(scenario())

    def test_protocol_failure_also_resets_connection(self):
        async def scenario():
            connection = ESLConnection("localhost", 8021, "secret")
            writer = Mock()
            writer.drain = AsyncMock()
            writer.wait_closed = AsyncMock()
            connection.writer = writer
            connection.read_message = AsyncMock(side_effect=ESLError("connection closed"))
            with self.assertRaises(ESLError):
                await connection.command("api status")
            writer.close.assert_called_once()
            self.assertIsNone(connection.writer)

        asyncio.run(scenario())

    def test_event_listener_closes_connection_when_cancelled(self):
        async def scenario():
            events = ESLConnection("localhost", 8021, "secret")
            events.connect = AsyncMock()
            events.command = AsyncMock()
            events.close = AsyncMock()
            reading = asyncio.Event()

            async def wait_for_event():
                reading.set()
                await asyncio.Event().wait()

            events.read_message = AsyncMock(side_effect=wait_for_event)
            with patch(
                "fastcall_adapter.infrastructure.gateways.esl.ESLConnection",
                return_value=events,
            ):
                gateway = FreeSwitchESL("localhost", 8021, "secret", "carrier", "ws://adapter/media")
                task = asyncio.create_task(gateway.listen_events(AsyncMock()))
                await reading.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            events.command.assert_awaited_once_with(
                "event plain CHANNEL_CREATE CHANNEL_PROGRESS CHANNEL_PROGRESS_MEDIA CHANNEL_ANSWER "
                "CHANNEL_DESTROY CHANNEL_HANGUP_COMPLETE"
            )
            events.close.assert_awaited_once()

        asyncio.run(scenario())

    def test_sip_capability_health(self):
        from pathlib import Path

        fixture = (
            Path(__file__).parent / "fixtures/sofia_gateway_status.txt"
        ).read_text()
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/media"
        )
        commands = FakeCommands()
        commands.state = "REGED"

        async def command(value):
            commands.calls.append(value)
            if value == "api status":
                return {"_body": "up"}
            if value.startswith("api module_exists"):
                return {"Reply-Text": "true"}
            return {"Reply-Text": fixture.replace("NOREG", commands.state)}

        commands.command = command
        gateway.commands = commands
        asyncio.run(gateway.health_check("sip"))
        self.assertIn("api sofia status gateway carrier", commands.calls)
        for state in ("NOREG", "FAIL"):
            commands.state = state
            with self.assertRaises(ESLError):
                asyncio.run(gateway.health_check("sip"))

    def test_default_mode_keeps_sip_gateway_behavior(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "carrier", "ws://adapter/media")
        commands = FakeCommands()
        gateway.commands = commands
        asyncio.run(gateway.originate("call_1", "origin_1", "+12025550101", "task_1", "contact_1"))
        self.assertIn("sofia/gateway/carrier/+12025550101 &park()", commands.calls[-1])
        self.assertIn("STREAM_PLAYBACK=true", commands.calls[-1])
        self.assertIn("STREAM_BUFFER_SIZE=20", commands.calls[-1])
        self.assertIn("send_silence_when_idle=-1", commands.calls[-1])


    def test_user_mode_uses_callee_number(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/media",
            dial_mode="user",
        )
        commands = FakeCommands()
        gateway.commands = commands
        asyncio.run(gateway.originate("call_1", "origin_1", "+8615908280801", "task_1", "contact_1"))
        self.assertIn("user/8615908280801 &park()", commands.calls[0])
        self.assertNotIn("sofia/gateway", commands.calls[0])

    def test_registered_callee_uses_user_destination(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "carrier", "ws://adapter/media")
        commands = FakeCommands()

        async def command(value):
            commands.calls.append(value)
            if value.startswith("api sofia status profile external reg"):
                return {"Reply-Text": "Auth-User: 8615908280801"}
            return {"Reply-Text": "+OK Job-UUID: job-1"}

        commands.command = command
        gateway.commands = commands
        asyncio.run(gateway.originate("call_1", "origin_1", "+8615908280801", "task_1", "contact_1"))
        self.assertIn("user/8615908280801 &park()", commands.calls[-1])
        self.assertNotIn("sofia/gateway", commands.calls[-1])

    def test_production_never_uses_registered_user_destination(self):
        gateway = FreeSwitchESL(
            "localhost", 8021, "secret", "carrier", "ws://adapter/media",
            production=True,
        )
        commands = FakeCommands()
        gateway.commands = commands
        asyncio.run(gateway.originate(
            "call_1", "origin_1", "+8615908280801", "task_1", "contact_1"
        ))
        self.assertEqual(len(commands.calls), 1)
        self.assertIn("sofia/gateway/carrier/+8615908280801 &park()", commands.calls[0])
        self.assertNotIn("reg", commands.calls[0])

    def test_production_rejects_missing_gateway_and_non_gateway_modes(self):
        for gateway_name, dial_mode in (("", "gateway"), ("carrier", "user"), ("carrier", "loopback")):
            with self.subTest(gateway=gateway_name, dial_mode=dial_mode):
                gateway = FreeSwitchESL(
                    "localhost", 8021, "secret", gateway_name, "ws://adapter/media",
                    dial_mode=dial_mode, production=True,
                )
                commands = FakeCommands()
                gateway.commands = commands
                with self.assertRaises(ESLError):
                    asyncio.run(gateway.originate(
                        "call_1", "origin_1", "+12025550101", "task_1", "contact_1"
                    ))
                self.assertEqual(commands.calls, [])

    def test_unregistered_callee_uses_gateway(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "carrier", "ws://adapter/media")
        commands = FakeCommands()

        async def command(value):
            commands.calls.append(value)
            if value.startswith("api sofia status profile external reg"):
                return {"Reply-Text": "Total items returned: 0"}
            return {"Reply-Text": "+OK Job-UUID: job-1"}

        commands.command = command
        gateway.commands = commands
        asyncio.run(gateway.originate("call_1", "origin_1", "+8615908280801", "task_1", "contact_1"))
        self.assertIn("sofia/gateway/carrier/+8615908280801 &park()", commands.calls[-1])

    def test_empty_gateway_uses_user_destination_without_registration_lookup(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "", "ws://adapter/media")
        commands = FakeCommands()
        gateway.commands = commands
        asyncio.run(gateway.originate(
            "call_1", "origin_1", "+8615908280801", "task_1", "contact_1"
        ))
        self.assertEqual(len(commands.calls), 1)
        self.assertIn("user/8615908280801 &park()", commands.calls[0])

    def test_sip_health_skips_empty_gateway(self):
        gateway = FreeSwitchESL("localhost", 8021, "secret", "", "ws://adapter/media")
        commands = FakeCommands()

        async def command(value):
            commands.calls.append(value)
            if value == "api status":
                return {"_body": "up"}
            return {"Reply-Text": "true"}

        commands.command = command
        gateway.commands = commands
        asyncio.run(gateway.health_check("sip"))
        self.assertIn("api module_exists mod_sofia", commands.calls)
        self.assertNotIn("api sofia status gateway", commands.calls)


if __name__ == "__main__":
    unittest.main()
