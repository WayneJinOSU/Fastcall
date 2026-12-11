import unittest
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fastcall_adapter.application.cells import CellRegistrationService
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_adapter.settings import Settings
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.routing_orm import AdapterCellModel
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class CellRegistrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    def tearDown(self):
        self.engine.dispose()

    def service(self, gateway, boot_id):
        return CellRegistrationService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()),
            gateway, "cell-default", "http://adapter:8767", 50, boot_id,
        )

    def cell(self):
        with self.sessions() as session:
            return session.get(AdapterCellModel, "cell-default")

    async def test_registration_heartbeat_and_stale_writer_fencing(self):
        gateway = AsyncMock()
        gateway.instance_id.return_value = "fs-a"
        first = self.service(gateway, "boot-a")
        await first.initialize()
        self.assertEqual(self.cell().registration_epoch, 1)
        self.assertEqual(self.cell().freeswitch_instance_id, "fs-a")
        await first.run_once()

        second = self.service(gateway, "boot-b")
        await second.initialize()
        self.assertEqual(self.cell().registration_epoch, 2)
        with self.assertRaisesRegex(RuntimeError, "ownership was lost"):
            await first.run_once()

        gateway.instance_id.return_value = "fs-b"
        with self.assertRaisesRegex(RuntimeError, "incarnation changed"):
            await second.run_once()

    async def test_new_freeswitch_incarnation_closes_old_calls_and_events(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.tasks.add(task_record())
        uow.contacts.add(contact_record())
        uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = uow.session.get(OutboundCallModel, "call_1")
        call.status = "talking"
        call.dial_requested_at = NOW
        call.cell_id = "cell-default"
        call.freeswitch_instance_id = "fs-old"
        uow.session.add(CallEventModel(
            id="event-old", source="freeswitch", event_id="fs-old:event",
            event_type="CHANNEL_ANSWER", task_id="task_1", contact_id="contact_1",
            call_id="call_1", occurred_at=NOW, received_at=NOW,
            payload_json={"call_id": "call_1"}, payload_hash="a" * 64,
            process_status="observed", process_attempts=0,
        ))
        uow.commit()
        uow.close()
        gateway = AsyncMock()
        gateway.instance_id.return_value = "fs-new"

        await self.service(gateway, "boot-new").initialize()
        verify = SqlAlchemyAdapterUnitOfWork(self.sessions())
        call = verify.calls.get("call_1")
        contact = verify.contacts.get("contact_1")
        event = verify.session.get(CallEventModel, "event-old")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.result_code, "FREESWITCH_RESTARTED")
        self.assertEqual(contact.status, "failed")
        self.assertIsNone(contact.active_call_id)
        self.assertEqual(event.process_status, "processed")
        verify.close()

    async def test_null_legacy_call_is_closed_when_registered_incarnation_changes(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.tasks.add(task_record())
        uow.contacts.add(contact_record())
        uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = uow.session.get(OutboundCallModel, "call_1")
        call.status = "talking"
        call.dial_requested_at = NOW
        uow.session.add(AdapterCellModel(
            id="cell-default", dispatch_url="http://adapter:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-old", registration_epoch=1,
            freeswitch_instance_id="fs-old", last_heartbeat_at=NOW,
            created_at=NOW, updated_at=NOW,
        ))
        uow.commit()
        uow.close()
        interrupted = SqlAlchemyAdapterUnitOfWork(self.sessions())
        interrupted.cells.register(
            "cell-default", "http://adapter:8767", 50, "boot-new", "fs-new"
        )
        interrupted.commit()
        interrupted.close()
        gateway = AsyncMock()
        gateway.instance_id.return_value = "fs-new"

        await self.service(gateway, "boot-new").initialize()
        verify = SqlAlchemyAdapterUnitOfWork(self.sessions())
        call = verify.calls.get("call_1")
        self.assertEqual(call.status, "failed")
        self.assertEqual(call.result_code, "FREESWITCH_RESTARTED")
        self.assertIsNone(verify.contacts.get("contact_1").active_call_id)
        self.assertEqual(
            verify.cells.get("cell-default").previous_freeswitch_instance_id, "fs-old"
        )
        verify.close()

    async def test_registration_lock_refreshes_existing_identity(self):
        uow = SqlAlchemyAdapterUnitOfWork(self.sessions())
        uow.cells.register(
            "cell-default", "http://adapter:8767", 50, "boot-a", "fs-a"
        )
        uow.commit()
        with self.sessions() as other:
            cell = other.get(AdapterCellModel, "cell-default")
            cell.adapter_boot_id = "boot-b"
            cell.registration_epoch = 5
            other.commit()

        epoch = uow.cells.register(
            "cell-default", "http://adapter:8767", 50, "boot-c", "fs-a"
        )
        self.assertEqual(epoch, 6)
        uow.close()

    async def test_phase_one_rejects_non_default_cell(self):
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            admin_token="admin", adapter_token="adapter", agent_token="agent",
            media_token="media", cell_id="cell-b",
        )
        with self.assertRaisesRegex(RuntimeError, "cell-default"):
            settings.validate()
