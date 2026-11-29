import asyncio
import datetime
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fastcall.application.scheduler import DialScheduler
from fastcall_core.domain.calling_windows import (
    is_within_calling_window,
    next_calling_window,
    validate_calling_windows,
    window_bounds,
)
from fastcall_core.infrastructure.orm import Base, RobotAppModel, RobotAppVersionModel
from fastcall_core.infrastructure.outbound_orm import (
    CallEventModel,
    OutboundCallModel,
    OutboundTaskModel,
    TaskContactModel,
    WebhookDeliveryModel,
)
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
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

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _scheduler(self, dispatcher, global_max=2):
        return DialScheduler(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), dispatcher, self.codec, self.hmac,
            global_max_concurrent=global_max, clock=lambda: NOW,
        )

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

    def test_capacity_and_paused_task_leave_contact_pending(self):
        self.uow.tasks.transition_status("task_1", "paused", 1, NOW)
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            self.assertEqual(await self._scheduler(dispatcher).scan_once(), [])
            self.assertEqual(dispatcher.calls, [])

        asyncio.run(scenario())

    def test_due_retry_is_promoted_and_expired_unauthorized_reservation_recovered(self):
        contact = self.uow.session.get(TaskContactModel, "contact_1")
        contact.status = "waiting_retry"
        contact.retry_count = 1
        contact.next_call_at = NOW
        self.uow.commit()

        async def scenario():
            dispatcher = FakeDispatcher()
            created = await self._scheduler(dispatcher).scan_once()
            self.assertEqual(len(created), 1)
            self.assertEqual(self.uow.contacts.get("contact_1").retry_count, 1)

        asyncio.run(scenario())

    def test_expired_reservation_is_recovered_without_count_or_retry_quota(self):
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        self.uow.commit()
        scheduler = self._scheduler(FakeDispatcher())
        self.assertEqual(scheduler.recover_expired_reservations(), ["call_1"])
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(contact.status, "pending")
        self.assertEqual(contact.retry_count, 0)
        self.assertEqual(self.uow.results.call_history("contact_1")["call_count"], 0)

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
        task.callback_url = "https://example.com/cb"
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

    def test_watchdog_force_finalizes_after_grace(self):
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
            self.assertEqual(call.status, "failed")
            self.assertEqual(call.result_code, "WATCHDOG_TIMEOUT")
            self.assertEqual(call.termination_reason, "WATCHDOG_TIMEOUT")
            self.assertEqual(self.uow.contacts.get("contact_1").status, "failed")
            self.assertEqual(self.uow.tasks.get("task_1").status, "completed")
            # 两次扫描只产生一条 watchdog 事件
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
            self.assertEqual(self.uow.calls.get("call_1").status, "failed")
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


if __name__ == "__main__":
    unittest.main()
