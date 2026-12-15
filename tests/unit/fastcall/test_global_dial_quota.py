import datetime
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase
from fastcall_core.infrastructure.orm import Base, RobotConfigAuditLogModel
from fastcall_core.infrastructure.outbound_orm import SchedulerStateModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.main import create_app
from fastcall.settings import Settings


NOW = datetime.datetime(2026, 1, 2, 3, 4, 5)


class GlobalDialQuotaTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token", admin_token="admin-token",
        )
        app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
        )
        self.client = TestClient(app)
        self.admin = {"Authorization": "Bearer admin-token", "X-Actor-Id": "operator"}

    def tearDown(self):
        self.engine.dispose()

    def test_get_is_read_only_and_scheduler_initializes_environment_values_once(self):
        response = self.client.get("/adminapi/v1/dial-quota", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["quota_version"], 0)
        self.assertIsNone(response.json()["max_concurrent_calls"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        self.assertIsNone(uow.session.get(SchedulerStateModel, 1))
        uow.close()

        uow = SqlAlchemyUnitOfWork(self.sessions())
        initialized = GlobalDialQuotaUseCase(uow, clock=lambda: NOW).initialize(7, 120)
        self.assertEqual(initialized["max_concurrent_calls"], 7)
        self.assertEqual(initialized["calls_per_minute"], 120)
        GlobalDialQuotaUseCase(uow, clock=lambda: NOW).initialize(50, 60)
        state = uow.session.get(SchedulerStateModel, 1)
        self.assertEqual((state.max_concurrent_calls, state.calls_per_minute), (7, 120))
        self.assertEqual(state.quota_version, 1)
        uow.close()

    def test_admin_updates_quota_without_restart_and_writes_audit(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        GlobalDialQuotaUseCase(uow, clock=lambda: NOW).initialize(7, 120)
        uow.close()

        response = self.client.put(
            "/adminapi/v1/dial-quota", headers=self.admin,
            json={
                "max_concurrent_calls": 12, "calls_per_minute": 30,
                "expected_quota_version": 1,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["quota_version"], 2)
        self.assertEqual(response.json()["max_concurrent_calls"], 12)

        uow = SqlAlchemyUnitOfWork(self.sessions())
        state = uow.session.get(SchedulerStateModel, 1)
        self.assertEqual(state.next_dial_at, state.updated_at + datetime.timedelta(seconds=2))
        audit = uow.session.query(RobotConfigAuditLogModel).one()
        self.assertEqual(audit.action, "scheduler.quota.update")
        self.assertEqual(audit.actor, "operator")
        self.assertEqual(audit.object_id, "1")
        uow.close()

        conflict = self.client.put(
            "/adminapi/v1/dial-quota", headers=self.admin,
            json={
                "max_concurrent_calls": 20, "calls_per_minute": 60,
                "expected_quota_version": 1,
            },
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["error"]["code"], "GLOBAL_QUOTA_VERSION_CONFLICT")

    def test_admin_api_requires_deployment_token_and_actor(self):
        response = self.client.get("/adminapi/v1/dial-quota")
        self.assertEqual(response.status_code, 401)
        response = self.client.get(
            "/adminapi/v1/dial-quota", headers={"Authorization": "Bearer admin-token"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "ACTOR_REQUIRED")

    def test_explicit_first_configuration_uses_version_zero(self):
        response = self.client.put(
            "/adminapi/v1/dial-quota", headers=self.admin,
            json={
                "max_concurrent_calls": 3, "calls_per_minute": 90,
                "expected_quota_version": 0,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["quota_version"], 1)
        self.assertEqual(response.json()["calls_per_minute"], 90)
