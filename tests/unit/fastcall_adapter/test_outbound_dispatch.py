import asyncio
import datetime
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall_adapter.api.app import create_app
from fastcall_adapter.application.call_checks import CallCheckUseCase
from fastcall_adapter.application.cells import CellRegistrationError
from fastcall_core.application.call_events import AgentSessionUseCase
from fastcall_adapter.application.dispatch import DispatchService
from fastcall_adapter.application.ownership import AdapterOwnershipService
from fastcall_adapter.application.telephony_events import FreeSwitchEventPump, FreeSwitchEventService
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_adapter.infrastructure.dispatch_repository import SqlAlchemyDispatchRepository
from fastcall_adapter.infrastructure.telephony_repository import SqlAlchemyTelephonyRepository
from fastcall_adapter.settings import Settings, result_changed_events_enabled
from fastcall_core.infrastructure.orm import Base, RobotAppModel, RobotAppVersionModel
from fastcall_core.infrastructure.routing_orm import (
    AdapterCellModel, SipTrunkHealthModel, SipTrunkModel, TenantTrunkGrantModel,
)
from fastcall_core.infrastructure.outbound_orm import (
    CallEventModel, OutboundCallModel, OutboundTaskModel, SchedulerStateModel,
)
from fastcall_core.infrastructure.outbound_orm import WebhookEndpointModel
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall_core.infrastructure.crypto import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall_core.domain.errors import RobotConfigError
from tests.unit.fastcall.fixtures import valid_config
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class FakeGateway:
    def __init__(self, fail=False, fail_capability=None):
        self.fail = fail
        self.fail_capability = fail_capability
        self.originate_calls = []
        self.probe_calls = []

    async def health_check(self, capability=None):
        if capability == self.fail_capability:
            raise TimeoutError("capability unavailable")
        return True

    async def channel_exists(self, channel_uuid):
        return False

    async def probe_gateway(self, code, register=True):
        self.probe_calls.append(code)
        if self.fail_capability == "sip":
            raise TimeoutError("capability unavailable")
        return {"registration_state": "reged"}

    async def originate(self, **kwargs):
        self.originate_calls.append(kwargs)
        if self.fail:
            raise TimeoutError("originate timeout")
        return {"uuid": kwargs["origination_uuid"], "job_uuid": "job-1"}


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.hmac = PhoneHmac({"v1": b"h" * 32}, "v1")
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.uow.session.add(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(SchedulerStateModel(
            id=1, max_concurrent_calls=50, calls_per_minute=60,
            quota_version=1, updated_at=NOW,
        ))
        self._create_robot()
        task = task_record()
        self.uow.tasks.add(task)
        contact = contact_record()
        contact.phone_ciphertext = self.codec.encrypt("+15550000001")
        contact.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(contact)
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        self._enable_route()
        self.uow.commit()
        self.uow.close()
        self.uow = SqlAlchemyAdapterUnitOfWork(
            self.sessions(), result_changed_enabled=result_changed_events_enabled
        )

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _create_robot(self):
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

    def _service(self, gateway):
        return DispatchService(
            lambda: SqlAlchemyAdapterUnitOfWork(
                self.sessions(), result_changed_enabled=result_changed_events_enabled
            ), gateway, self.codec, self.hmac,
            clock=lambda: NOW, adapter_boot_id="boot-1",
        )

    def _move_call_to_unknown(self):
        from fastcall_core.infrastructure.outbound_orm import OutboundCallModel, OutboundTaskModel

        async def scenario():
            await self._service(FakeGateway(fail=True)).dispatch("call_1")

        asyncio.run(scenario())
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.check_deadline_at = NOW - datetime.timedelta(seconds=1)
        self.uow.commit()
        asyncio.run(CallCheckUseCase(self.uow).expire_checks())

    def _revise_unknown_with_late_terminal(self):
        self._move_call_to_unknown()
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=2, raw_hangup_cause="NO_ANSWER",
        )

    def _enable_route(self):
        if self.uow.session.get(SipTrunkModel, "route-1") is not None:
            call = self.uow.session.get(OutboundCallModel, "call_1")
            if call is not None and call.trunk_id is None:
                call.trunk_id = "route-1"
                self.uow.commit()
            return
        self.uow.session.add(SipTrunkModel(
            id="route-1", organization_id="org_default", code="route-a",
            display_name="Route A", provider="test", destination_prefix="1",
            admin_status="enabled", max_concurrent_calls=1, calls_per_minute=60,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(TenantTrunkGrantModel(
            id="grant-1", tenant_id="tenant_default", trunk_id="route-1",
            status="enabled", max_concurrent_calls=1, calls_per_minute=60,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=NOW, updated_at=NOW, created_by="test",
        ))
        self.uow.session.add(SipTrunkHealthModel(
            trunk_id="route-1", inventory_present=True, health_state="healthy",
            registration_state="reged", observed_at=NOW, last_success_at=NOW,
            last_failure_at=None, consecutive_failures=0, consecutive_successes=2,
            last_error_code=None, unhealthy_reason="none", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
            apply_state="applied", applied_config_revision=1,
            health_observed_config_revision=1,
        ))
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.trunk_id = "route-1"
        self.uow.commit()

    def test_routed_dispatch_uses_selected_gateway_and_advances_route_hot_state(self):
        self._enable_route()

        async def scenario():
            gateway = FakeGateway()
            result = await self._service(gateway).dispatch("call_1")
            self.assertEqual(result["dispatch"], "started")
            self.assertEqual(gateway.probe_calls, ["route-a"])
            self.assertEqual(gateway.originate_calls[0]["gateway"], "route-a")
            call = self.uow.calls.get("call_1")
            self.assertEqual(call.adapter_owner_epoch, 1)
            self.assertIsNotNone(call.adapter_owner_lease_until)
            self.assertIsNotNone(call.originate_deadline_at)
            self.assertEqual(call.dial_phase, "acknowledged")
            trunk = self.uow.session.get(SipTrunkModel, "route-1")
            grant = self.uow.session.get(TenantTrunkGrantModel, "grant-1")
            self.assertEqual(trunk.next_dial_at, NOW + datetime.timedelta(seconds=1))
            self.assertEqual(grant.next_dial_at, NOW + datetime.timedelta(seconds=1))

        asyncio.run(scenario())

    def test_legacy_owner_adoption_and_expired_takeover_preserve_business_version(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "talking"
        call.dial_requested_at = NOW
        call.adapter_boot_id = "old-boot"
        call.adapter_owner_epoch = 0
        call.adapter_owner_lease_until = None
        call.state_version = 7
        self.uow.commit()
        service = AdapterOwnershipService(
            lambda: SqlAlchemyAdapterUnitOfWork(
                self.sessions(), result_changed_enabled=result_changed_events_enabled
            ),
            "new-boot",
        )

        initialized = service.initialize()
        self.uow.session.expire_all()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(initialized["adopted"], ["call_1"])
        self.assertEqual(call.adapter_boot_id, "new-boot")
        self.assertEqual(call.adapter_owner_epoch, 1)
        self.assertIsNotNone(call.adapter_owner_lease_until)
        self.assertEqual(call.state_version, 7)

        call.adapter_owner_lease_until = NOW - datetime.timedelta(days=365)
        self.uow.commit()
        taken_over = service.run_once()
        self.uow.session.expire_all()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(taken_over["taken_over"], ["call_1"])
        self.assertEqual(call.adapter_owner_epoch, 2)
        self.assertEqual(call.state_version, 7)

        renewed = service.run_once()
        self.uow.session.expire_all()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(renewed["renewed"], 1)
        self.assertEqual(call.adapter_owner_epoch, 2)
        self.assertEqual(call.state_version, 7)

    def test_owner_recovery_is_scoped_to_cell_and_freeswitch_incarnation(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        values = {column.name: getattr(call, column.name) for column in OutboundCallModel.__table__.columns}
        values.update(
            id="call-other", origination_uuid="origin-other", call_no=2,
            cell_id="cell-b", freeswitch_instance_id="fs-b",
        )
        call.status = "talking"
        call.dial_requested_at = NOW
        call.adapter_owner_epoch = 0
        call.freeswitch_instance_id = "fs-a"
        self.uow.session.add(OutboundCallModel(**values))
        self.uow.commit()
        service = AdapterOwnershipService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), "new-boot",
            cell_id="cell-default", freeswitch_instance_id="fs-a",
        )

        result = service.initialize()
        self.assertEqual(result["adopted"], ["call_1"])
        other = self.uow.session.get(OutboundCallModel, "call-other")
        self.assertEqual(other.adapter_owner_epoch, 0)
        self.assertEqual(other.adapter_boot_id, None)

    def test_app_quota_allows_last_slot_and_advances_pacing_once(self):
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 1
        app.calls_per_minute = 60
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            result = await self._service(gateway).dispatch("call_1")
            self.assertEqual(result["dispatch"], "started")
            self.assertEqual(len(gateway.originate_calls), 1)

        asyncio.run(scenario())
        self.uow.session.refresh(app)
        self.assertEqual(app.next_dial_at, NOW + datetime.timedelta(seconds=1))
        self.assertEqual(app.quota_version, 1)

    def test_app_capacity_rejects_excess_reserved_call_without_originate(self):
        existing = self.uow.session.get(OutboundCallModel, "call_1")
        values = {
            column.name: getattr(existing, column.name)
            for column in OutboundCallModel.__table__.columns
        }
        values.update(
            id="active-other", origination_uuid="origin-other", call_no=2,
            status="talking", dial_requested_at=NOW,
        )
        self.uow.session.add(OutboundCallModel(**values))
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 1
        app.calls_per_minute = 60
        trunk = self.uow.session.get(SipTrunkModel, "route-1")
        trunk.max_concurrent_calls = 10
        grant = self.uow.session.get(TenantTrunkGrantModel, "grant-1")
        grant.max_concurrent_calls = 10
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as caught:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(caught.exception.code, "APP_CAPACITY_EXCEEDED")
            self.assertEqual(gateway.originate_calls, [])

        asyncio.run(scenario())
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

    def test_app_rate_limit_releases_reservation_without_business_retry(self):
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 10
        app.calls_per_minute = 60
        app.next_dial_at = NOW + datetime.timedelta(seconds=1)
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as caught:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(caught.exception.code, "APP_RATE_LIMITED")
            self.assertEqual(gateway.originate_calls, [])

        asyncio.run(scenario())
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "pending")
        self.assertEqual(contact.retry_count, 0)
        call = self.uow.calls.get("call_1")
        self.assertIsNone(call.dial_requested_at)
        self.assertEqual(call.failure_code, "APP_RATE_LIMITED")
        self.assertEqual(call.termination_reason, "DIAL_PRECHECK_FAILED")

    def test_app_mode_skips_task_pacing_but_updates_dispatch_recency(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.quota_mode = "app"
        task.max_concurrent_calls = None
        task.calls_per_minute = None
        task.next_dial_at = NOW + datetime.timedelta(days=1)
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 10
        app.calls_per_minute = 60
        self.uow.commit()

        async def scenario():
            result = await self._service(FakeGateway()).dispatch("call_1")
            self.assertEqual(result["dispatch"], "started")

        asyncio.run(scenario())
        self.uow.session.refresh(task)
        self.assertEqual(task.last_dispatched_at, NOW)
        self.assertEqual(task.next_dial_at, NOW + datetime.timedelta(days=1))

    def test_app_mode_requires_quota_at_final_dispatch(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.quota_mode = "app"
        task.max_concurrent_calls = None
        task.calls_per_minute = None
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as caught:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(caught.exception.code, "APP_QUOTA_REQUIRED")
            self.assertEqual(gateway.originate_calls, [])

        asyncio.run(scenario())
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

    def test_app_ownership_mismatch_never_originates(self):
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.tenant_id = "tenant_other"
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as caught:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(caught.exception.code, "ROBOT_DISABLED")
            self.assertEqual(gateway.originate_calls, [])

        asyncio.run(scenario())
        self.assertIsNone(self.uow.calls.get("call_1").dial_requested_at)
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

    def test_dispatch_uses_current_database_global_quota(self):
        state = self.uow.session.get(SchedulerStateModel, 1)
        state.max_concurrent_calls = 7
        state.calls_per_minute = 120
        self.uow.commit()

        async def scenario():
            service = self._service(FakeGateway())
            result = await service.dispatch("call_1")
            self.assertEqual(result["dispatch"], "started")

        asyncio.run(scenario())
        self.uow.session.refresh(state)
        self.assertEqual(state.next_dial_at, NOW + datetime.timedelta(seconds=0.5))

    def test_uninitialized_global_quota_fails_closed(self):
        state = self.uow.session.get(SchedulerStateModel, 1)
        state.max_concurrent_calls = None
        state.calls_per_minute = None
        state.quota_version = 0
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as caught:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(caught.exception.code, "GLOBAL_QUOTA_UNINITIALIZED")
            self.assertEqual(gateway.originate_calls, [])

        asyncio.run(scenario())
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")

    def test_dispatch_rejects_recent_authorized_call_at_global_rate_limit(self):
        existing = self.uow.session.get(OutboundCallModel, "call_1")
        values = {column.name: getattr(existing, column.name) for column in OutboundCallModel.__table__.columns}
        values.update(id="authorized-other", origination_uuid="origin-other", call_no=2, status="succeeded", dial_requested_at=NOW - datetime.timedelta(seconds=1))
        self.uow.session.add(OutboundCallModel(**values))
        self.uow.commit()

        async def scenario():
            service = self._service(FakeGateway())
            self.uow.session.get(SchedulerStateModel, 1).calls_per_minute = 1
            self.uow.commit()
            with self.assertRaisesRegex(RobotConfigError, "Global dial rate limit is active"):
                await service.dispatch("call_1")

        asyncio.run(scenario())

    def test_routed_dispatch_releases_stale_route_without_business_retry(self):
        self._enable_route()
        self.uow.session.get(SipTrunkHealthModel, ("cell-default", "route-1")).observed_at = (
            NOW - datetime.timedelta(seconds=31)
        )
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError):
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(gateway.originate_calls, [])
            self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)
            self.assertIsNone(self.uow.calls.get("call_1").dial_requested_at)

        asyncio.run(scenario())

    def test_recovery_answer_marks_probe_healthy_and_releases_lease(self):
        self._enable_route()
        health = self.uow.session.get(SipTrunkHealthModel, ("cell-default", "route-1"))
        health.health_state = "recovering"
        health.unhealthy_reason = "dial_technical"
        health.recovering_probe_call_id = "call_1"
        health.probe_lease_until = NOW + datetime.timedelta(seconds=60)
        self.uow.commit()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_ANSWER", event_sequence=91,
        )
        self.assertEqual(health.health_state, "healthy")
        self.assertEqual(health.unhealthy_reason, "none")
        self.assertIsNone(health.recovering_probe_call_id)
        self.assertIsNone(health.probe_lease_until)

    def test_technical_terminal_event_marks_pending_failover_without_dispatching_child(self):
        self._enable_route()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=90,
            raw_hangup_cause="SERVICE_UNAVAILABLE", raw_sip_status="503",
        )
        contact = self.uow.contacts.get("contact_1")
        call = self.uow.calls.get("call_1")
        self.assertEqual(contact.status, "pending_failover")
        self.assertEqual(contact.pending_failover_from_call_id, "call_1")
        self.assertEqual(contact.retry_count, 0)
        self.assertEqual(call.failover_reason, "SERVICE_UNAVAILABLE")
        self.assertEqual(call.raw_sip_status, "503")
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 1)

    def test_hangup_complete_waits_for_destroy_and_counts_technical_failure_once(self):
        self._enable_route()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        common = {
            "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "raw_hangup_cause": "SERVICE_UNAVAILABLE", "raw_sip_status": "503",
        }
        service.handle(**common, event_type="CHANNEL_HANGUP_COMPLETE", event_sequence=1)
        call = self.uow.calls.get("call_1")
        contact = self.uow.contacts.get("contact_1")
        health = self.uow.session.get(SipTrunkHealthModel, ("cell-default", "route-1"))
        self.assertEqual(call.status, "dialing")
        self.assertEqual(call.raw_hangup_cause, "SERVICE_UNAVAILABLE")
        self.assertEqual(call.raw_sip_status, "503")
        self.assertEqual(contact.status, "calling")
        self.assertEqual(contact.active_call_id, "call_1")
        self.assertEqual(health.recent_distinct_failure_call_count, 0)

        destroy = {**common, "raw_hangup_cause": "", "raw_sip_status": "  "}
        service.handle(**destroy, event_type="CHANNEL_DESTROY", event_sequence=2)
        call = self.uow.calls.get("call_1")
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.raw_hangup_cause, "SERVICE_UNAVAILABLE")
        self.assertEqual(call.raw_sip_status, "503")
        self.assertEqual(contact.status, "pending_failover")
        self.assertEqual(health.recent_distinct_failure_call_count, 1)

    def test_destroy_does_not_replace_existing_terminal_facts(self):
        self._enable_route()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        common = {
            "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
        }
        service.handle(
            **common, event_type="CHANNEL_HANGUP_COMPLETE", event_sequence=1,
            raw_hangup_cause="SERVICE_UNAVAILABLE", raw_sip_status="503",
        )
        service.handle(
            **common, event_type="CHANNEL_DESTROY", event_sequence=2,
            raw_hangup_cause="NORMAL_CLEARING", raw_sip_status=None,
        )
        call = self.uow.calls.get("call_1")
        contact = self.uow.contacts.get("contact_1")
        health = self.uow.session.get(SipTrunkHealthModel, ("cell-default", "route-1"))
        self.assertEqual(call.raw_hangup_cause, "SERVICE_UNAVAILABLE")
        self.assertEqual(call.raw_sip_status, "503")
        self.assertEqual(contact.status, "pending_failover")
        self.assertEqual(health.recent_distinct_failure_call_count, 1)

    def test_progress_media_moves_dialing_to_ringing(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        result = FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1",
            event_type="CHANNEL_PROGRESS_MEDIA", event_sequence=1, occurred_at=NOW,
        )
        call = self.uow.calls.get("call_1")
        self.assertEqual(result["ack"], "processed")
        self.assertEqual(call.status, "ringing")
        self.assertEqual(call.ringing_at, NOW)
        self.assertEqual(call.dial_phase, "acknowledged")

    def test_replay_without_stable_occurrence_time_is_duplicate(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        for sequence in (1, None):
            with self.subTest(sequence=sequence):
                common = {
                    "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
                    "origination_uuid": "origin_1", "fastcall_call_id": "call_1",
                    "event_type": "CHANNEL_PROGRESS", "event_sequence": sequence,
                }
                first = service.handle(**common, occurred_at=NOW)
                replay = service.handle(
                    **common, occurred_at=NOW + datetime.timedelta(seconds=1)
                )
                self.assertEqual(first["ack"], "processed")
                self.assertEqual(replay["ack"], "duplicate")

    def test_event_from_another_freeswitch_incarnation_is_observed_not_applied(self):
        async def scenario():
            service = self._service(FakeGateway())
            service.freeswitch_instance_id = "fs-a"
            await service.dispatch("call_1")

        asyncio.run(scenario())
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.cell_id = "cell-default"
        call.freeswitch_instance_id = "fs-a"
        self.uow.commit()
        result = FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-b", stream_epoch="fs-b", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_ANSWER", event_sequence=1, source_timestamp="1",
            owner_boot_id="boot-1", cell_id="cell-default", freeswitch_instance_id="fs-a",
        )
        self.assertEqual(result["ack"], "observed")
        self.uow.session.expire_all()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.status, "dialing")
        event = self.uow.telephony.get_call_event("freeswitch", result["event_id"])
        self.assertEqual(event.process_status, "observed")

    def test_non_owner_observes_and_owner_applies_duplicate_with_stable_identity(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        arguments = {
            "instance_id": "fs-core-1", "stream_epoch": "fs-core-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "source_timestamp": "1767225600000000", "event_type": "CHANNEL_ANSWER",
            "event_sequence": 1, "owner_boot_id": "boot-2",
        }
        observed = service.handle(**arguments)
        self.assertEqual(observed["ack"], "observed")
        self.assertEqual(self.uow.calls.get("call_1").status, "dialing")
        event = self.uow.telephony.get_call_event("freeswitch", observed["event_id"])
        self.assertEqual(event.process_status, "observed")

        applied = service.handle(**{**arguments, "owner_boot_id": "boot-1"})
        self.assertEqual(applied["ack"], "awaiting_media")
        self.assertEqual(self.uow.calls.get("call_1").status, "answered")
        event = self.uow.telephony.get_call_event("freeswitch", applied["event_id"])
        self.assertEqual(event.process_status, "observed")
        self.uow.telephony.mark_event_processed(event.id, "boot-1", NOW)
        self.uow.commit()
        duplicate = service.handle(**{**arguments, "owner_boot_id": "boot-3"})
        self.assertEqual(duplicate["ack"], "duplicate")
        self.assertEqual(
            self.uow.session.query(CallEventModel).filter_by(source="freeswitch").count(), 1
        )

    def test_failed_application_is_retried_by_owner_event_pump(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        arguments = {
            "instance_id": "fs-core-1", "stream_epoch": "fs-core-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "source_timestamp": "1767225600000000", "event_type": "CHANNEL_ANSWER",
            "event_sequence": 1, "owner_boot_id": "boot-1",
        }
        with patch.object(
            SqlAlchemyTelephonyRepository, "apply_channel_event", side_effect=RuntimeError("failed")
        ):
            with self.assertRaises(RuntimeError):
                FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(**arguments)
        event = self.uow.session.query(CallEventModel).filter_by(source="freeswitch").one()
        self.assertEqual(event.process_status, "observed")
        self.assertEqual(event.process_attempts, 1)
        self.assertEqual(self.uow.calls.get("call_1").status, "dialing")

        factory = lambda: SqlAlchemyAdapterUnitOfWork(
            self.sessions(), result_changed_enabled=result_changed_events_enabled
        )
        failed_callback = AsyncMock(side_effect=CellRegistrationError("lost"))
        failing_pump = FreeSwitchEventPump(
            factory, "boot-1", clock=lambda: NOW + datetime.timedelta(seconds=3),
            on_processed=failed_callback,
        )
        self.assertEqual(asyncio.run(failing_pump.run_once()), [])
        self.uow.session.expire_all()
        self.assertEqual(event.process_status, "observed")

        from fastcall_adapter.main import _mark_media_event_processed

        async def acknowledge(event, result):
            _mark_media_event_processed(factory, result["event_id"], "boot-1")

        on_processed = AsyncMock(side_effect=acknowledge)
        pump = FreeSwitchEventPump(
            factory,
            "boot-1", clock=lambda: NOW + datetime.timedelta(seconds=3),
            on_processed=on_processed,
        )
        self.assertEqual(asyncio.run(pump.run_once()), [event.id])
        on_processed.assert_awaited_once()
        self.uow.session.expire_all()
        self.assertEqual(self.uow.calls.get("call_1").status, "answered")
        self.assertEqual(event.process_status, "processed")

    def test_poison_event_is_dead_without_releasing_contact(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        arguments = {
            "instance_id": "fs-core-1", "stream_epoch": "fs-core-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "source_timestamp": "1767225600000000", "event_type": "CHANNEL_DESTROY",
            "event_sequence": 1, "owner_boot_id": "boot-1",
        }
        with patch.object(
            SqlAlchemyTelephonyRepository, "apply_channel_event", side_effect=RuntimeError("failed")
        ):
            with self.assertRaises(RuntimeError):
                FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(**arguments)
            event = self.uow.session.query(CallEventModel).filter_by(source="freeswitch").one()
            event.process_attempts = 9
            self.uow.commit()
            with self.assertRaises(RuntimeError):
                FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(**arguments)
        self.assertEqual(event.process_status, "dead")
        self.assertEqual(self.uow.calls.get("call_1").status, "dialing")
        self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
        result = FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(**arguments)
        self.assertEqual(result["ack"], "dead")

    def test_duplicate_dispatch_and_restart_never_resend_originate(self):
        async def scenario():
            gateway = FakeGateway()
            service = self._service(gateway)
            first = await service.dispatch("call_1")
            second = await service.dispatch("call_1")
            self.assertEqual(first["dispatch"], "started")
            self.assertEqual(second["dispatch"], "already_started")
            restarted = self._service(gateway)
            restarted.adapter_boot_id = "boot-2"
            recovered = await restarted.dispatch("call_1")
            self.assertEqual(recovered["dispatch"], "checking")
            self.assertEqual(len(gateway.originate_calls), 1)
            call = self.uow.calls.get("call_1")
            self.assertEqual(call.dial_requested_at, NOW)
            self.assertIsNotNone(call.dial_acknowledged_at)
            self.assertIn("call_1", service._contexts)
            await service.discard_context("call_1")
            self.assertNotIn("call_1", service._contexts)

        asyncio.run(scenario())

    def test_lifecycle_drain_rejects_reserved_call_before_probe_or_originate(self):
        gateway = FakeGateway()
        dispatcher = self._service(gateway)
        dispatcher.cell_registration = SimpleNamespace(
            registration_epoch=1, lifecycle_lock=asyncio.Lock()
        )
        self.uow.session.add(AdapterCellModel(
            id="cell-default", dispatch_url="http://adapter:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-1", registration_epoch=1,
            freeswitch_instance_id=None, lifecycle_drain_epoch=1,
            lifecycle_drain_boot_id="boot-1", created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            with self.assertRaises(RobotConfigError) as caught:
                await dispatcher.dispatch("call_1")
            self.assertEqual(caught.exception.code, "CELL_NOT_ACCEPTING")

        asyncio.run(scenario())
        self.assertEqual(self.uow.calls.get("call_1").status, "cancelled")
        self.assertIsNone(self.uow.calls.get("call_1").dial_requested_at)
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
        self.assertIsNone(self.uow.contacts.get("contact_1").active_call_id)
        self.assertEqual(gateway.probe_calls, [])
        self.assertEqual(gateway.originate_calls, [])

    def test_originate_holds_lifecycle_lock_against_drain(self):
        gateway = FakeGateway()
        dispatcher = self._service(gateway)
        dispatcher.cell_registration = SimpleNamespace(
            registration_epoch=1, lifecycle_lock=asyncio.Lock(),
            assert_current=AsyncMock(),
        )
        self.uow.session.add(AdapterCellModel(
            id="cell-default", dispatch_url="http://adapter:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-1", registration_epoch=1,
            freeswitch_instance_id=None, created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()
        dispatcher._assert_accepting(self.uow)
        cell = self.uow.session.get(AdapterCellModel, "cell-default")
        self.assertEqual(
            (cell.adapter_boot_id, cell.registration_epoch, cell.freeswitch_instance_id),
            (dispatcher.adapter_boot_id, 1, dispatcher.freeswitch_instance_id),
        )
        original = gateway.originate

        async def originate(**kwargs):
            self.assertTrue(dispatcher.cell_registration.lifecycle_lock.locked())
            return await original(**kwargs)

        gateway.originate = originate
        result = asyncio.run(dispatcher.dispatch("call_1"))
        self.assertEqual(result["dispatch"], "started")
        self.assertFalse(dispatcher.cell_registration.lifecycle_lock.locked())

    def test_wrong_cell_dispatch_is_409_without_state_or_esl_side_effects(self):
        gateway = FakeGateway()
        dispatcher = self._service(gateway)
        dispatcher.cell_id = "cell-b"
        dispatcher.freeswitch_instance_id = "fs-b"
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.cell_id = "cell-a"
        call.freeswitch_instance_id = "fs-a"
        self.uow.commit()
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            admin_token="admin-token", adapter_token="adapter-token",
            agent_token="agent-token", media_token="media-token",
        )
        app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyAdapterUnitOfWork(
                self.sessions(), result_changed_enabled=result_changed_events_enabled
            ),
            secret_codec=self.codec, phone_hmac=self.hmac,
            freeswitch_gateway=gateway, validate_startup=False, dispatcher=dispatcher,
        )
        client = TestClient(app)
        for status in ("reserved", "dialing"):
            with self.subTest(status=status):
                call = self.uow.session.get(OutboundCallModel, "call_1")
                call.status = status
                call.dial_requested_at = NOW if status == "dialing" else None
                self.uow.commit()
                expected_version = call.state_version
                response = client.post(
                    "/internal/v1/calls/call_1/dispatch",
                    headers={"Authorization": "Bearer adapter-token"},
                )
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["error"]["code"], "CALL_CELL_MISMATCH")
                self.uow.session.expire_all()
                unchanged = self.uow.session.get(OutboundCallModel, "call_1")
                self.assertEqual(unchanged.status, status)
                self.assertEqual(unchanged.state_version, expected_version)
                self.assertEqual(self.uow.contacts.get("contact_1").active_call_id, "call_1")
                self.assertEqual(gateway.originate_calls, [])
                self.assertEqual(gateway.probe_calls, [])

    def test_cell_loss_before_originate_fails_without_unknown_or_channel(self):
        gateway = FakeGateway()
        gateway.kill_channel = AsyncMock()
        dispatcher = self._service(gateway)
        dispatcher.cell_registration = SimpleNamespace(
            assert_current=AsyncMock(side_effect=CellRegistrationError("lost")),
            lifecycle_lock=asyncio.Lock(),
        )

        async def scenario():
            with self.assertRaises(RobotConfigError) as caught:
                await dispatcher.dispatch("call_1")
            self.assertEqual(caught.exception.code, "CALL_NOT_OWNER")

        asyncio.run(scenario())
        self.assertEqual(gateway.originate_calls, [])
        gateway.kill_channel.assert_not_called()
        call = self.uow.calls.get("call_1")
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.result_code, "ADAPTER_CELL_LOST")
        self.assertEqual(contact.status, "failed")
        self.assertIsNone(contact.active_call_id)

    def test_cell_loss_after_originate_stops_channel_and_enters_checking(self):
        gateway = FakeGateway()
        gateway.kill_channel = AsyncMock()
        dispatcher = self._service(gateway)
        dispatcher.cell_registration = SimpleNamespace(
            assert_current=AsyncMock(side_effect=[None, CellRegistrationError("lost")]),
            lifecycle_lock=asyncio.Lock(),
        )

        async def scenario():
            result = await dispatcher.dispatch("call_1")
            self.assertEqual(result["dispatch"], "checking")

        asyncio.run(scenario())
        self.assertEqual(len(gateway.originate_calls), 1)
        gateway.kill_channel.assert_awaited_once_with("origin_1", "NORMAL_CLEARING")
        self.assertEqual(self.uow.calls.get("call_1").status, "checking")
        self.assertEqual(self.uow.contacts.get("contact_1").active_call_id, "call_1")

    def test_cell_loss_after_ringing_does_not_regress_or_raise(self):
        gateway = FakeGateway()
        gateway.kill_channel = AsyncMock()
        original_originate = gateway.originate

        async def originate_and_progress(**kwargs):
            response = await original_originate(**kwargs)
            with self.sessions() as session:
                call = session.get(OutboundCallModel, "call_1")
                call.status = "ringing"
                session.commit()
            return response

        gateway.originate = originate_and_progress
        dispatcher = self._service(gateway)
        dispatcher.cell_registration = SimpleNamespace(
            assert_current=AsyncMock(side_effect=[None, CellRegistrationError("lost")]),
            lifecycle_lock=asyncio.Lock(),
        )

        async def scenario():
            result = await dispatcher.dispatch("call_1")
            self.assertEqual(result["dispatch"], "checking")

        asyncio.run(scenario())
        gateway.kill_channel.assert_awaited_once_with("origin_1", "NORMAL_CLEARING")
        self.assertEqual(self.uow.calls.get("call_1").status, "ringing")
        self.assertEqual(self.uow.contacts.get("contact_1").active_call_id, "call_1")

    def test_sip_disabled_rejects_formal_dispatch_before_originate(self):
        async def scenario():
            gateway = FakeGateway()
            service = self._service(gateway)
            service.sip_enabled = False
            with self.assertRaises(RobotConfigError) as error:
                await service.dispatch("call_1")
            self.assertEqual(error.exception.code, "SIP_NOT_CONFIGURED")
            self.assertEqual(gateway.originate_calls, [])
            self.assertIsNone(self.uow.calls.get("call_1").dial_requested_at)

        asyncio.run(scenario())

    def test_legacy_mock_origin_never_uses_sip_originate(self):
        from fastcall_core.infrastructure.outbound_orm import OutboundTaskModel

        self.uow.session.get(OutboundTaskModel, "task_1").origin = "mock_call"
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as error:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(error.exception.code, "MOCK_CALL_DISABLED")
            self.assertEqual(gateway.originate_calls, [])
            self.assertEqual(self.uow.calls.get("call_1").result_code, "MOCK_CALL_DISABLED")

        asyncio.run(scenario())

    def test_dynamic_sip_failure_is_not_reported_as_success(self):
        async def scenario():
            gateway = FakeGateway(fail_capability="sip")
            with self.assertRaises(RobotConfigError) as error:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(error.exception.code, "SIP_UNAVAILABLE")
            self.assertEqual(gateway.originate_calls, [])
            self.assertIsNone(self.uow.calls.get("call_1").dial_requested_at)

        asyncio.run(scenario())

    def test_originate_timeout_enters_checking_without_retry(self):
        async def scenario():
            gateway = FakeGateway(fail=True)
            with self.assertLogs("fastcall_adapter.application.dispatch", level="WARNING") as logs:
                result = await self._service(gateway).dispatch("call_1")
            self.assertIn("call_1", "\n".join(logs.output))
            self.assertEqual(result["dispatch"], "checking")
            self.assertEqual(len(gateway.originate_calls), 1)
            call = self.uow.calls.get("call_1")
            self.assertEqual(call.status, "checking")
            self.assertEqual(call.result_code, "ORIGINATE_RESULT_UNKNOWN")
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

        asyncio.run(scenario())

    def test_deadlock_retries_authorization_without_duplicate_originate(self):
        original = SqlAlchemyDispatchRepository.authorize
        calls = 0

        def flaky_authorize(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("deadlock", {}, Exception(1213, "deadlock"))
            return original(self, *args, **kwargs)

        async def scenario():
            gateway = FakeGateway()
            with patch.object(
                SqlAlchemyDispatchRepository, "authorize", flaky_authorize
            ), patch(
                "fastcall_core.application.lock_retry.asyncio.sleep", new_callable=AsyncMock
            ):
                result = await self._service(gateway).dispatch("call_1")
            self.assertEqual(result["dispatch"], "started")
            self.assertEqual(len(gateway.originate_calls), 1)
            self.assertEqual(calls, 2)
            self.assertEqual(self.uow.calls.get("call_1").status, "dialing")

        asyncio.run(scenario())

    def test_temporary_blacklist_final_gate_releases_without_terminal_failure(self):
        from fastcall_core.infrastructure.outbound_orm import CallBlacklistModel
        self.uow.session.add(CallBlacklistModel(
            id="block-temporary", phone_ciphertext=b"secret", encryption_key_version="v1",
            phone_hmac=self.hmac.sign("+15550000001"), hmac_key_version="v1",
            source="test", reason=None, effective_at=NOW,
            expires_at=NOW + datetime.timedelta(seconds=60),
            created_by="test", created_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError) as caught:
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(caught.exception.code, "CALL_BLACKLISTED_TEMPORARY")
            self.assertEqual(gateway.originate_calls, [])

        asyncio.run(scenario())
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "pending")
        self.assertEqual(contact.result_revision, 0)
        self.assertEqual(contact.retry_count, 0)

    def test_blacklist_final_gate_blocks_originate(self):
        from fastcall_core.infrastructure.outbound_orm import CallBlacklistModel
        self.uow.session.add(CallBlacklistModel(
            id="block_1", phone_ciphertext=b"secret", encryption_key_version="v1",
            phone_hmac=self.hmac.sign("+15550000001"), hmac_key_version="v1",
            source="test", reason=None, effective_at=NOW, expires_at=None,
            created_by="test", created_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            gateway = FakeGateway()
            with self.assertRaises(RobotConfigError):
                await self._service(gateway).dispatch("call_1")
            self.assertEqual(gateway.originate_calls, [])
            self.assertEqual(self.uow.contacts.get("contact_1").status, "failed")
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

        asyncio.run(scenario())

    def test_telephony_events_answer_and_hangup_before_ready(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        common = {
            "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
        }
        service.handle(**common, event_type="CHANNEL_PROGRESS", event_sequence=1)
        service.handle(**common, event_type="CHANNEL_ANSWER", event_sequence=2)
        self.assertEqual(self.uow.calls.get("call_1").status, "answered")
        service.handle(
            **common, event_type="CHANNEL_DESTROY", event_sequence=3,
            raw_hangup_cause="NORMAL_CLEARING",
        )
        call = self.uow.calls.get("call_1")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.result_code, "AGENT_READY_TIMEOUT")
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

    def test_no_answer_schedules_retry_and_destroy_is_idempotent(self):
        from fastcall_core.infrastructure.outbound_orm import OutboundTaskModel, WebhookDeliveryModel
        self.uow.session.add(WebhookEndpointModel(
            id="ep_2", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        arguments = {
            "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "event_type": "CHANNEL_DESTROY", "event_sequence": 4,
            "raw_hangup_cause": "NO_ANSWER",
        }
        service.handle(**arguments)
        duplicate = service.handle(**arguments)
        self.assertEqual(duplicate["ack"], "duplicate")
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "waiting_retry")
        self.assertEqual(contact.retry_count, 1)
        self.assertEqual(contact.next_call_at, NOW + datetime.timedelta(seconds=60))
        self.assertEqual(self.uow.results.call_history("contact_1")["call_count"], 1)
        self.assertEqual(self.uow.session.query(WebhookDeliveryModel).count(), 0)

    def test_check_timeout_and_manual_revision_keep_capacity_until_review(self):
        from fastcall_core.infrastructure.outbound_orm import OutboundCallModel, OutboundTaskModel

        async def scenario():
            gateway = FakeGateway(fail=True)
            await self._service(gateway).dispatch("call_1")

        asyncio.run(scenario())
        task_model = self.uow.session.get(OutboundTaskModel, "task_1")
        self.uow.session.add(WebhookEndpointModel(
            id="ep_x", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        call_model = self.uow.session.get(OutboundCallModel, "call_1")
        call_model.check_deadline_at = NOW - datetime.timedelta(seconds=1)
        self.uow.commit()
        with self.assertLogs("fastcall_adapter.application.call_checks", level="ERROR") as logs:
            self.assertEqual(
                asyncio.run(CallCheckUseCase(self.uow).expire_checks()), ["call_1"]
            )
        self.assertIn("manual review required call_id=call_1", "\n".join(logs.output))
        call = self.uow.calls.get("call_1")
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(call.status, "unknown")
        self.assertEqual(contact.status, "unknown")
        self.assertEqual(contact.active_call_id, "call_1")
        self.assertEqual(self.uow.calls.count_active(), 1)
        self.assertEqual(self.uow.tasks.get("task_1").status, "completed")
        with self.assertRaises(RobotConfigError) as error:
            asyncio.run(CallCheckUseCase(self.uow, None).review("call_1", {
                "expected_state_version": call.state_version, "resolution": "failed",
                "result_code": "CONFIRMED_NOT_DIALED", "evidence_type": "CDR",
                "evidence_ref": "cdr-0", "note": "unsafe without gateway", "force_release": False,
            }, "reviewer"))
        self.assertEqual(error.exception.code, "CALL_REVIEW_UNAVAILABLE")
        self.assertEqual(self.uow.calls.get("call_1").status, "unknown")
        request = {
            "expected_state_version": call.state_version, "resolution": "succeeded",
            "result_code": "USER_HANGUP", "evidence_type": "CDR_AND_CHANNEL_SCAN",
            "evidence_ref": "cdr-1", "note": "Verified", "force_release": False,
        }
        asyncio.run(CallCheckUseCase(self.uow, FakeGateway()).review("call_1", request, "reviewer"))
        self.assertEqual(self.uow.calls.get("call_1").status, "succeeded")
        self.assertEqual(self.uow.contacts.get("contact_1").result_revision, 2)
        self.assertEqual(self.uow.tasks.get("task_1").status, "completed")
        self.assertEqual(self.uow.calls.count_active(), 0)

    def test_second_terminal_channel_event_is_absorbed(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        service = FreeSwitchEventService(self.uow, clock=lambda: NOW)
        common = {
            "instance_id": "fs-1", "stream_epoch": "boot-1", "channel_uuid": "origin_1",
            "origination_uuid": "origin_1", "fastcall_call_id": "call_1", "occurred_at": NOW,
            "raw_hangup_cause": "NO_ANSWER",
        }
        service.handle(**common, event_type="CHANNEL_DESTROY", event_sequence=1)
        result = service.handle(**common, event_type="CHANNEL_HANGUP_COMPLETE", event_sequence=2)
        self.assertEqual(result["ack"], "terminal_duplicate")
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 1)

    def test_cancelled_task_does_not_enter_waiting_retry(self):
        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        task = self.uow.tasks.get("task_1")
        self.uow.tasks.transition_status("task_1", "cancelled", task.state_version, NOW)
        self.uow.commit()
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=1, raw_hangup_cause="NO_ANSWER",
        )
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "failed")
        self.assertEqual(contact.retry_count, 0)

    def _review_unknown_call(self):
        call = self.uow.calls.get("call_1")
        request = {
            "expected_state_version": call.state_version, "resolution": "succeeded",
            "result_code": "USER_HANGUP", "evidence_type": "CDR_AND_CHANNEL_SCAN",
            "evidence_ref": "cdr-1", "note": "Verified", "force_release": False,
        }
        asyncio.run(CallCheckUseCase(self.uow, FakeGateway()).review(
            "call_1", request, "reviewer"
        ))

    def _result_changed_count(self):
        from fastcall_core.infrastructure.outbound_orm import WebhookDeliveryModel

        return self.uow.session.query(WebhookDeliveryModel).filter_by(
            event_type="contact.result_changed"
        ).count()

    def test_late_terminal_revision_does_not_emit_result_changed_by_default(self):
        with patch.dict(os.environ) as environment:
            environment.pop("FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED", None)
            self._revise_unknown_with_late_terminal()
        self.assertEqual(self.uow.contacts.get("contact_1").status, "failed")
        self.assertEqual(self.uow.contacts.get("contact_1").result_revision, 2)
        self.assertEqual(self._result_changed_count(), 0)

    def test_late_terminal_revision_emits_result_changed_when_enabled(self):
        with patch.dict(os.environ, {"FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED": "true"}):
            self._revise_unknown_with_late_terminal()
        self.assertEqual(self._result_changed_count(), 1)

    def test_manual_revision_does_not_emit_result_changed_by_default(self):
        self._move_call_to_unknown()
        with patch.dict(os.environ) as environment:
            environment.pop("FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED", None)
            self._review_unknown_call()
        self.assertEqual(self.uow.contacts.get("contact_1").result_revision, 2)
        self.assertEqual(self._result_changed_count(), 0)

    def test_manual_revision_emits_result_changed_when_enabled(self):
        self._move_call_to_unknown()
        with patch.dict(os.environ, {"FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED": "true"}):
            self._review_unknown_call()
        self.assertEqual(self.uow.contacts.get("contact_1").result_revision, 2)
        self.assertEqual(self._result_changed_count(), 1)

    def test_app_rate_limit_is_exposed_as_structured_429(self):
        app_model = self.uow.session.get(RobotAppModel, "app_1")
        app_model.max_concurrent_calls = 10
        app_model.calls_per_minute = 60
        app_model.next_dial_at = NOW + datetime.timedelta(seconds=1)
        self.uow.commit()
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            admin_token="admin-token", adapter_token="adapter-token",
            agent_token="agent-token", media_token="media-token",
        )
        app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyAdapterUnitOfWork(
                self.sessions(), result_changed_enabled=result_changed_events_enabled
            ),
            secret_codec=self.codec, phone_hmac=self.hmac,
            freeswitch_gateway=FakeGateway(), validate_startup=False,
            dispatcher=self._service(FakeGateway()),
        )
        response = TestClient(app).post(
            "/internal/v1/calls/call_1/dispatch",
            headers={"Authorization": "Bearer adapter-token"},
        )
        self.assertEqual(response.status_code, 429, response.text)
        self.assertEqual(response.json()["error"]["code"], "APP_RATE_LIMITED")

    def test_review_route_executes_adapter_transaction(self):
        self._move_call_to_unknown()
        call = self.uow.calls.get("call_1")
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            admin_token="admin-token", adapter_token="adapter-token",
            agent_token="agent-token", media_token="media-token",
        )
        app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyAdapterUnitOfWork(
                self.sessions(), result_changed_enabled=result_changed_events_enabled
            ),
            secret_codec=self.codec, phone_hmac=self.hmac,
            freeswitch_gateway=FakeGateway(), validate_startup=False,
        )
        response = TestClient(app).post(
            "/adminapi/v1/calls/call_1/review",
            headers={"Authorization": "Bearer admin-token", "X-Actor-Id": "reviewer"},
            json={
                "expected_state_version": call.state_version, "resolution": "succeeded",
                "result_code": "USER_HANGUP", "evidence_type": "CDR_AND_CHANNEL_SCAN",
                "evidence_ref": "cdr-1", "note": "Verified", "force_release": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "succeeded")
        self.assertEqual(self.uow.contacts.get("contact_1").result_revision, 2)
    def test_second_attempt_technical_failure_opens_circuit_without_failover(self):
        self._enable_route()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        self.uow.session.get(OutboundCallModel, "call_1").route_attempt_no = 2
        self.uow.commit()
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=92,
            raw_hangup_cause="GATEWAY_DOWN", raw_sip_status="503",
        )
        health = self.uow.session.get(SipTrunkHealthModel, ("cell-default", "route-1"))
        self.assertEqual(health.health_state, "unhealthy")
        self.assertEqual(health.unhealthy_reason, "dial_technical")
        self.assertEqual(self.uow.contacts.get("contact_1").status, "failed")

    def test_cancelled_task_technical_terminal_does_not_enter_pending_failover(self):
        self._enable_route()

        async def scenario():
            await self._service(FakeGateway()).dispatch("call_1")

        asyncio.run(scenario())
        task = self.uow.tasks.get("task_1")
        self.uow.tasks.transition_status("task_1", "cancelled", task.state_version, NOW)
        self.uow.commit()
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=91,
            raw_hangup_cause="SERVICE_UNAVAILABLE", raw_sip_status="503",
        )
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "failed")
        self.assertEqual(contact.result_revision, 1)
        self.assertIsNone(contact.pending_failover_from_call_id)

    def test_late_technical_fact_from_unknown_never_retries_or_failover(self):
        self._move_call_to_unknown()
        FreeSwitchEventService(self.uow, clock=lambda: NOW).handle(
            instance_id="fs-1", stream_epoch="boot-1", channel_uuid="origin_1",
            origination_uuid="origin_1", fastcall_call_id="call_1", occurred_at=NOW,
            event_type="CHANNEL_DESTROY", event_sequence=77,
            raw_hangup_cause="SERVICE_UNAVAILABLE", raw_sip_status="503",
        )
        contact = self.uow.contacts.get("contact_1")
        call = self.uow.calls.get("call_1")
        self.assertEqual(contact.status, "failed")
        self.assertEqual(call.raw_hangup_cause, "SERVICE_UNAVAILABLE")
        self.assertEqual(call.raw_sip_status, "503")
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 1)


if __name__ == "__main__":
    unittest.main()
