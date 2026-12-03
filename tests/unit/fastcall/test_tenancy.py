import unittest

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.application.console_users import seed_console_owner
from fastcall.application.outbound_tasks import OutboundTasksUseCase
from fastcall.application.tenancy import seed_default_tenancy
from fastcall.domain.passwords import hash_password
from fastcall.infrastructure.tenant_orm import (
    OrganizationMembershipModel,
    TenantMembershipModel,
)
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.settings import Settings
from fastcall_core.application.records import RobotAppRecord
from fastcall_core.domain.tenancy import (
    DEFAULT_ORGANIZATION_ID, DEFAULT_TENANT_ID, TenantScope,
)
from fastcall_core.infrastructure.orm import Base, ConsoleUserModel


class DefaultTenancyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token", "admin",
            hash_password("correct-password"), "x" * 48,
        )

    def tearDown(self):
        self.engine.dispose()

    def test_seed_is_idempotent_and_backfills_existing_roles(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(self.settings, uow)
        from fastcall_core.application.dto import utcnow
        now = utcnow()
        uow.console_users.add(ConsoleUserModel(
            id="operator-1", email="operator@example.com",
            password_hash=hash_password("operator-password"), display_name="Operator",
            role="operator", status="active", auth_version=0,
            created_at=now, updated_at=now,
        ))
        uow.commit()

        seed_default_tenancy(uow, synchronize_legacy_roles=True)
        seed_default_tenancy(uow, synchronize_legacy_roles=True)

        self.assertIsNotNone(uow.tenants.get_organization(DEFAULT_ORGANIZATION_ID))
        self.assertIsNotNone(uow.tenants.get_tenant(DEFAULT_TENANT_ID))
        self.assertEqual(self.sessions().execute(
            select(func.count(OrganizationMembershipModel.id))
        ).scalar_one(), 1)
        self.assertEqual(self.sessions().execute(
            select(func.count(TenantMembershipModel.id))
        ).scalar_one(), 1)
        membership = uow.tenants.get_tenant_membership(DEFAULT_TENANT_ID, "operator-1")
        self.assertEqual(membership.role, "operator")
        self.assertEqual(membership.status, "active")

        user = uow.console_users.get("operator-1")
        user.role = "admin"
        user.status = "disabled"
        uow.commit()
        seed_default_tenancy(uow, synchronize_legacy_roles=True)
        membership = uow.tenants.get_tenant_membership(DEFAULT_TENANT_ID, "operator-1")
        self.assertEqual(membership.role, "admin")
        self.assertEqual(membership.status, "disabled")
        uow.close()

    def test_task_inherits_robot_ownership(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        from fastcall_core.application.dto import utcnow
        now = utcnow()
        uow.apps.add(RobotAppRecord(
            id="app-x", organization_id="org-x", tenant_id="tenant-x",
            app_code="robot-x", name="Robot X", enabled=True,
            draft_json={"app": {"code": "robot-x", "name": "Robot X"}},
            draft_revision=1, created_at=now, updated_at=now,
        ))
        task = OutboundTasksUseCase(
            uow, None, None, scope=TenantScope("org-x", "tenant-x")
        ).create("task-x", {
            "name": "Task X", "robot_code": "robot-x", "timezone": "UTC",
            "default_country_code": "1", "scheduled_start_at": None,
            "scheduled_end_at": None, "calling_windows": [], "excluded_dates": [],
            "max_concurrent_calls": 1, "calls_per_minute": 60,
            "retry_policy": {"max_retries": 0, "retry_intervals_sec": [], "retry_on": []},
            "callback_url": None, "callback_secret_ref": None,
        })
        stored = uow.tasks.get(task["task_id"])
        self.assertEqual((stored.organization_id, stored.tenant_id), ("org-x", "tenant-x"))
        uow.close()


if __name__ == "__main__":
    unittest.main()
