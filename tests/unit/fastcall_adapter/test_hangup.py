import asyncio
import datetime
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fastcall_adapter.application.hangup import ReconcileHangupsUseCase
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import (
    WebhookEndpointModel,
    CallEventModel,
    OutboundCallModel,
    OutboundTaskModel,
    WebhookDeliveryModel,
)
from fastcall.application.task_control import CancelTaskUseCase
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.test_outbound_repositories import (
    NOW,
    contact_record,
    task_record,
)


class FakeHangupClient:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    async def hangup(self, call_id):
        self.calls.append(call_id)
        if self.fail:
            raise TimeoutError("adapter unavailable")


class FakeGateway:
    def __init__(self):
        self.killed = []

    async def kill_channel(self, channel_uuid, cause):
        self.killed.append((channel_uuid, cause))


class HangupFlowTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.uow.tasks.add(task_record())
        self.uow.contacts.add(contact_record())
        self.uow.commit()
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "talking"
        call.freeswitch_uuid = "channel-1"
        self.uow.commit()

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _cancel(self, client, hangup_active=True):
        task = self.uow.tasks.get("task_1")
        return asyncio.run(CancelTaskUseCase(
            self.uow, client, clock=lambda: NOW
        ).execute("task_1", task.state_version, hangup_active))

    def _instructions(self):
        return self.uow.session.query(CallEventModel).filter_by(
            event_type="call.hangup_requested"
        ).all()

    def test_cancel_persists_instruction_and_immediate_failure_is_not_cancel_failure(self):
        client = FakeHangupClient(fail=True)
        result = self._cancel(client)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(client.calls, ["call_1"])
        self.assertEqual(len(self._instructions()), 1)
        self.assertEqual(self.uow.event_worker.claim_due(NOW, "ordinary"), [])

    def test_cancel_without_hangup_does_not_create_instruction(self):
        client = FakeHangupClient()
        result = self._cancel(client, hangup_active=False)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(client.calls, [])
        self.assertEqual(self._instructions(), [])

    def test_reconciliation_waits_for_terminal_and_recovers_after_restart(self):
        self._cancel(FakeHangupClient(fail=True))
        gateway = FakeGateway()
        now = [NOW]
        first = ReconcileHangupsUseCase(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()),
            gateway, clock=lambda: now[0], owner="adapter-1",
        )
        self.assertEqual(
            asyncio.run(first.run_once()), [(self._instructions()[0].id, "waiting")]
        )
        self.assertEqual(gateway.killed, [("channel-1", "NORMAL_CLEARING")])

        now[0] = NOW + datetime.timedelta(seconds=2)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "cancelled"
        self.uow.commit()
        restarted = ReconcileHangupsUseCase(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()),
            gateway, clock=lambda: now[0], owner="adapter-2",
        )
        instruction_id = self._instructions()[0].id
        self.assertEqual(asyncio.run(restarted.run_once()), [(instruction_id, "processed")])
        self.assertEqual(len(gateway.killed), 1)
        self.assertEqual(self._instructions()[0].process_status, "processed")

    def test_other_cell_hangup_instruction_is_not_claimed(self):
        self._cancel(FakeHangupClient(fail=True))
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.cell_id = "cell-b"
        call.freeswitch_instance_id = "fs-b"
        self.uow.commit()
        gateway = FakeGateway()
        reconcile = ReconcileHangupsUseCase(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            clock=lambda: NOW, owner="adapter-1",
        )

        self.assertEqual(asyncio.run(reconcile.run_once()), [])
        self.assertEqual(gateway.killed, [])
        self.assertEqual(self._instructions()[0].process_status, "pending")

    def _enqueue_watchdog_instruction(self, observed_status, expected_version):
        import hashlib
        import json
        payload = {
            "task_id": "task_1", "contact_id": "contact_1", "call_id": "call_1",
            "reason": "WATCHDOG_TIMEOUT", "observed_status": observed_status,
            "expected_state_version": expected_version,
        }
        payload_hash = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        self.uow.session.add(CallEventModel(
            id="evt_watchdog", source="fastcall",
            event_id="call.hangup_requested:watchdog:call_1:1",
            event_type="call.hangup_requested", task_id="task_1",
            contact_id="contact_1", call_id="call_1", occurred_at=NOW,
            received_at=NOW, payload_json=payload, payload_hash=payload_hash,
            process_status="pending", process_attempts=0, next_process_at=NOW,
        ))
        self.uow.commit()

    def test_stale_watchdog_instruction_is_discarded_when_call_recovered(self):
        call = self.uow.calls.get("call_1")
        self._enqueue_watchdog_instruction("ringing", call.state_version - 1)
        gateway = FakeGateway()
        reconcile = ReconcileHangupsUseCase(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            clock=lambda: NOW, owner="adapter-1",
        )
        self.assertEqual(asyncio.run(reconcile.run_once()), [("evt_watchdog", "stale")])
        self.assertEqual(gateway.killed, [])
        self.assertEqual(self._instructions()[0].process_status, "processed")

    def test_watchdog_instruction_with_matching_state_hangs_up(self):
        call = self.uow.calls.get("call_1")
        self._enqueue_watchdog_instruction("talking", call.state_version)
        gateway = FakeGateway()
        reconcile = ReconcileHangupsUseCase(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            clock=lambda: NOW, owner="adapter-1",
        )
        self.assertEqual(asyncio.run(reconcile.run_once()), [("evt_watchdog", "waiting")])
        self.assertEqual(gateway.killed, [("channel-1", "NORMAL_CLEARING")])

    def test_cancel_does_not_lock_call_before_terminal_contact_order(self):
        with patch.object(
            self.uow.calls, "get_for_update",
            side_effect=AssertionError("Call must not be locked before Contact"),
        ):
            result = self._cancel(FakeHangupClient())
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(len(self._instructions()), 1)

    def test_cancel_finalizes_unauthorized_reservation_without_requeue(self):
        task = self.uow.session.get(OutboundTaskModel, "task_1")
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "reserved"
        call.dial_requested_at = None
        self.uow.commit()
        client = FakeHangupClient()
        result = self._cancel(client)
        contact = self.uow.contacts.get("contact_1")
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(contact.status, "cancelled")
        self.assertIsNone(contact.active_call_id)
        self.assertEqual(contact.final_result_code, "CANCELLED")
        self.assertEqual(self.uow.calls.get("call_1").status, "cancelled")
        self.assertEqual(client.calls, [])
        self.assertEqual(self._instructions(), [])
        self.assertEqual(self.uow.session.query(WebhookDeliveryModel).filter_by(
            event_type="contact.completed"
        ).count(), 1)


if __name__ == "__main__":
    unittest.main()
