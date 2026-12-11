import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastcall_core.infrastructure.routing_orm import (
    AdapterCellModel,
    SipTrunkHealthModel,
    SipTrunkModel,
    TenantTrunkGrantModel,
)
from fastcall_adapter.infrastructure.cell_repository import SqlAlchemyCellRepository
from fastcall_core.infrastructure.database import Database
from fastcall_core.infrastructure.outbound_orm import SchedulerStateModel
from fastcall_core.infrastructure.outbound_repositories import SqlAlchemyOutboundCallRepository
from fastcall_core.infrastructure.session_repository import SqlAlchemyAgentSessionRepository
from fastcall_core.infrastructure.tenant_orm import TenantModel


class LockOrderTests(unittest.TestCase):
    def test_routed_lock_order_places_tenant_before_trunk(self):
        session = MagicMock()
        repository = SqlAlchemyAgentSessionRepository(session)
        repository.calls.get = MagicMock(return_value=SimpleNamespace(
            id="call_1", task_id="task_1", contact_id="contact_1",
            tenant_id="tenant_default", trunk_id="trunk_1",
        ))
        repository.tasks.get_for_update = MagicMock()
        repository.contacts.get_for_update = MagicMock()
        repository.calls.get_for_update = MagicMock()

        repository.lock_routed("call_1")

        locked_entities = [
            call.args[0].column_descriptions[0]["entity"]
            for call in session.execute.call_args_list
        ]
        self.assertEqual(locked_entities, [
            AdapterCellModel,
            TenantModel,
            SipTrunkModel,
            TenantTrunkGrantModel,
            SipTrunkHealthModel,
        ])

    def test_cell_registration_locks_scheduler_state_before_cell(self):
        session = MagicMock()
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        result.scalars.return_value.all.return_value = []
        session.execute.return_value = result

        SqlAlchemyCellRepository(session).register(
            "cell-a", "http://cell-a:8767", 50, "boot-a", "fs-a"
        )

        locked_entities = [
            call.args[0].column_descriptions[0]["entity"]
            for call in session.execute.call_args_list[:2]
        ]
        self.assertEqual(locked_entities, [SchedulerStateModel, AdapterCellModel])

    def test_app_capacity_aggregate_does_not_lock_task_or_call_rows(self):
        session = MagicMock()
        SqlAlchemyOutboundCallRepository(session).count_active_by_app("app_1")
        statement = session.execute.call_args.args[0]
        self.assertIsNone(statement._for_update_arg)

    def test_app_quota_current_read_uses_read_committed_without_row_locks(self):
        session = MagicMock()
        SqlAlchemyOutboundCallRepository(session).count_active_by_app("app_1")
        statement = session.execute.call_args.args[0]
        self.assertIsNone(statement._for_update_arg)
        self.assertNotIn("JOIN", str(statement))

        with patch(
            "fastcall_core.infrastructure.database.create_engine"
        ) as create_engine:
            Database.create("mysql+pymysql://unused:unused@localhost/unused")
        self.assertEqual(
            create_engine.call_args.kwargs["isolation_level"], "READ COMMITTED"
        )


if __name__ == "__main__":
    unittest.main()
