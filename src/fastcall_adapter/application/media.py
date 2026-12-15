import asyncio
import datetime
import json
import logging
from dataclasses import dataclass

import websockets
from websockets.exceptions import ConnectionClosed

from fastcall_core.application.call_events import AgentSessionUseCase
from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_adapter.application.media_bridge import (
    AgentReadyTimeout,
    MediaBridge,
    MediaBackpressureOverflow,
)


logger = logging.getLogger(__name__)

AGENT_ACK_TIMEOUT_SEC = 0.5


@dataclass
class _PendingMedia:
    generation: int
    agent_ws: object
    bridge: object = None
    ready_received: bool = False


class AdapterMediaRuntime:
    def __init__(
        self, uow_factory, secret_codec, gateway, agent_ws_url, agent_token,
        clock=utcnow, cell_id="cell-default", freeswitch_instance_id=None,
        cell_registration=None, on_claimed=None,
    ):
        self.uow_factory = uow_factory
        self.secret_codec = secret_codec
        self.gateway = gateway
        self.agent_ws_url = agent_ws_url
        self.agent_token = agent_token
        self.clock = clock
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id
        self.cell_registration = cell_registration
        self.on_claimed = on_claimed
        self._claimed = set()
        self._pending = {}
        self._ready_futures = {}
        self._starting = set()
        self._lock = asyncio.Lock()

    async def _assert_current(self):
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()

    async def attach_freeswitch(self, call_id, websocket):
        await self._assert_current()
        async with self._lock:
            pending = self._pending.get(call_id)
            if pending is None:
                raise RuntimeError("No Agent media session is waiting for this Call")
            future = self._ready_futures.get(call_id)
            if future is None or future.done():
                raise RuntimeError("Media stream has already been attached")
            bridge = MediaBridge(
                websocket,
                pending.agent_ws,
                call_id,
                on_hangup=lambda code: self._hangup(call_id, code),
                on_agent_event=lambda event: self._agent_event(call_id, event),
            )
            pending.bridge = bridge
            future.set_result(bridge)
            if pending.ready_received:
                await bridge.mark_ready()
        await bridge.finished.wait()

    async def _agent_event(self, call_id, event):
        await self._assert_current()
        action = event.get("event", "").removeprefix("session.")
        if action not in ("attached", "ready", "failed", "completed"):
            return False
        occurred = datetime.datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00"))
        occurred = occurred.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        try:
            if action == "failed":
                result = await self.fail_session(
                    call_id, event["claim_generation"], event["agent_version"], occurred,
                    event["event_id"], event.get("detail"),
                )
            else:
                uow = self.uow_factory()
                try:
                    result = AgentSessionUseCase(uow, self.secret_codec, self.clock).handle(
                        call_id, action, event["claim_generation"], event["agent_version"],
                        occurred, event["event_id"], event.get("detail"),
                    )
                finally:
                    uow.close()
        except RobotConfigError as error:
            if error.code != "STALE_CLAIM_GENERATION":
                raise
            logger.warning(
                "Ignoring stale Agent event call_id=%s event_id=%s generation=%s",
                call_id, event["event_id"], event["claim_generation"],
            )
            return False
        pending = self._pending.get(call_id)
        if result["ack"] in ("terminal_duplicate", "failure_pending"):
            await pending.agent_ws.send(json.dumps({
                "event": "ack", "event_id": event["event_id"]
            }))
            return
        ack = pending.agent_ws.send(json.dumps({
            "event": "ack", "event_id": event["event_id"]
        }))
        try:
            if action == "completed":
                await asyncio.wait_for(ack, timeout=AGENT_ACK_TIMEOUT_SEC)
            else:
                await ack
        except (ConnectionClosed, asyncio.TimeoutError) as error:
            if action != "completed":
                raise
            logger.info(
                "Agent completed ACK was not confirmed call_id=%s error=%s",
                call_id, type(error).__name__,
            )
        if action == "completed":
            await self._hangup(call_id, 480)
        if action == "ready":
            pending.ready_received = True
            if pending.bridge is not None:
                await pending.bridge.mark_ready()
        return True

    async def _hangup(self, call_id, code):
        await self._assert_current()
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            if call and call.freeswitch_uuid:
                await self.gateway.kill_channel(call.freeswitch_uuid, str(code))
        finally:
            uow.close()

    async def fail_session(
        self, call_id, generation, agent_version, occurred_at, event_id, detail=None
    ):
        await self._assert_current()
        uow = self.uow_factory()
        try:
            result = AgentSessionUseCase(uow, self.secret_codec, self.clock).prepare_failed(
                call_id, generation, agent_version, occurred_at, event_id, detail
            )
        finally:
            uow.close()
        if result["ack"] != "prepared":
            return result
        await self._stop_and_finalize(
            call_id, generation, "AI_PROVIDER_FAILED",
            (detail or {}).get("message"), "AGENT_SESSION_FAILED",
        )
        return {"event_id": event_id, "ack": "processed"}

    async def ensure_call_channel_stopped(self, call_id):
        await self._assert_current()
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            channel_uuid = call.freeswitch_uuid if call else None
        finally:
            uow.close()
        if not channel_uuid:
            return
        await self._assert_current()
        if not await self.gateway.channel_exists(channel_uuid):
            return
        await self._assert_current()
        await self.gateway.kill_channel(channel_uuid, "NORMAL_CLEARING")
        deadline = asyncio.get_running_loop().time() + 5
        while await self.gateway.channel_exists(channel_uuid):
            if asyncio.get_running_loop().time() >= deadline:
                raise RuntimeError("FreeSWITCH channel is still active after hangup")
            await asyncio.sleep(0.1)

    def _notify_claimed(self, event_id):
        if event_id is None or self.on_claimed is None:
            return
        try:
            self.on_claimed(event_id)
        except Exception as error:
            logger.warning("Media claim acknowledgement failed error=%s", type(error).__name__)

    async def _wait_for_terminal(self, call_id, timeout_seconds=5):
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            uow = self.uow_factory()
            try:
                call = uow.calls.get(call_id)
                active = call and call.status not in ("succeeded", "failed", "cancelled", "unknown")
            finally:
                uow.close()
            if not active:
                return True
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(0.1, remaining))

    async def run_call(self, call_id, claim_event_id=None):
        await self._assert_current()
        async with self._lock:
            if call_id in self._starting or call_id in self._pending:
                if call_id in self._claimed:
                    self._notify_claimed(claim_event_id)
                return
            self._starting.add(call_id)
        claim_uow = self.uow_factory()
        try:
            claim = AgentSessionUseCase(claim_uow, self.secret_codec, self.clock).claim(call_id)
        except Exception:
            claim_uow.close()
            async with self._lock:
                self._starting.discard(call_id)
            raise
        else:
            claim_uow.close()
        async with self._lock:
            self._claimed.add(call_id)
        self._notify_claimed(claim_event_id)
        generation = claim["claim_generation"]
        try:
            await self._assert_current()
            agent_ws = await websockets.connect(
                self.agent_ws_url,
                additional_headers={"Authorization": f"Bearer {self.agent_token}"},
            )
        except Exception as error:
            try:
                await self._fail_call(call_id, generation, "MEDIA_CONNECTION_TIMEOUT", str(error))
            finally:
                async with self._lock:
                    self._starting.discard(call_id)
            raise
        pending = _PendingMedia(generation, agent_ws)
        future = asyncio.get_running_loop().create_future()
        async with self._lock:
            self._pending[call_id] = pending
            self._ready_futures[call_id] = future
        try:
            await agent_ws.send(json.dumps(claim["start_payload"]))
            attached = json.loads(await asyncio.wait_for(agent_ws.recv(), timeout=5))
            await self._agent_event(call_id, attached)
            uow = self.uow_factory()
            try:
                call = uow.calls.get(call_id)
                await self._assert_current()
                await self.gateway.start_media(call.freeswitch_uuid, call_id, generation)
            finally:
                uow.close()
            bridge = await asyncio.wait_for(future, timeout=10)
            await bridge.run()
            logger.info("Media bridge finished call_id=%s", call_id)
            await asyncio.sleep(0.2)
            uow = self.uow_factory()
            try:
                call = uow.calls.get(call_id)
                active = call and call.status not in ("succeeded", "failed", "cancelled", "unknown")
            finally:
                uow.close()
            if active and not await self._wait_for_terminal(call_id):
                logger.warning("Media bridge finished while Call terminal event is still pending call_id=%s", call_id)
        except websockets.exceptions.ConnectionClosed:
            await self._fail_call(call_id, generation, "AI_PROVIDER_FAILED", "Agent disconnected")
        except Exception as error:
            result_code = (
                "MEDIA_BACKPRESSURE_OVERFLOW"
                if isinstance(error, MediaBackpressureOverflow)
                else "AGENT_READY_TIMEOUT" if isinstance(error, AgentReadyTimeout)
                else "MEDIA_CONNECTION_TIMEOUT" if isinstance(error, asyncio.TimeoutError)
                else "AI_PROVIDER_FAILED"
            )
            await self._fail_call(call_id, generation, result_code, str(error))
        finally:
            stop_uow = self.uow_factory()
            try:
                call = stop_uow.calls.get(call_id)
                if call and call.freeswitch_uuid:
                    await self._assert_current()
                    await self.gateway.stop_media(call.freeswitch_uuid)
            except Exception as error:
                logger.warning("Media stop failed call_id=%s error=%s", call_id, type(error).__name__)
            finally:
                stop_uow.close()
            await agent_ws.close()
            async with self._lock:
                self._pending.pop(call_id, None)
                self._ready_futures.pop(call_id, None)
                self._starting.discard(call_id)
                self._claimed.discard(call_id)

    async def _stop_and_finalize(
        self, call_id, generation, result_code, message, termination_reason
    ):
        await self.ensure_call_channel_stopped(call_id)
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            if call and call.status not in ("succeeded", "failed", "cancelled", "unknown"):
                FinalizeCallUseCase(uow, self.clock).execute(
                    call_id, "failed", result_code, "failed",
                    generation=generation, failure_code=result_code,
                    failure_message=message, termination_reason=termination_reason,
                    session_failed=True, allow_retry=True,
                )
        finally:
            uow.close()

    async def _fail_call(self, call_id, generation, result_code, message):
        await self._assert_current()
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            if not call or call.status in ("succeeded", "failed", "cancelled", "unknown"):
                return
            uow.sessions.mark_failure_pending(
                call_id, generation, result_code, message, "ADAPTER_MEDIA_FAILED"
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()
        await self._stop_and_finalize(
            call_id, generation, result_code, message, "ADAPTER_MEDIA_FAILED"
        )

    async def fail_unready_sessions(self, current_boot_id):
        await self._assert_current()
        uow = self.uow_factory()
        try:
            calls = uow.dispatch.list_unready_sessions(
                current_boot_id, self.cell_id, self.freeswitch_instance_id
            )
        finally:
            uow.close()
        for call in calls:
            message = (
                "Adapter restarted before the Agent Session became ready"
                if call.session_ready_at is None
                else "Adapter restarted after the Agent Session disconnected"
            )
            await self._fail_call(
                call.id, call.claim_generation, "AI_PROVIDER_FAILED", message,
            )

    async def reconcile_pending_failures(self):
        await self._assert_current()
        uow = self.uow_factory()
        try:
            calls = uow.dispatch.list_pending_media_failures(
                self.cell_id, self.freeswitch_instance_id
            )
        finally:
            uow.close()
        for call in calls:
            if call.id in self._pending or call.id in self._starting:
                continue
            try:
                await self._stop_and_finalize(
                    call.id, call.claim_generation, call.failure_code,
                    call.failure_message, call.termination_reason,
                )
            except Exception as error:
                logger.error(
                    "Pending media failure reconciliation failed call_id=%s error=%s",
                    call.id, type(error).__name__,
                )
