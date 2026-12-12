import asyncio
import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from collection_agents.session_registry import SessionSlotError, SessionSlotRegistry
from fastcall_core.application.call_events import AgentSessionUseCase
from fastcall_adapter.application.media import AdapterMediaRuntime
from fastcall_adapter.application.telephony_events import FreeSwitchEventService
from fastcall_core.infrastructure.orm import Base, RobotAppModel, RobotAppVersionModel
from fastcall_core.infrastructure.outbound_orm import (
    WebhookEndpointModel,
    CallAnalysisModel,
    OutboundCallModel,
    OutboundTaskModel,
    WebhookDeliveryModel,
)
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_core.infrastructure.crypto import SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.fixtures import valid_config
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class AgentSessionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.uow.session.add(RobotAppModel(
            id="app_1", app_code="app", name="App", enabled=True, draft_json={},
            draft_revision=1, created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(RobotAppVersionModel(
            id="version_1", app_id="app_1", version_no=1, source_draft_revision=1,
            content_json=valid_config(), config_hash="sha256:test", schema_version="robot-app/v1",
            runtime_engine="standard", runtime_adapter="deepseek_chat",
            runtime_catalog_version="test", validation_report_json={}, validated_at=NOW,
            created_by="test", created_at=NOW,
        ))
        task = task_record()
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.tasks.add(task)
        contact = contact_record()
        contact.phone_ciphertext = self.codec.encrypt("+15550000001")
        contact.variables_ciphertext = self.codec.encrypt('{"user_name":"Alice"}')
        self.uow.contacts.add(contact)
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "answered"
        call.answered_at = NOW
        self.uow.commit()
        self.uow.close()
        self.uow = SqlAlchemyAdapterUnitOfWork(self.sessions())
        self.use_case = AgentSessionUseCase(self.uow, self.codec, clock=lambda: NOW)

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _event(self, action, generation=1, detail=None):
        occurred = NOW + datetime.timedelta(seconds=1)
        return self.use_case.handle(
            "call_1", action, generation, "agent-test", occurred,
            f"agent:call_1:{generation}:{action}", detail,
        )

    def test_second_claim_is_rejected_and_attach_event_is_idempotent(self):
        first = self.use_case.claim("call_1")
        self.assertEqual(first["claim_generation"], 1)
        self.assertEqual(first["start_payload"]["data"]["callee"], "+15550000001")
        self.assertEqual(first["start_payload"]["data"]["variables"], {"user_name": "Alice"})
        self.assertEqual(first["start_payload"]["data"]["config"], valid_config())
        with self.assertRaises(Exception) as caught:
            self.use_case.claim("call_1")
        self.assertEqual(caught.exception.code, "SESSION_ALREADY_CLAIMED")
        self.assertEqual(self._event("attached")["ack"], "processed")
        self.assertEqual(self._event("attached")["ack"], "duplicate")
        self.assertEqual(self.uow.calls.get("call_1").session_state, "attached")
        self._event("ready")
        call = self.uow.calls.get("call_1")
        self.assertEqual(call.status, "talking")
        self.assertIsNotNone(call.session_ready_at)
        with self.assertRaises(Exception):
            self.use_case.claim("call_1")

    def test_pre_ready_failure_is_terminal_and_late_events_are_absorbed(self):
        self.use_case.claim("call_1")
        self._event("attached")
        self._event("failed", detail={"message": "provider unavailable"})
        call = self.uow.calls.get("call_1")
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.session_state, "failed")
        self.assertEqual(contact.status, "failed")
        self.assertIsNone(contact.active_call_id)
        self.assertEqual(contact.result_revision, 1)
        self.assertEqual(self.uow.session.query(WebhookDeliveryModel).count(), 2)
        with self.assertRaises(Exception):
            self.use_case.claim("call_1")
        self.assertEqual(self._event(
            "failed", detail={"message": "provider unavailable"}
        )["ack"], "duplicate")
        self.assertEqual(self._event("ready")["ack"], "terminal_duplicate")
        self.assertEqual(self.uow.calls.get("call_1").status, "failed")

    def test_post_ready_failed_requires_current_generation(self):
        self.use_case.claim("call_1")
        self._event("attached")
        self._event("ready")
        with self.assertRaises(Exception):
            self._event("failed", generation=2)
        self._event("failed")
        self.assertEqual(self.uow.calls.get("call_1").result_code, "AI_PROVIDER_FAILED")

    def test_completion_cannot_overwrite_pending_failure(self):
        self.use_case.claim("call_1")
        self._event("attached")
        self._event("ready")
        self.use_case.prepare_failed(
            "call_1", 1, "agent-test", NOW, "agent:call_1:1:failed", {},
        )
        result = self._event("completed")
        self.assertEqual(result["ack"], "failure_pending")
        self.assertEqual(self.uow.calls.get("call_1").status, "talking")
        self.assertEqual(self.uow.calls.get("call_1").failure_code, "AI_PROVIDER_FAILED")

    def test_voicemail_completion_is_success_and_not_human(self):
        self.use_case.claim("call_1")
        self._event("attached")
        self._event("ready")
        self._event("completed", detail={
            "voicemail": True, "business_result": "NOT_INTERESTED",
            "analysis": {"intent": "not_interested"},
        })
        call = self.uow.calls.get("call_1")
        self.assertEqual(call.status, "succeeded")
        self.assertEqual(call.result_code, "VOICEMAIL")
        self.assertFalse(call.answered_by_human)
        analysis = self.uow.session.query(CallAnalysisModel).one()
        self.assertEqual(analysis.business_result, "NOT_INTERESTED")

    def test_completed_after_freeswitch_terminal_saves_analysis_and_acks(self):
        self.use_case.claim("call_1")
        self._event("attached")
        self._event("ready")
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=1,
            raw_hangup_cause="NORMAL_CLEARING",
        )
        response = self._event("completed", detail={
            "business_result": "PROMISED", "analysis": {"intent": "promised"},
        })
        self.assertEqual(response["ack"], "terminal_duplicate")
        self.assertEqual(
            self.uow.session.query(CallAnalysisModel).one().business_result, "PROMISED"
        )

    def test_previous_boot_unready_session_is_failed_not_recovered(self):
        async def scenario():
            self.use_case.claim("call_1")
            runtime = AdapterMediaRuntime(lambda: self.uow, self.codec, None, "ws://unused", "token")
            with patch.object(runtime, "run_call", new_callable=AsyncMock) as run_call:
                await runtime.fail_unready_sessions("current-boot")
                run_call.assert_not_called()
            self.assertEqual(self.uow.calls.get("call_1").status, "failed")
            self.assertEqual(self.uow.contacts.get("contact_1").active_call_id, None)

        asyncio.run(scenario())

    def test_previous_boot_ready_session_is_failed_not_left_talking(self):
        async def scenario():
            self.use_case.claim("call_1")
            self._event("attached")
            self._event("ready")
            old_call_model = self.uow.session.get(OutboundCallModel, "call_1")
            old_call_model.adapter_boot_id = "old-boot"
            old_call_model.freeswitch_uuid = "origin_1"
            old_call = self.uow.calls.get("call_1")
            current_call = OutboundCallModel(**{
                **old_call.__dict__,
                "id": "call_2",
                "call_no": 2,
                "adapter_boot_id": "current-boot",
                "origination_uuid": "origin_2",
                "freeswitch_uuid": "origin_2",
            })
            self.uow.session.add(current_call)
            self.uow.commit()
            gateway = SimpleNamespace(
                channel_exists=AsyncMock(side_effect=[True, False]),
                kill_channel=AsyncMock(),
            )
            runtime = AdapterMediaRuntime(
                lambda: self.uow, self.codec, gateway, "ws://unused", "token"
            )
            with patch.object(runtime, "run_call", new_callable=AsyncMock) as run_call:
                await runtime.fail_unready_sessions("current-boot")
                run_call.assert_not_called()
            gateway.kill_channel.assert_awaited_once_with("origin_1", "NORMAL_CLEARING")
            self.assertEqual(self.uow.calls.get("call_2").status, "talking")
            call = self.uow.calls.get("call_1")
            self.assertEqual(call.status, "failed")
            self.assertEqual(call.result_code, "AI_PROVIDER_FAILED")
            self.assertEqual(
                call.failure_message, "Adapter restarted after the Agent Session disconnected"
            )
            self.assertIsNone(self.uow.contacts.get("contact_1").active_call_id)

        asyncio.run(scenario())

    def test_claim_acknowledgement_runs_only_after_persistent_claim(self):
        async def scenario():
            acknowledged = []
            runtime = AdapterMediaRuntime(
                lambda: self.uow, self.codec, None, "ws://unused", "token",
                on_claimed=acknowledged.append,
            )
            with patch(
                "fastcall_adapter.application.media.websockets.connect",
                new_callable=AsyncMock, side_effect=ConnectionError("unavailable"),
            ):
                with self.assertRaises(ConnectionError):
                    await runtime.run_call("call_1", claim_event_id="event-answer")
            self.assertEqual(acknowledged, ["event-answer"])
            self.assertEqual(self.uow.calls.get("call_1").claim_generation, 1)

            other = AdapterMediaRuntime(
                lambda: self.uow, self.codec, None, "ws://unused", "token",
                on_claimed=acknowledged.append,
            )
            with patch(
                "fastcall_adapter.application.media.AgentSessionUseCase.claim",
                side_effect=RuntimeError("database unavailable"),
            ):
                with self.assertRaises(RuntimeError):
                    await other.run_call("call_2", claim_event_id="event-failed")
            self.assertNotIn("event-failed", acknowledged)

        asyncio.run(scenario())

    def test_unready_cleanup_failure_is_fail_fast_before_takeover(self):
        async def scenario():
            self.use_case.claim("call_1")
            runtime = AdapterMediaRuntime(
                lambda: self.uow, self.codec, None, "ws://unused", "token"
            )
            with patch.object(
                runtime, "_fail_call", new_callable=AsyncMock,
                side_effect=RuntimeError("database unavailable"),
            ):
                with self.assertRaises(RuntimeError):
                    await runtime.fail_unready_sessions("current-boot")
            self.assertIsNone(self.uow.calls.get("call_1").adapter_boot_id)
            self.assertIsNone(self.uow.calls.get("call_1").session_ready_at)

        asyncio.run(scenario())

    def test_connect_failure_finalizes_call_and_uses_retry_policy(self):
        async def scenario():
            self.uow.session.get(OutboundTaskModel, "task_1").retry_policy_json = {
                "max_retries": 1, "retry_intervals_sec": [60],
                "retry_on": ["MEDIA_CONNECTION_TIMEOUT"],
            }
            self.uow.commit()
            runtime = AdapterMediaRuntime(lambda: self.uow, self.codec, None, "ws://unused", "token")
            with patch(
                "fastcall_adapter.application.media.websockets.connect",
                new_callable=AsyncMock, side_effect=ConnectionError("unavailable"),
            ):
                with self.assertRaises(ConnectionError):
                    await runtime.run_call("call_1")
            self.assertEqual(self.uow.calls.get("call_1").status, "failed")
            self.assertEqual(self.uow.calls.get("call_1").claim_generation, 1)
            contact = self.uow.contacts.get("contact_1")
            self.assertEqual(contact.status, "waiting_retry")
            self.assertEqual(contact.retry_count, 1)
            self.assertEqual(self._event("ready")["ack"], "terminal_duplicate")

        asyncio.run(scenario())

    def test_duplicate_run_call_does_not_kill_existing_session(self):
        async def scenario():
            self.use_case.claim("call_1")
            runtime = AdapterMediaRuntime(lambda: self.uow, self.codec, None, "ws://unused", "token")
            with patch(
                "fastcall_adapter.application.media.websockets.connect",
                new_callable=AsyncMock,
            ) as connect:
                with self.assertRaises(Exception) as caught:
                    await runtime.run_call("call_1")
            self.assertEqual(caught.exception.code, "SESSION_ALREADY_CLAIMED")
            connect.assert_not_called()
            self.assertEqual(self.uow.calls.get("call_1").status, "answered")

        asyncio.run(scenario())

    def _assert_stale_generation_event_keeps_media_session(self, stale_action):
        async def scenario():
            events = []
            for action, generation in (("attached", 1), ("ready", 1), (stale_action, 2)):
                events.append({
                    "event": f"session.{action}", "claim_generation": generation,
                    "agent_version": "agent-test", "occurred_at": NOW.isoformat() + "Z",
                    "event_id": f"agent:call_1:{generation}:{action}", "detail": {},
                })
            agent_ws = AsyncMock()

            async def receive_agent_event():
                if events:
                    return json.dumps(events.pop(0))
                await asyncio.Future()

            async def receive_freeswitch_message():
                await asyncio.Future()

            agent_ws.recv = AsyncMock(side_effect=receive_agent_event)
            freeswitch_ws = AsyncMock()
            freeswitch_ws.receive = AsyncMock(side_effect=receive_freeswitch_message)
            gateway = AsyncMock()
            gateway.channel_exists.return_value = False
            runtime = AdapterMediaRuntime(
                lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()),
                self.codec, gateway, "ws://unused", "token",
            )

            async def start_media(*args):
                asyncio.create_task(runtime.attach_freeswitch("call_1", freeswitch_ws))

            gateway.start_media.side_effect = start_media
            media_task = None
            bridge = None
            with patch(
                "fastcall_adapter.application.media.websockets.connect",
                new_callable=AsyncMock, return_value=agent_ws,
            ):
                try:
                    media_task = asyncio.create_task(runtime.run_call("call_1"))
                    for _ in range(100):
                        if media_task.done() or agent_ws.recv.await_count >= 4:
                            break
                        await asyncio.sleep(0.01)
                    self.uow.session.expire_all()
                    call = self.uow.calls.get("call_1")
                    self.assertEqual(call.status, "talking")
                    self.assertIsNone(call.failure_code)
                    gateway.channel_exists.assert_not_called()
                    bridge = runtime._pending["call_1"].bridge
                finally:
                    if media_task is not None:
                        media_task.cancel()
                        await asyncio.gather(media_task, return_exceptions=True)
                    if bridge is not None:
                        await bridge.close()

        asyncio.run(scenario())

    def test_stale_ready_does_not_fail_healthy_media_session(self):
        self._assert_stale_generation_event_keeps_media_session("ready")

    def test_stale_completed_does_not_fail_healthy_media_session(self):
        self._assert_stale_generation_event_keeps_media_session("completed")

    def test_pre_ready_disconnect_finalizes_instead_of_recovering(self):
        async def scenario():
            import websockets

            agent_ws = AsyncMock()
            agent_ws.recv.side_effect = websockets.exceptions.ConnectionClosedOK(None, None)
            runtime = AdapterMediaRuntime(lambda: self.uow, self.codec, None, "ws://unused", "token")
            with patch(
                "fastcall_adapter.application.media.websockets.connect",
                new_callable=AsyncMock, return_value=agent_ws,
            ):
                await runtime.run_call("call_1")
            self.assertEqual(self.uow.calls.get("call_1").status, "failed")
            self.assertEqual(self.uow.calls.get("call_1").claim_generation, 1)

        asyncio.run(scenario())

    def test_retry_is_not_released_while_old_channel_is_active(self):
        async def scenario():
            self.use_case.claim("call_1")
            self.uow.session.get(OutboundTaskModel, "task_1").retry_policy_json = {
                "max_retries": 1, "retry_intervals_sec": [60],
                "retry_on": ["AI_PROVIDER_FAILED"],
            }
            call = self.uow.session.get(OutboundCallModel, "call_1")
            call.freeswitch_uuid = "fs-channel-1"
            self.uow.commit()
            gateway = AsyncMock()
            gateway.channel_exists.return_value = True
            gateway.kill_channel.side_effect = RuntimeError("ESL unavailable")
            runtime = AdapterMediaRuntime(lambda: self.uow, self.codec, gateway, "ws://unused", "token")
            with self.assertRaisesRegex(RuntimeError, "ESL unavailable"):
                await runtime._fail_call("call_1", 1, "AI_PROVIDER_FAILED", "failed")
            self.assertEqual(self.uow.calls.get("call_1").status, "answered")
            self.assertEqual(self.uow.calls.get("call_1").failure_code, "AI_PROVIDER_FAILED")
            self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)
            gateway.kill_channel.side_effect = None
            gateway.channel_exists.return_value = False
            await runtime.reconcile_pending_failures()
            self.assertEqual(self.uow.calls.get("call_1").status, "failed")
            self.assertEqual(self.uow.contacts.get("contact_1").status, "waiting_retry")
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 1)

        asyncio.run(scenario())

    def test_invalid_failure_event_does_not_stop_healthy_channel(self):
        async def scenario():
            self.use_case.claim("call_1")
            gateway = AsyncMock()
            runtime = AdapterMediaRuntime(lambda: self.uow, self.codec, gateway, "ws://unused", "token")
            with self.assertRaises(Exception) as caught:
                await runtime.fail_session(
                    "call_1", 2, "agent-test", NOW, "agent:call_1:2:failed", {},
                )
            self.assertEqual(caught.exception.code, "STALE_CLAIM_GENERATION")
            gateway.channel_exists.assert_not_called()
            gateway.kill_channel.assert_not_called()
            self.assertEqual(self.uow.calls.get("call_1").status, "answered")

        asyncio.run(scenario())

    def test_hangup_events_preserve_pending_failure_and_wait_for_destroy(self):
        self.use_case.claim("call_1")
        self.uow.session.get(OutboundTaskModel, "task_1").retry_policy_json = {
            "max_retries": 1, "retry_intervals_sec": [60],
            "retry_on": ["AI_PROVIDER_FAILED"],
        }
        self.uow.sessions.mark_failure_pending(
            "call_1", 1, "AI_PROVIDER_FAILED", "provider failed", "ADAPTER_MEDIA_FAILED",
        )
        self.uow.commit()
        common = {
            "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "raw_hangup_cause": "NORMAL_CLEARING",
        }
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            **common, event_type="CHANNEL_HANGUP_COMPLETE", event_sequence=1,
        )
        self.assertEqual(self.uow.calls.get("call_1").status, "answered")
        self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            **common, event_type="CHANNEL_DESTROY", event_sequence=2,
        )
        call = self.uow.calls.get("call_1")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.result_code, "AI_PROVIDER_FAILED")
        self.assertEqual(self.uow.contacts.get("contact_1").status, "waiting_retry")


class SessionRegistryTests(unittest.TestCase):
    def test_slot_is_held_until_cleanup_and_old_generations_are_rejected(self):
        async def scenario():
            registry = SessionSlotRegistry()
            slot = await registry.attach("call_1", 1)
            with self.assertRaises(SessionSlotError):
                await registry.attach("call_1", 1)
            with self.assertRaises(SessionSlotError):
                await registry.attach("call_1", 2)
            await registry.release(slot)
            second = await registry.attach("call_1", 2)
            with self.assertRaises(SessionSlotError):
                await registry.attach("call_1", 1)
            await registry.release(second)
            self.assertFalse(await registry.has_slot("call_1"))

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
