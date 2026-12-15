import asyncio
import datetime
import json
import logging
import os
import time

from pipecat.transports.websocket.fastapi import FastAPIWebsocketTransport

from collection_agents.transport.websocket_safe_send import is_expected_disconnect_error


logger = logging.getLogger(__name__)


class SessionDisconnected(RuntimeError):
    pass


class SessionFastAPIWebsocketTransport(FastAPIWebsocketTransport):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._client.disconnect = self._disconnect_for_pipeline

    async def _disconnect_for_pipeline(self):
        self._client._leave_counter -= 1
        if self._client._leave_counter > 0:
            return
        self._client._closing = True


class SessionLifecycle:
    def __init__(self, websocket, call_id, generation, config_hash):
        self.websocket = websocket
        self.call_id = call_id
        self.generation = generation
        self.config_hash = config_hash
        self.agent_version = os.getenv("COLLECTION_AGENT_VERSION", "unknown")
        self.state = "claimed"

    async def _send(self, action, detail=None):
        event_id = f"agent:{self.call_id}:{self.generation}:{action}"
        event = {
            "event": f"session.{action}",
            "event_id": event_id,
            "call_id": self.call_id,
            "claim_generation": self.generation,
            "config_hash": self.config_hash,
            "agent_version": self.agent_version,
            "occurred_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "detail": detail or {},
        }
        while True:
            send_started = time.monotonic()
            await self.websocket.send_json(event)
            logger.info(
                "Session event sent call_id=%s action=%s elapsed_ms=%.1f",
                self.call_id, action, (time.monotonic() - send_started) * 1000,
            )
            try:
                message = await asyncio.wait_for(self.websocket.receive(), timeout=2)
                if message["type"] == "websocket.disconnect":
                    raise SessionDisconnected("Agent websocket disconnected while awaiting ACK")
                if message.get("text") is None:
                    continue
                ack = json.loads(message["text"])
                if ack.get("event") == "ack" and ack.get("event_id") == event_id:
                    self.state = action
                    logger.info(
                        "Session event acknowledged call_id=%s action=%s",
                        self.call_id, action,
                    )
                    return
            except asyncio.TimeoutError:
                logger.warning(
                    "Session event ACK timed out call_id=%s action=%s; retrying",
                    self.call_id, action,
                )
                continue

    async def attached(self):
        await self._send("attached")

    async def ready(self):
        await self._send("ready")

    async def completed(self, detail=None):
        try:
            await self._send("completed", detail)
        except Exception as error:
            if isinstance(error, SessionDisconnected) or is_expected_disconnect_error(error):
                self.state = "completed"
                return
            raise

    async def failed(self, message):
        if self.state != "completed":
            await self._send("failed", {"message": message})
