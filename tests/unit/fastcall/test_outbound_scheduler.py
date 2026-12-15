import asyncio
import datetime
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError

from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase
from fastcall.application.scheduler import DialScheduler
from fastcall_core.application.reservations import ReleaseUnauthorizedReservationUseCase
from fastcall_core.domain.calling_windows import (
    is_within_calling_window,
    next_calling_window,
    validate_calling_windows,
    window_bounds,
)
from fastcall_core.infrastructure.orm import Base, RobotAppModel, RobotAppVersionModel
from fastcall_core.infrastructure.outbound_orm import (
    WebhookEndpointModel,
    SchedulerStateModel,
    CallBlacklistModel,
    CallEventModel,
    OutboundCallModel,
    OutboundTaskModel,
    TaskContactModel,
    WebhookDeliveryModel,
)
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel, SipTrunkModel, TenantTrunkGrantModel, AdapterCellModel,
)
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.infrastructure.scheduler_repository import SqlAlchemySchedulerRepository
from fastcall.infrastructure.tenant_orm import TenantModel
from tests.unit.fastcall.fixtures import valid_config
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record
from zoneinfo import ZoneInfo


class FakeDispatcher:
    def __init__(self):
        self.calls = []

    async def dispatch(self, call_id):
        self.calls.append(call_id)
        return {"dispatch": "started"}


