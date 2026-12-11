import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from starlette.websockets import WebSocketDisconnect, WebSocketState

from collection_agents.server.routes import _run_v2_bot
from collection_agents.session_lifecycle import SessionDisconnected, SessionLifecycle
from collection_agents.session_registry import SessionSlotRegistry


class DisconnectedLifecycle:
    def __init__(self, *args):
        pass

    async def attached(self):
        raise RuntimeError("disconnected while awaiting attached ACK")

    async def failed(self, message):
        pass


class DisconnectedWebSocket:
    client_state = WebSocketState.DISCONNECTED
    application_state = WebSocketState.DISCONNECTED

    async def send_json(self, event):
        raise WebSocketDisconnect(code=1006)


class DisconnectAckWebSocket:
    async def send_json(self, event):
        pass

    async def receive(self):
        return {"type": "websocket.disconnect"}


class DisconnectedUnexpectedWebSocket(DisconnectedWebSocket):
    async def send_json(self, event):
        raise RuntimeError("send failed")


class ConnectedWebSocket:
    client_state = WebSocketState.CONNECTED
    application_state = WebSocketState.CONNECTED

    async def send_json(self, event):
        raise RuntimeError("send failed")


class MockCallAgentCleanupTests(unittest.TestCase):
    def test_completed_after_disconnect_does_not_emit_failed(self):
        lifecycle = SessionLifecycle(DisconnectedWebSocket(), "call-1", 1, "sha256:test")

        asyncio.run(lifecycle.completed({"voicemail": False}))
        asyncio.run(lifecycle.failed("late disconnect"))

        self.assertEqual(lifecycle.state, "completed")

    def test_completed_handles_disconnect_while_awaiting_ack(self):
        lifecycle = SessionLifecycle(DisconnectAckWebSocket(), "call-1", 1, "sha256:test")

        asyncio.run(lifecycle.completed())

        self.assertEqual(lifecycle.state, "completed")
        with self.assertRaises(SessionDisconnected):
            asyncio.run(SessionLifecycle(
                DisconnectAckWebSocket(), "call-2", 1, "sha256:test"
            ).ready())

    def test_completed_propagates_unexpected_send_failure(self):
        for websocket in (ConnectedWebSocket(), DisconnectedUnexpectedWebSocket()):
            with self.subTest(websocket=type(websocket).__name__):
                lifecycle = SessionLifecycle(websocket, "call-1", 1, "sha256:test")
                with self.assertRaisesRegex(RuntimeError, "send failed"):
                    asyncio.run(lifecycle.completed())

    def test_attached_and_ready_propagate_disconnect(self):
        for action in ("attached", "ready"):
            with self.subTest(action=action):
                lifecycle = SessionLifecycle(DisconnectedWebSocket(), "call-1", 1, "sha256:test")
                with self.assertRaises(WebSocketDisconnect):
                    asyncio.run(getattr(lifecycle, action)())

    def test_attached_ack_disconnect_releases_slot(self):
        registry = SessionSlotRegistry()
        app = SimpleNamespace(state=SimpleNamespace(session_slot_registry=registry))
        websocket = SimpleNamespace(headers={"authorization": "Bearer token"})
        call_data = {"data": {
            "callUUID": "call-1", "claimGeneration": 1, "configHash": "sha256:test",
            "config": {"name": "standard"},
        }}
        with patch.dict("os.environ", {"FASTCALL_AGENT_TOKEN": "token"}), patch(
            "collection_agents.server.routes.SessionLifecycle", DisconnectedLifecycle
        ):
            with self.assertRaises(RuntimeError):
                asyncio.run(_run_v2_bot(websocket, app, call_data))
        self.assertFalse(asyncio.run(registry.has_slot("call-1")))


if __name__ == "__main__":
    unittest.main()
