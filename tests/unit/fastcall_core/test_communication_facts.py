import datetime
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall_core.application.communication_facts import CommunicationFactProjector
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall_core.infrastructure.tenant_orm import TenantModel
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class CommunicationFactProjectorTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.uow.session.add(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.tasks.add(task_record())
        self.uow.contacts.add(contact_record())
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.freeswitch_uuid = "channel-1"
        call.answered_at = NOW
        self.uow.commit()

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _project(self, event_type, occurred_at, *, event_id=None, channel="channel-1", source_timestamp="auto"):
        event_id = event_id or f"event-{event_type}-{occurred_at.timestamp()}"
        if source_timestamp == "auto":
            source_timestamp = str(int(
                occurred_at.replace(tzinfo=datetime.timezone.utc).timestamp() * 1_000_000
            ))
        self.uow.session.add(CallEventModel(
            id=event_id, source="freeswitch", event_id=event_id, event_type=event_type,
            task_id="task_1", contact_id="contact_1", call_id="call_1",
            occurred_at=occurred_at, received_at=occurred_at,
            payload_json={
                "channel_uuid": channel,
                "origination_uuid": "origin_1",
                "source_timestamp": source_timestamp,
            },
            payload_hash="test", process_status="processed", process_owner=None,
            process_lease_until=None, process_attempts=1, next_process_at=None,
            processed_at=occurred_at, last_error=None,
        ))
        self.uow.commit()
        return CommunicationFactProjector(self.uow).execute(event_id)

    def test_late_terminal_event_completes_facts_without_changing_call_state_version(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "succeeded"
        state_version = call.state_version
        self.uow.commit()

        self._project("CHANNEL_ANSWER", NOW)
        self._project("CHANNEL_DESTROY", NOW + datetime.timedelta(seconds=61))

        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_started_at, NOW)
        self.assertEqual(call.communication_ended_at, NOW + datetime.timedelta(seconds=61))
        self.assertEqual(call.communication_channel_uuid, "channel-1")
        self.assertEqual(call.communication_fact_status, "ready")
        self.assertEqual(call.communication_fact_version, 2)
        self.assertEqual(call.state_version, state_version)
        self.assertEqual(call.status, "succeeded")

    def test_create_and_terminal_event_confirm_line_attempt_and_unanswered(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.answered_at = None
        call.status = "failed"
        self.uow.commit()
        started = NOW - datetime.timedelta(seconds=5)
        self._project("CHANNEL_CREATE", started, event_id="create-unanswered")
        self._project("CHANNEL_HANGUP_COMPLETE", NOW, event_id="end-unanswered")

        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.line_attempt_at, started)
        self.assertEqual(call.unanswered_confirmed_at, NOW)
        self.assertIsNone(call.communication_started_at)
        self.assertEqual(self.uow.communication_facts.list_recovery_call_ids(), ["call_1"])

    def test_out_of_order_events_pair_by_channel_and_do_not_change_existing_end(self):
        later = NOW + datetime.timedelta(seconds=90)
        earliest_end = NOW + datetime.timedelta(seconds=60)
        self._project("CHANNEL_DESTROY", later, event_id="end-later")
        self._project("CHANNEL_HANGUP_COMPLETE", earliest_end, event_id="end-first")
        self._project("CHANNEL_ANSWER", NOW, event_id="answer")
        CommunicationFactProjector(self.uow).execute("end-first")

        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_started_at, NOW)
        self.assertEqual(call.communication_ended_at, earliest_end)
        self.assertEqual(call.communication_fact_status, "ready")
        self.assertEqual(call.communication_fact_version, 3)

    def test_missing_source_timestamp_waits_for_reliable_fact(self):
        self._project("CHANNEL_ANSWER", NOW, source_timestamp=None)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "fact_pending")
        self.assertIsNone(call.communication_started_at)

        self._project("CHANNEL_ANSWER", NOW, event_id="reliable-answer")
        self._project("CHANNEL_DESTROY", NOW + datetime.timedelta(seconds=1), event_id="reliable-end")
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "ready")

    def test_answer_with_invalid_timestamp_is_not_confirmed_unanswered(self):
        self._project("CHANNEL_ANSWER", NOW, event_id="unreliable-answer", source_timestamp=None)
        self._project("CHANNEL_DESTROY", NOW + datetime.timedelta(seconds=1), event_id="end-after-unreliable-answer")
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertIsNone(call.unanswered_confirmed_at)
        self.assertEqual(call.communication_fact_status, "fact_pending")

    def test_hangup_complete_preferred_over_destroy_even_when_later(self):
        destroy_at = NOW + datetime.timedelta(seconds=50)
        hangup_complete_at = NOW + datetime.timedelta(seconds=60)
        self._project("CHANNEL_ANSWER", NOW, event_id="answer-priority")
        self._project("CHANNEL_DESTROY", destroy_at, event_id="destroy-priority")
        self._project("CHANNEL_HANGUP_COMPLETE", hangup_complete_at, event_id="complete-priority")

        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_ended_at, hangup_complete_at)
        self.assertEqual(call.communication_fact_status, "ready")

    def test_rebuild_recovers_incomplete_projection(self):
        self._project("CHANNEL_ANSWER", NOW, event_id="answer-recovery")
        self._project("CHANNEL_DESTROY", NOW + datetime.timedelta(seconds=1), event_id="end-recovery")
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.communication_started_at = None
        call.communication_ended_at = None
        call.communication_fact_status = None
        call.answered_at = None
        call.status = "succeeded"
        self.uow.commit()

        self.assertEqual(self.uow.communication_facts.list_recovery_call_ids(), ["call_1"])
        CommunicationFactProjector(self.uow).rebuild("call_1")
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "ready")
        self.assertEqual(call.communication_ended_at, NOW + datetime.timedelta(seconds=1))

    def test_recovery_pages_include_ready_calls_for_late_priority_events(self):
        self._project("CHANNEL_ANSWER", NOW, event_id="answer-page")
        self._project("CHANNEL_DESTROY", NOW + datetime.timedelta(seconds=1), event_id="end-page")
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "succeeded"
        self.uow.commit()

        self.assertEqual(self.uow.communication_facts.list_recovery_call_ids(limit=1), ["call_1"])
        self.assertEqual(self.uow.communication_facts.list_recovery_call_ids(after_id="call_1"), [])

    def test_overflow_source_timestamp_is_pending(self):
        self._project("CHANNEL_ANSWER", NOW, source_timestamp=str(2**70))
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "fact_pending")
        self.assertIsNone(call.communication_started_at)

    def test_end_before_start_is_exception(self):
        self._project("CHANNEL_ANSWER", NOW, event_id="answer-invalid")
        self._project(
            "CHANNEL_DESTROY", NOW - datetime.timedelta(seconds=1), event_id="end-invalid"
        )
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "exception")

    def test_mark_exception_prevents_future_ready_projection(self):
        CommunicationFactProjector(self.uow).mark_exception("call_1")
        self.assertFalse(self._project("CHANNEL_ANSWER", NOW, event_id="answer-blocked"))
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "exception")

    def test_channel_conflict_marks_exception_without_overwriting_facts(self):
        self._project("CHANNEL_ANSWER", NOW)
        version = self.uow.session.get(OutboundCallModel, "call_1").communication_fact_version

        self._project("CHANNEL_DESTROY", NOW + datetime.timedelta(seconds=1), channel="other-channel")

        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.communication_fact_status, "exception")
        self.assertEqual(call.communication_started_at, NOW)
        self.assertIsNone(call.communication_ended_at)
        self.assertEqual(call.communication_fact_version, version + 1)


if __name__ == "__main__":
    unittest.main()