class CallingWindowTests(unittest.TestCase):
    def test_overnight_overlap_and_excluded_start_date(self):
        windows = [
            {"days": [5], "start": "22:00", "end": "02:00"},
            {"days": [6], "start": "01:00", "end": "03:00"},
        ]
        zone = ZoneInfo("Asia/Shanghai")
        friday = datetime.datetime(2026, 1, 2, 23, 0, tzinfo=zone)
        saturday = datetime.datetime(2026, 1, 3, 1, 30, tzinfo=zone)
        saturday_late = datetime.datetime(2026, 1, 3, 2, 30, tzinfo=zone)
        utc = lambda value: value.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        self.assertTrue(is_within_calling_window(utc(friday), "Asia/Shanghai", windows))
        self.assertTrue(is_within_calling_window(utc(saturday), "Asia/Shanghai", windows))
        self.assertTrue(is_within_calling_window(utc(saturday_late), "Asia/Shanghai", windows))
        self.assertFalse(is_within_calling_window(
            utc(saturday), "Asia/Shanghai", windows, ["2026-01-02", "2026-01-03"]
        ))

    def test_dst_nonexistent_and_ambiguous_windows_are_disabled(self):
        zone = ZoneInfo("America/New_York")
        nonexistent = {"days": [7], "start": "02:00", "end": "03:00"}
        ambiguous = {"days": [7], "start": "01:00", "end": "02:00"}
        self.assertIsNone(window_bounds(nonexistent, datetime.date(2026, 3, 8), zone))
        self.assertIsNone(window_bounds(ambiguous, datetime.date(2026, 11, 1), zone))

    def test_next_window_and_validation(self):
        now = datetime.datetime(2026, 1, 2, 3, 0)
        windows = [{"days": [5], "start": "12:00", "end": "13:00"}]
        next_at = next_calling_window(now, "Asia/Shanghai", windows)
        self.assertEqual(next_at, datetime.datetime(2026, 1, 2, 4, 0))
        for invalid in (
            [{"days": [1, 1], "start": "10:00", "end": "11:00"}],
            [{"days": [1], "start": "10:00", "end": "10:00"}],
            [{"days": [0], "start": "10:00", "end": "11:00"}],
        ):
            with self.assertRaises(Exception):
                validate_calling_windows(invalid)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.uow.session.add(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(AdapterCellModel(
            id="cell-default", dispatch_url="http://adapter:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-cell", registration_epoch=1,
            freeswitch_instance_id="fs-default", last_heartbeat_at=NOW,
            created_at=NOW, updated_at=NOW,
        ))
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.hmac = PhoneHmac({"v1": b"h" * 32}, "v1")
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
        self.uow.tasks.add(task_record())
        contact = contact_record()
        contact.phone_ciphertext = self.codec.encrypt("+15550000001")
        contact.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(contact)
        self.uow.commit()
        self._add_route("zz-default")
        trunk = self.uow.session.get(SipTrunkModel, "trunk-zz-default")
        trunk.max_concurrent_calls = 50
        trunk.calls_per_minute = 600
        grant = self.uow.session.get(TenantTrunkGrantModel, "grant-zz-default")
        grant.max_concurrent_calls = 50
        grant.calls_per_minute = 600
        self.uow.commit()

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _scheduler(self, dispatcher, global_max=2):
        return DialScheduler(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), dispatcher, self.codec, self.hmac,
            global_max_concurrent=global_max, clock=lambda: NOW,
        )

    def _disable_default_route(self):
        self.uow.session.get(SipTrunkModel, "trunk-zz-default").admin_status = "disabled"
        self.uow.commit()

    def _add_route(self, code, prefix="1", health_state="healthy", admin_status="enabled"):
        self.uow.session.add(SipTrunkModel(
            id=f"trunk-{code}", organization_id="org_default", code=code,
            display_name=code, provider="test", destination_prefix=prefix,
            admin_status=admin_status, max_concurrent_calls=1, calls_per_minute=60,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(TenantTrunkGrantModel(
            id=f"grant-{code}", tenant_id="tenant_default", trunk_id=f"trunk-{code}",
            status="enabled", max_concurrent_calls=1, calls_per_minute=60,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=NOW, updated_at=NOW, created_by="test",
        ))
        self.uow.session.add(SipTrunkHealthModel(
            trunk_id=f"trunk-{code}", freeswitch_instance_id="fs-default",
            registration_epoch=1, inventory_present=True, health_state=health_state,
            registration_state="reged", observed_at=NOW, last_success_at=NOW,
            last_failure_at=None, consecutive_failures=0, consecutive_successes=2,
            last_error_code=None, unhealthy_reason="none", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
            apply_state="applied", applied_config_revision=1,
            health_observed_config_revision=1,
        ))
        self.uow.commit()

    def test_scan_creates_and_dispatches_one_reserved_call(self):
        async def scenario():
            dispatcher = FakeDispatcher()
            created = await self._scheduler(dispatcher).scan_once()
            self.assertEqual(len(created), 1)
            self.assertEqual(dispatcher.calls, created)
            call = self.uow.calls.get(created[0])
            self.assertEqual(call.status, "reserved")
            self.assertEqual(self.uow.contacts.get("contact_1").active_call_id, call.id)

        asyncio.run(scenario())

    def test_scheduler_retries_lock_contention_before_dispatch(self):
        original = SqlAlchemySchedulerRepository.reserve_dialable
        calls = 0

        def flaky_reserve(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("deadlock", {}, Exception(1213, "deadlock"))
            return original(self, *args, **kwargs)

        async def scenario():
            dispatcher = FakeDispatcher()
            with patch.object(
                SqlAlchemySchedulerRepository, "reserve_dialable", flaky_reserve
            ), patch(
                "fastcall_core.application.lock_retry.asyncio.sleep", new_callable=AsyncMock
            ):
                created = await self._scheduler(dispatcher).scan_once()
            self.assertEqual(len(created), 1)
            self.assertEqual(dispatcher.calls, created)
            self.assertEqual(calls, 2)

        asyncio.run(scenario())

    def test_decryption_failure_marks_contact_failed_and_dispatches_next_contact(self):
        self.uow.session.get(TaskContactModel, "contact_1").phone_ciphertext = b"demo"
        second = contact_record()
        second.id = "contact_2"
        second.customer_contact_id = "customer_2"
        second.import_seq = 2
        second.phone_hmac = "b" * 64
        second.phone_ciphertext = self.codec.encrypt("+15550000002")
        second.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(second)
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            scheduler = self._scheduler(dispatcher)
            self.assertEqual(await scheduler.scan_once(), [])
            contact = self.uow.contacts.get("contact_1")
            self.assertEqual(contact.status, "failed")
            self.assertEqual(contact.final_result_code, "DECRYPTION_FAILED")
            self.assertEqual(contact.last_error_code, "DECRYPTION_FAILED")
            self.assertEqual(contact.result_revision, 1)
            self.assertEqual(self.uow.tasks.get("task_1").status, "running")

            created = await scheduler.scan_once()
            self.assertEqual(len(created), 1)
            self.assertEqual(dispatcher.calls, created)
            self.assertEqual(self.uow.calls.get(created[0]).contact_id, "contact_2")

        asyncio.run(scenario())

    def test_decryption_failure_completes_task_and_emits_contact_result(self):
        self.uow.session.get(TaskContactModel, "contact_1").phone_ciphertext = b"demo"
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            scheduler = self._scheduler(dispatcher)
            self.assertEqual(await scheduler.scan_once(), [])
            self.assertEqual(dispatcher.calls, [])
            contact = self.uow.contacts.get("contact_1")
            self.assertEqual(contact.status, "failed")
            self.assertEqual(contact.finished_at, NOW)
            self.assertEqual(self.uow.tasks.get("task_1").status, "completed")
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 0)
            deliveries = self.uow.session.query(WebhookDeliveryModel).all()
            self.assertEqual({item.event_type for item in deliveries}, {
                "contact.completed", "task.completed",
            })
            completed = next(item for item in deliveries if item.event_type == "contact.completed")
            self.assertEqual(completed.payload_json["result_code"], "DECRYPTION_FAILED")
            self.assertEqual(completed.payload_json["call_count"], 0)
            self.assertIsNone(completed.payload_json["call_id"])

            self.assertEqual(await scheduler.scan_once(), [])
            self.assertEqual(self.uow.session.query(WebhookDeliveryModel).count(), 2)

        asyncio.run(scenario())

    def test_auto_route_selects_matching_healthy_trunk_and_fixes_snapshot(self):
        self._add_route("b")
        self._add_route("a")

        async def scenario():
            dispatcher = FakeDispatcher()
            created = await self._scheduler(dispatcher).scan_once()
            self.assertEqual(len(created), 1)
            call = self.uow.calls.get(created[0])
            self.assertEqual(call.trunk_id, "trunk-a")
            self.assertEqual(call.organization_id, "org_default")
            self.assertEqual(call.tenant_id, "tenant_default")
            self.assertEqual(call.cell_id, "cell-default")
            self.assertEqual(call.freeswitch_instance_id, "fs-default")

        asyncio.run(scenario())

    def test_additional_cell_without_current_health_is_not_used(self):
        self.uow.session.add(AdapterCellModel(
            id="cell-b", dispatch_url="http://adapter-b:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-b", registration_epoch=1,
            freeswitch_instance_id="fs-b", last_heartbeat_at=NOW,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            created = await self._scheduler(FakeDispatcher()).scan_once()
            call = self.uow.calls.get(created[0])
            self.assertEqual(call.cell_id, "cell-default")
            self.assertEqual(call.freeswitch_instance_id, "fs-default")

        asyncio.run(scenario())

    def test_locked_cell_recheck_refreshes_previously_loaded_identity(self):
        self.uow.session.get(AdapterCellModel, "cell-default")
        with self.sessions() as other:
            cell = other.get(AdapterCellModel, "cell-default")
            cell.admin_status = "disabled"
            cell.freeswitch_instance_id = "fs-b"
            other.commit()

        call = self.uow.calls.reserve(
            "contact_1", "call-new", "origin-new", NOW, NOW,
            trunk_selector=lambda task, contact: self.uow.routing.select_route_for_reservation(
                task, contact, "+15550000001", NOW, call_id="call-new"
            ),
        )
        self.assertIsNone(call)
        self.assertIsNone(self.uow.session.get(OutboundCallModel, "call-new"))
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")

    def test_locked_trunk_recheck_refreshes_previously_loaded_identity(self):
        self.uow.session.get(SipTrunkModel, "trunk-zz-default")
        with self.sessions() as other:
            other.get(SipTrunkModel, "trunk-zz-default").admin_status = "disabled"
            other.commit()

        call = self.uow.calls.reserve(
            "contact_1", "call-new", "origin-new", NOW, NOW,
            trunk_selector=lambda task, contact: self.uow.routing.select_route_for_reservation(
                task, contact, "+15550000001", NOW, call_id="call-new"
            ),
        )
        self.assertIsNone(call)
        self.assertIsNone(self.uow.session.get(OutboundCallModel, "call-new"))
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")

    def test_cell_stale_seconds_controls_candidate_and_locked_recheck(self):
        cell = self.uow.session.get(AdapterCellModel, "cell-default")
        cell.last_heartbeat_at = NOW - datetime.timedelta(seconds=10)
        self.uow.commit()
        selector = lambda task, contact: self.uow.routing.select_route_for_reservation(
            task, contact, "+15550000001", NOW, call_id="call-new",
            cell_stale_seconds=5,
        )
        self.assertIsNone(self.uow.calls.reserve(
            "contact_1", "call-new", "origin-new", NOW, NOW, trunk_selector=selector,
        ))
        selector = lambda task, contact: self.uow.routing.select_route_for_reservation(
            task, contact, "+15550000001", NOW, call_id="call-new",
            cell_stale_seconds=60,
        )
        call = self.uow.calls.reserve(
            "contact_1", "call-new", "origin-new", NOW, NOW, trunk_selector=selector,
        )
        self.assertIsNotNone(call)
        self.assertEqual(call.cell_id, "cell-default")

    def test_invalid_cell_dispatch_url_is_not_routable(self):
        for invalid_url in (
            "http://", "http://adapter\t.example:8767", "http://adapter?",
            "http://adapter#", "http://adapter\\evil.example",
            "http://adapter|evil.example", "http://[v1.foo]",
            "http://[v1.foo]:8767",
        ):
            with self.subTest(invalid_url=invalid_url):
                self.uow.session.get(
                    AdapterCellModel, "cell-default"
                ).dispatch_url = invalid_url
                self.uow.commit()
                call = self.uow.calls.reserve(
                    "contact_1", "call-new", "origin-new", NOW, NOW,
                    trunk_selector=lambda task, contact: self.uow.routing.select_route_for_reservation(
                        task, contact, "+15550000001", NOW, call_id="call-new"
                    ),
                )
                self.assertIsNone(call)

    def test_stale_default_cell_leaves_contact_pending(self):
        cell = self.uow.session.get(AdapterCellModel, "cell-default")
        cell.last_heartbeat_at = NOW - datetime.timedelta(seconds=31)
        self.uow.commit()

        async def scenario():
            self.assertEqual(await self._scheduler(FakeDispatcher()).scan_once(), [])
            self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 0)

        asyncio.run(scenario())

    def test_cell_selection_uses_health_from_the_same_cell(self):
        self.uow.session.get(
            SipTrunkHealthModel, ("cell-default", "trunk-zz-default")
        ).health_state = "unhealthy"
        self.uow.session.add(AdapterCellModel(
            id="cell-b", dispatch_url="http://adapter-b:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-b", registration_epoch=1,
            freeswitch_instance_id="fs-b", last_heartbeat_at=NOW,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(SipTrunkHealthModel(
            cell_id="cell-b", trunk_id="trunk-zz-default",
            freeswitch_instance_id="fs-b", registration_epoch=1,
            inventory_present=True, health_state="healthy", registration_state="reged",
            observed_at=NOW, last_success_at=NOW, last_failure_at=None,
            consecutive_failures=0, consecutive_successes=2,
            last_error_code=None, unhealthy_reason="none", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
            apply_state="applied", applied_config_revision=1,
            health_observed_config_revision=1,
        ))
        self.uow.commit()

        async def scenario():
            created = await self._scheduler(FakeDispatcher()).scan_once()
            call = self.uow.calls.get(created[0])
            self.assertEqual(call.cell_id, "cell-b")
            self.assertEqual(call.freeswitch_instance_id, "fs-b")

        asyncio.run(scenario())

    def test_second_active_reservation_uses_less_loaded_cell(self):
        self.uow.session.add(AdapterCellModel(
            id="cell-b", dispatch_url="http://adapter-b:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-b", registration_epoch=1,
            freeswitch_instance_id="fs-b", last_heartbeat_at=NOW,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(SipTrunkHealthModel(
            cell_id="cell-b", trunk_id="trunk-zz-default",
            freeswitch_instance_id="fs-b", registration_epoch=1,
            inventory_present=True, health_state="healthy", registration_state="reged",
            observed_at=NOW, last_success_at=NOW, last_failure_at=None,
            consecutive_failures=0, consecutive_successes=2,
            last_error_code=None, unhealthy_reason="none", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
            apply_state="applied", applied_config_revision=1,
            health_observed_config_revision=1,
        ))
        second_contact = contact_record("contact_2", "task_1", "b" * 64)
        second_contact.customer_contact_id = "customer_2"
        second_contact.import_seq = 2
        second_contact.phone_ciphertext = self.codec.encrypt("+15550000002")
        second_contact.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(second_contact)
        self.uow.commit()

        async def scenario():
            first = await self._scheduler(FakeDispatcher()).scan_once()
            second = await self._scheduler(FakeDispatcher()).scan_once()
            self.assertEqual(len(first), 1)
            self.assertEqual(len(second), 1)
            return first[0], second[0]

        first, second = asyncio.run(scenario())
        first_cell = self.uow.calls.get(first).cell_id
        second_cell = self.uow.calls.get(second).cell_id
        self.assertIn(first_cell, {"cell-default", "cell-b"})
        self.assertIn(second_cell, {"cell-default", "cell-b"})
        self.assertNotEqual(second_cell, first_cell)

    def test_recovering_route_reserves_single_probe_lease(self):
        self._disable_default_route()
        self._add_route("recovering", health_state="recovering")

        async def scenario():
            created = await self._scheduler(FakeDispatcher()).scan_once()
            self.assertEqual(len(created), 1)
            health = self.uow.session.get(SipTrunkHealthModel, ("cell-default", "trunk-recovering"))
            self.assertEqual(health.recovering_probe_call_id, created[0])
            self.assertEqual(health.probe_lease_until, NOW + datetime.timedelta(seconds=60))

        asyncio.run(scenario())

    def test_preauthorization_release_reselects_other_trunk_without_retry(self):
        from fastcall_core.application.reservations import ReleaseUnauthorizedReservationUseCase
        self._add_route("a")
        self._add_route("b")

        class ReleaseDispatcher:
            def __init__(self, sessions):
                self.sessions = sessions
                self.trunks = []

            async def dispatch(self, call_id):
                uow = SqlAlchemyUnitOfWork(self.sessions())
                try:
                    call = uow.calls.get(call_id)
                    self.trunks.append(call.trunk_id)
                    ReleaseUnauthorizedReservationUseCase(uow, clock=lambda: NOW).execute(call_id)
                finally:
                    uow.close()

        async def scenario():
            dispatcher = ReleaseDispatcher(self.sessions)
            scheduler = self._scheduler(dispatcher)
            first = await scheduler.scan_once()
            self.assertEqual(len(first), 1)
            self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
            self.uow.session.get(SipTrunkModel, "trunk-a").admin_status = "disabled"
            self.uow.commit()
            second = await scheduler.scan_once()
            self.assertEqual(len(second), 1)
            self.assertNotEqual(first[0], second[0])
            self.assertEqual(dispatcher.trunks, ["trunk-a", "trunk-b"])
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

        asyncio.run(scenario())

    def _start_failover(self):
        from fastcall_core.application.call_results import FinalizeCallUseCase
        from fastcall_core.infrastructure.outbound_orm import OutboundCallModel

        async def reserve_parent():
            return await self._scheduler(FakeDispatcher()).scan_once()
        parent_id = asyncio.run(reserve_parent())[0]
        parent = self.uow.session.get(OutboundCallModel, parent_id)
        parent.dial_requested_at = NOW
        self.uow.commit()
        FinalizeCallUseCase(self.uow).execute(
            parent_id, "failed", "SERVICE_UNAVAILABLE", "pending_failover",
            failover_reason="SERVICE_UNAVAILABLE", raw_sip_status="503",
        )
        return parent_id

    def test_expired_unknown_probe_does_not_release_or_create_another_call(self):
        self._disable_default_route()
        self._add_route("recovering", health_state="recovering")
        self.uow.session.add(OutboundCallModel(
            id="unknown-probe", task_id="task_1", contact_id="contact_1", call_no=99,
            status="unknown", robot_version_id="version_1", config_hash="sha256:test",
            origination_uuid="unknown-origin", claim_generation=0, session_state="unclaimed",
            dial_phase="dial_requested", dial_requested_at=NOW, state_version=1,
            created_at=NOW,
        ))
        health = self.uow.session.get(SipTrunkHealthModel, ("cell-default", "trunk-recovering"))
        health.recovering_probe_call_id = "unknown-probe"
        health.probe_lease_until = NOW - datetime.timedelta(seconds=1)
        self.uow.commit()

        async def scenario():
            created = await self._scheduler(FakeDispatcher()).scan_once()
            self.assertEqual(created, [])
            self.assertEqual(health.recovering_probe_call_id, "unknown-probe")
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 1)

        asyncio.run(scenario())

    def test_failover_reserve_creates_one_child_with_different_trunk(self):
        self._add_route("a")
        self._add_route("b")
        parent_id = self._start_failover()

        async def scenario():
            created = await self._scheduler(FakeDispatcher()).scan_once()
            self.assertEqual(len(created), 1)
            child = self.uow.calls.get(created[0])
            self.assertEqual(child.failover_from_call_id, parent_id)
            self.assertEqual(child.route_attempt_no, 2)
            self.assertEqual(child.trunk_id, "trunk-b")
            self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
            self.assertIsNone(self.uow.contacts.get("contact_1").pending_failover_from_call_id)

        asyncio.run(scenario())

    def test_failover_without_candidate_finalizes_once_from_parent(self):
        self._disable_default_route()
        self._add_route("a")
        parent_id = self._start_failover()
        parent = self.uow.session.get(OutboundCallModel, parent_id)
        parent_version = parent.state_version
        parent_ended_at = parent.ended_at

        async def scenario():
            created = await self._scheduler(FakeDispatcher()).scan_once()
            self.assertEqual(created, [])
            contact = self.uow.contacts.get("contact_1")
            self.assertEqual(contact.status, "failed")
            self.assertEqual(contact.result_revision, 1)
            self.assertEqual(self.uow.tasks.get("task_1").status, "completed")
            self.assertEqual(parent.state_version, parent_version)
            self.assertEqual(parent.ended_at, parent_ended_at)
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 1)

        asyncio.run(scenario())

    def test_preauthorization_failure_of_failover_child_requeues_without_business_retry(self):
        self._add_route("a")
        self._add_route("b")
        parent_id = self._start_failover()

        async def scenario():
            scheduler = self._scheduler(FakeDispatcher())
            created = await scheduler.scan_once()
            child = self.uow.session.get(OutboundCallModel, created[0])
            child.reserved_until = NOW - datetime.timedelta(seconds=1)
            self.uow.commit()
            self.assertEqual(await scheduler.recover_expired_reservations(), [child.id])
            contact = self.uow.contacts.get("contact_1")
            self.assertEqual(contact.status, "pending")
            self.assertEqual(contact.retry_count, 0)
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 2)
            again = await self._scheduler(FakeDispatcher()).scan_once()
            self.assertEqual(len(again), 1)
            replacement = self.uow.calls.get(again[0])
            self.assertEqual(replacement.route_attempt_no, 1)
            self.assertIsNone(replacement.failover_from_call_id)
            self.assertNotEqual(replacement.id, parent_id)
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 3)

        asyncio.run(scenario())

    def test_auto_route_rejects_stale_unhealthy_and_draining_candidates(self):
        self._disable_default_route()
        self._add_route("stale")
        self.uow.session.get(SipTrunkHealthModel, ("cell-default", "trunk-stale")).observed_at = (
            NOW - datetime.timedelta(seconds=31)
        )
        self._add_route("unhealthy", health_state="unhealthy")
        self._add_route("draining", admin_status="draining")
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            created = await self._scheduler(dispatcher).scan_once()
            self.assertEqual(created, [])
            self.assertEqual(dispatcher.calls, [])
            self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
            self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 0)

        asyncio.run(scenario())

    def test_capacity_and_paused_task_leave_contact_pending(self):
        self.uow.tasks.transition_status("task_1", "paused", 1, NOW)
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            self.assertEqual(await self._scheduler(dispatcher).scan_once(), [])
            self.assertEqual(dispatcher.calls, [])

        asyncio.run(scenario())

    def test_app_capacity_is_shared_by_multiple_tasks(self):
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 1
        app.calls_per_minute = 600
        self.uow.tasks.add(task_record("task_2", "customer_task_2"))
        second = contact_record()
        second.id = "contact_2"
        second.task_id = "task_2"
        second.customer_contact_id = "customer_2"
        second.import_seq = 2
        second.phone_hmac = "b" * 64
        second.phone_ciphertext = self.codec.encrypt("+15550000002")
        second.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(second)
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher())

        self.assertEqual(len(asyncio.run(scheduler.scan_once())), 1)
        self.assertEqual(asyncio.run(scheduler.scan_once()), [])
        self.assertEqual(self.uow.contacts.get("contact_2").status, "pending")
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 1)

    def test_app_rate_limit_leaves_contact_pending(self):
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 10
        app.calls_per_minute = 60
        app.next_dial_at = NOW + datetime.timedelta(seconds=1)
        self.uow.commit()
        dispatcher = FakeDispatcher()

        self.assertEqual(asyncio.run(self._scheduler(dispatcher).scan_once()), [])
        self.assertEqual(dispatcher.calls, [])
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")

    def test_app_mode_ignores_task_quota_and_pacing(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.quota_mode = "app"
        task.max_concurrent_calls = None
        task.calls_per_minute = None
        task.next_dial_at = NOW + datetime.timedelta(days=1)
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 10
        app.calls_per_minute = 60
        self.uow.commit()

        created = asyncio.run(self._scheduler(FakeDispatcher()).scan_once())
        self.assertEqual(len(created), 1)
        self.assertEqual(self.uow.calls.get(created[0]).task_id, "task_1")

    def test_app_mode_requires_configured_app_quota(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.quota_mode = "app"
        task.max_concurrent_calls = None
        task.calls_per_minute = None
        self.uow.commit()

        self.assertEqual(asyncio.run(self._scheduler(FakeDispatcher()).scan_once()), [])
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")

    def test_app_ownership_mismatch_fails_closed(self):
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.tenant_id = "tenant_other"
        self.uow.commit()
        dispatcher = FakeDispatcher()

        self.assertEqual(asyncio.run(self._scheduler(dispatcher).scan_once()), [])
        self.assertEqual(dispatcher.calls, [])
        self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
        self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 0)

    def test_app_backpressure_does_not_finish_pending_failover(self):
        parent_id = self._start_failover()
        parent = self.uow.session.get(OutboundCallModel, parent_id)
        parent_version = parent.state_version
        app = self.uow.session.get(RobotAppModel, "app_1")
        app.max_concurrent_calls = 10
        app.calls_per_minute = 60
        app.next_dial_at = NOW + datetime.timedelta(seconds=1)
        self.uow.commit()

        self.assertEqual(asyncio.run(self._scheduler(FakeDispatcher()).scan_once()), [])
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "pending_failover")
        self.assertEqual(contact.retry_count, 0)
        self.assertEqual(contact.result_revision, 0)
        self.assertEqual(parent.state_version, parent_version)
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 1)

    def test_due_retry_creates_new_call_without_mutating_previous_call(self):
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        previous_call = self.uow.session.get(OutboundCallModel, "call_1")
        previous_call.status = "failed"
        previous_call.dial_requested_at = NOW
        contact = self.uow.session.get(TaskContactModel, "contact_1")
        contact.status = "waiting_retry"
        contact.active_call_id = None
        contact.retry_count = 1
        contact.next_call_at = NOW
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            created = await self._scheduler(dispatcher).scan_once()
            self.assertEqual(len(created), 1)
            self.assertNotEqual(created[0], "call_1")
            self.assertEqual(self.uow.calls.get(created[0]).call_no, 2)
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 1)
            self.assertEqual(self.uow.calls.get("call_1").status, "failed")

        asyncio.run(scenario())

    def test_expired_reservation_is_recovered_without_count_or_retry_quota(self):
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher())
        self.assertEqual(asyncio.run(scheduler.recover_expired_reservations()), ["call_1"])
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "pending")
        self.assertEqual(contact.retry_count, 0)
        self.assertEqual(self.uow.results.call_history("contact_1")["call_count"], 0)

    def test_one_poisoned_reservation_does_not_block_other_recovery(self):
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        second = contact_record()
        second.id = "contact_2"
        second.customer_contact_id = "customer_2"
        second.import_seq = 2
        second.phone_hmac = "b" * 64
        second.phone_ciphertext = self.codec.encrypt("+15550000002")
        self.uow.contacts.add(second)
        self.uow.calls.reserve("contact_2", "call_2", "origin_2", NOW, NOW)
        self.uow.commit()
        original_execute = ReleaseUnauthorizedReservationUseCase.execute

        def fail_first(self, call_id, *args, **kwargs):
            if call_id == "call_1":
                raise RuntimeError("poisoned reservation")
            return original_execute(self, call_id, *args, **kwargs)

        scheduler = self._scheduler(FakeDispatcher())
        with patch.object(
            ReleaseUnauthorizedReservationUseCase, "execute", fail_first
        ), self.assertLogs("fastcall.application.scheduler", level="ERROR") as logs:
            self.assertEqual(asyncio.run(scheduler.recover_expired_reservations()), ["call_2"])
        self.assertIn("poisoned reservation", "\n".join(logs.output))
        self.uow.session.expire_all()
        self.assertEqual(self.uow.calls.get("call_1").status, "reserved")
        self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
        self.assertEqual(self.uow.calls.get("call_2").status, "cancelled")
        self.assertEqual(self.uow.contacts.get("contact_2").status, "pending")

    def test_recovery_rejects_call_authorized_after_candidate_scan(self):
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "dialing"
        call.dial_requested_at = NOW
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.status = "cancelled"
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher())
        with patch(
            "fastcall.infrastructure.scheduler_repository.SqlAlchemySchedulerRepository.list_expired_reservations",
            return_value=[call],
        ), self.assertLogs("fastcall.application.scheduler", level="ERROR") as logs:
            self.assertEqual(asyncio.run(scheduler.recover_expired_reservations()), [])
        self.assertIn("Only a reserved Call without dial authorization", "\n".join(logs.output))
        self.uow.session.expire_all()
        self.assertEqual(self.uow.calls.get("call_1").status, "dialing")
        self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
        self.assertEqual(self.uow.contacts.get("contact_1").active_call_id, "call_1")

    def test_scheduler_completes_task_with_only_terminal_contacts(self):
        contact = self.uow.session.get(TaskContactModel, "contact_1")
        contact.status = "succeeded"
        contact.finished_at = NOW
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            await self._scheduler(dispatcher).scan_once()
            self.uow.session.expire_all()
            task = self.uow.tasks.get("task_1")
            self.assertEqual(task.status, "completed")
            self.assertIsNotNone(task.completed_at)
            self.assertEqual(dispatcher.calls, [])
            await self._scheduler(FakeDispatcher()).scan_once()

        asyncio.run(scenario())

    def test_deadline_within_grace_stops_new_dials_without_cancelling(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.scheduled_end_at = NOW - datetime.timedelta(seconds=1)
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            await self._scheduler(dispatcher).scan_once()
            self.uow.session.expire_all()
            self.assertEqual(self.uow.tasks.get("task_1").status, "running")
            self.assertEqual(self.uow.contacts.get("contact_1").status, "pending")
            self.assertEqual(dispatcher.calls, [])

        asyncio.run(scenario())

    def test_deadline_plus_grace_force_cancels_task_with_reason(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        task.scheduled_end_at = NOW - datetime.timedelta(seconds=601)
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://example.com/cb",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            await self._scheduler(dispatcher).scan_once()
            self.uow.session.expire_all()
            self.assertEqual(self.uow.tasks.get("task_1").status, "cancelled")
            self.assertEqual(self.uow.contacts.get("contact_1").status, "cancelled")
            self.assertEqual(dispatcher.calls, [])
            events = self.uow.session.query(CallEventModel).all()
            self.assertEqual(events, [])
            deliveries = self.uow.session.query(WebhookDeliveryModel).all()
            self.assertEqual(len(deliveries), 2)
            cancelled = next(d for d in deliveries if d.event_type == "task.cancelled")
            self.assertEqual(cancelled.payload_json["reason"], "TASK_DEADLINE_EXCEEDED")

        asyncio.run(scenario())

    def _make_talking_call(self, conversation_started_at):
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW + datetime.timedelta(seconds=30))
        model = self.uow.session.get(OutboundCallModel, "call_1")
        model.status = "talking"
        model.conversation_started_at = conversation_started_at
        self.uow.commit()

    def test_rolling_window_rejects_sixty_first_call_then_allows_after_window(self):
        self._make_talking_call(NOW - datetime.timedelta(seconds=1))
        scheduler = self._scheduler(FakeDispatcher())
        self.uow.scheduler_state.initialize()
        state = self.uow.session.get(SchedulerStateModel, 1)
        state.max_concurrent_calls = 2
        state.calls_per_minute = 1
        state.quota_version = 1
        state.updated_at = NOW
        self.uow.commit()
        self.assertEqual(asyncio.run(scheduler.scan_once()), [])
        talking = self.uow.session.get(OutboundCallModel, "call_1")
        talking.dial_requested_at = NOW - datetime.timedelta(seconds=61)
        contact = self.uow.session.get(TaskContactModel, "contact_1")
        contact.status = "pending"
        contact.active_call_id = None
        contact.next_call_at = NOW
        self.uow.commit()
        created = asyncio.run(scheduler.scan_once())
        self.assertEqual(len(created), 1)

    def test_watchdog_enqueues_hangup_before_force_finalize(self):
        self._make_talking_call(NOW - datetime.timedelta(seconds=3650))

        async def scenario():
            await self._scheduler(FakeDispatcher()).scan_once()
            self.uow.session.expire_all()
            call = self.uow.calls.get("call_1")
            self.assertEqual(call.status, "talking")
            events = self.uow.session.query(CallEventModel).all()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].event_type, "call.hangup_requested")
            self.assertEqual(events[0].call_id, "call_1")
            self.assertEqual(events[0].process_status, "pending")

        asyncio.run(scenario())

    def test_watchdog_does_not_finalize_without_channel_confirmation(self):
        self._make_talking_call(NOW - datetime.timedelta(seconds=4000))

        async def scenario():
            scheduler = self._scheduler(FakeDispatcher())
            await scheduler.scan_once()
            self.uow.session.expire_all()
            # 首次扫描即使已超过 grace，也只先持久化挂断事件，不直接 finalize
            self.assertEqual(self.uow.calls.get("call_1").status, "talking")
            self.assertEqual(self.uow.session.query(CallEventModel).count(), 1)
            await scheduler.scan_once()
            self.uow.session.expire_all()
            call = self.uow.calls.get("call_1")
            self.assertEqual(call.status, "talking")
            self.assertIsNone(call.result_code)
            self.assertEqual(self.uow.contacts.get("contact_1").status, "calling")
            self.assertEqual(self.uow.tasks.get("task_1").status, "running")
            # 两次扫描只产生一条 watchdog 事件，但没有通道终止证据就保持活动
            self.assertEqual(self.uow.session.query(CallEventModel).count(), 1)

        asyncio.run(scenario())

    def test_watchdog_new_state_version_requires_new_hangup_event(self):
        self._make_talking_call(NOW - datetime.timedelta(seconds=4000))

        async def scenario():
            scheduler = self._scheduler(FakeDispatcher())
            await scheduler.scan_once()
            self.uow.session.expire_all()
            self.assertEqual(self.uow.calls.get("call_1").status, "talking")
            self.assertEqual(self.uow.session.query(CallEventModel).count(), 1)
            model = self.uow.session.get(OutboundCallModel, "call_1")
            model.state_version += 1
            self.uow.commit()
            await scheduler.scan_once()
            self.uow.session.expire_all()
            # 旧版本事件不能顶替新状态的挂断前提：先写当前版本事件，不 finalize
            self.assertEqual(self.uow.calls.get("call_1").status, "talking")
            self.assertEqual(self.uow.session.query(CallEventModel).count(), 2)
            await scheduler.scan_once()
            self.uow.session.expire_all()
            self.assertEqual(self.uow.calls.get("call_1").status, "talking")
            self.assertEqual(self.uow.session.query(CallEventModel).count(), 2)

        asyncio.run(scenario())

    def test_watchdog_leaves_recent_talking_and_checking_calls_alone(self):
        self._make_talking_call(NOW - datetime.timedelta(seconds=60))
        self.uow.session.add(OutboundCallModel(
            id="call_check", task_id="task_1", contact_id="contact_1", call_no=99,
            status="checking", robot_version_id="version_1", config_hash="sha256:test", origination_uuid="origin_check",
            claim_generation=0, session_state="unclaimed", dial_phase="prepared",
            state_version=1, created_at=NOW - datetime.timedelta(hours=5),
        ))
        self.uow.commit()

        async def scenario():
            await self._scheduler(FakeDispatcher()).scan_once()
            self.uow.session.expire_all()
            self.assertEqual(self.uow.calls.get("call_1").status, "talking")
            self.assertEqual(self.uow.calls.get("call_check").status, "checking")
            self.assertEqual(self.uow.session.query(CallEventModel).count(), 0)

        asyncio.run(scenario())

    def test_permanent_blacklist_fails_contact_and_long_loop_advances(self):
        second = contact_record("contact_2", "task_1", "b" * 64)
        second.customer_contact_id = "customer_2"
        second.import_seq = 2
        second.phone_ciphertext = self.codec.encrypt("+15550000002")
        second.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(second)
        self.uow.session.add(CallBlacklistModel(
            id="block-permanent", phone_ciphertext=b"secret", encryption_key_version="v1",
            phone_hmac=self.hmac.sign("+15550000001"), hmac_key_version="v1",
            source="test", reason=None, effective_at=NOW, expires_at=None,
            created_by="test", created_at=NOW,
        ))
        self.uow.commit()

        call_id = asyncio.run(self._scheduler(FakeDispatcher()).dial_once())
        self.assertIsNotNone(call_id)
        self.assertEqual(self.uow.calls.get(call_id).contact_id, "contact_2")
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "failed")
        self.assertEqual(contact.final_result_code, "CALL_BLACKLISTED")
        self.assertEqual(contact.retry_count, 0)

    def test_temporary_blacklist_defers_without_call_or_business_retry(self):
        expires_at = NOW + datetime.timedelta(seconds=1)
        self.uow.session.add(CallBlacklistModel(
            id="block-temporary", phone_ciphertext=b"secret", encryption_key_version="v1",
            phone_hmac=self.hmac.sign("+15550000001"), hmac_key_version="v1",
            source="test", reason=None, effective_at=NOW, expires_at=expires_at,
            created_by="test", created_at=NOW,
        ))
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher())

        self.assertIsNone(asyncio.run(scheduler.dial_once()))
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "pending")
        self.assertEqual(contact.next_call_at, expires_at)
        self.assertEqual(contact.retry_count, 0)
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 0)

        scheduler.clock = lambda: expires_at + datetime.timedelta(seconds=1)
        self.assertIsNotNone(asyncio.run(scheduler.dial_once()))

    def test_long_running_dial_loop_reserves_one_call_and_rotates_tasks(self):
        self.uow.tasks.add(task_record("task_2", "customer_task_2"))
        second = contact_record("contact_2", "task_2", "b" * 64)
        second.customer_contact_id = "customer_2"
        second.import_seq = 1
        second.phone_ciphertext = self.codec.encrypt("+15550000002")
        second.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(second)
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher(), global_max=10)

        async def scenario():
            first = await scheduler.dial_once()
            second = await scheduler.dial_once()
            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            return first, second

        first, second = asyncio.run(scenario())
        self.assertNotEqual(
            self.uow.calls.get(first).task_id,
            self.uow.calls.get(second).task_id,
        )

    def test_slow_adapter_does_not_block_maintenance_loop(self):
        dispatcher = FakeDispatcher()
        scheduler = self._scheduler(dispatcher, global_max=10)
        scheduler.scan_interval_sec = 0.01
        dispatch_started = asyncio.Event()
        release_dispatch = asyncio.Event()
        maintenance_twice = asyncio.Event()
        maintenance_count = 0

        async def dispatch(call_id):
            dispatcher.calls.append(call_id)
            dispatch_started.set()
            await release_dispatch.wait()
            return {"dispatch": "started"}

        async def maintain():
            nonlocal maintenance_count
            maintenance_count += 1
            if maintenance_count >= 2:
                maintenance_twice.set()

        scheduler.dispatcher.dispatch = dispatch
        scheduler.maintain_once = maintain

        async def scenario():
            stop = asyncio.Event()
            running = asyncio.create_task(scheduler.run(stop))
            await asyncio.wait_for(dispatch_started.wait(), timeout=1)
            await asyncio.wait_for(maintenance_twice.wait(), timeout=1)
            stop.set()
            release_dispatch.set()
            await asyncio.wait_for(running, timeout=1)
            self.assertGreaterEqual(maintenance_count, 2)

        asyncio.run(scenario())

    def test_global_capacity_update_applies_without_restarting_scheduler(self):
        second_contact = contact_record("contact_2", "task_1", "b" * 64)
        second_contact.customer_contact_id = "customer_2"
        second_contact.import_seq = 2
        second_contact.phone_ciphertext = self.codec.encrypt("+15550000002")
        second_contact.variables_ciphertext = self.codec.encrypt("{}")
        self.uow.contacts.add(second_contact)
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher(), global_max=1)
        first = asyncio.run(scheduler.scan_once())
        self.assertEqual(len(first), 1)
        self.assertEqual(asyncio.run(scheduler.scan_once()), [])

        quota = GlobalDialQuotaUseCase(self.uow, clock=lambda: NOW)
        quota.update(2, 60, 1, "test")
        second = asyncio.run(scheduler.scan_once())
        self.assertEqual(len(second), 1)
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 2)


if __name__ == "__main__":
    unittest.main()
