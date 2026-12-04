import asyncio
import datetime
import os
import time
import unittest
from collections import Counter

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from fastcall.application.scheduler import DialScheduler
from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall.application.trunk_admin import TrunkAdminUseCase
from fastcall.application.robot_apps import RobotAppsUseCase
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.tenancy import TenantScope
from fastcall_core.infrastructure.outbound_orm import (
    OutboundCallModel, OutboundTaskModel, TaskContactModel,
)
from fastcall_core.infrastructure.orm import Base
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.main import create_app
from fastcall.settings import Settings
from fastcall_core.infrastructure.tenant_orm import TenantModel
from tests.integration.fastcall_mysql import test_mysql as mysql_test


class ActiveDispatcher:
    def __init__(self):
        self.dispatch_times = []

    async def dispatch(self, call_id):
        uow = self.uow_factory()
        try:
            now = utcnow()
            call = uow.calls.get(call_id)
            uow.calls.get_for_update(call_id)
            model = uow.session.get(OutboundCallModel, call_id)
            model.status = "talking"
            model.dial_requested_at = now
            model.dialing_at = now
            model.conversation_started_at = now
            model.session_ready_at = now
            model.session_state = "ready"
            task = uow.session.get(OutboundTaskModel, call.task_id)
            task.next_dial_at = now + datetime.timedelta(seconds=1)
            task.last_dispatched_at = now
            state = uow.scheduler_state.initialize()
            state.next_dial_at = now + datetime.timedelta(seconds=1)
            uow.commit()
            self.dispatch_times.append(time.time())
        finally:
            uow.close()


class ControlPlaneLoadTests(unittest.TestCase):
    def setUp(self):
        if os.getenv("FASTCALL_RUN_CONTROL_PLANE_LOAD") != "1":
            self.skipTest("Explicit FASTCALL_RUN_CONTROL_PLANE_LOAD=1 is required")
        self.database_url = os.getenv("FASTCALL_TEST_DATABASE_URL")
        if not self.database_url or not self.database_url.startswith("mysql+pymysql://"):
            raise RuntimeError("Control-plane load requires a dedicated MySQL test database")
        self.engine = create_engine(self.database_url)
        self.sessions = sessionmaker(
            self.engine, expire_on_commit=False
        )
        self.mysql = mysql_test.MySQLIntegrationTests()
        self.mysql.database_url = self.database_url
        self.mysql.engine = self.engine
        self.mysql._drop_schema()
        self.mysql._initialize_schema()

    def tearDown(self):
        self.mysql._drop_schema()
        self.engine.dispose()

    def test_control_plane_load(self):
        duration_sec = int(os.getenv("FASTCALL_LOAD_DURATION_SEC", "3600"))
        expected_contacts = int(os.getenv("FASTCALL_LOAD_CONTACT_COUNT", "10000"))
        if expected_contacts < 1:
            raise RuntimeError("FASTCALL_LOAD_CONTACT_COUNT must be positive")
        if duration_sec < 3600 and os.getenv("FASTCALL_LOAD_ALLOW_SHORT") != "1":
            raise RuntimeError("Short control-plane runs require FASTCALL_LOAD_ALLOW_SHORT=1")
        if duration_sec >= 3600 and expected_contacts < 3500:
            raise RuntimeError("The one-hour rate gate requires at least 3500 contacts")
        scope = TenantScope("org_default", "tenant_default")
        uow = SqlAlchemyUnitOfWork(self.sessions())
        now = utcnow()
        uow.tenants.add_tenant(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=now, updated_at=now,
        ))
        uow.commit()
        uow.close()
        settings = Settings(
            "test", self.database_url, "management-load", "resolve-load",
            "load-admin", "unused", "x" * 48, openapi_token="openapi-load",
        )
        codec = SecretCodec({"v1": b"k" * 32}, "v1")
        hmac = PhoneHmac({"v1": b"h" * 32}, "v1")
        app = create_app(
            settings=settings, uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False, secret_codec=codec, phone_hmac=hmac,
        )
        client = TestClient(app)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        created_app = RobotAppsUseCase(uow).create(
            "load-robot", "Load Robot", self._config(), "load"
        )
        self._publish(uow, created_app["app_id"])
        trunk = TrunkAdminUseCase(uow, scope).create_trunk({
            "code": "load-trunk", "display_name": "Load Trunk", "provider": "test",
            "destination_prefix": "1", "max_concurrent_calls": 225,
            "calls_per_minute": 60, "host": "sip.example.com", "register": False,
        }, "load")
        health = uow.routing.get_health(trunk["trunk_id"])
        health.apply_state = "applied"
        health.applied_config_revision = 1
        health.health_observed_config_revision = 1
        TrunkAdminUseCase(uow, scope).update_trunk(
            trunk["trunk_id"], {"admin_status": "enabled"}, 1, "load"
        )
        TrunkAdminUseCase(uow, scope).create_grant(
            trunk["trunk_id"], "tenant_default",
            {"max_concurrent_calls": 225, "calls_per_minute": 60}, "load",
        )
        health = uow.routing.get_health(trunk["trunk_id"])
        health.inventory_present = True
        health.health_state = "healthy"
        health.registration_state = "reged"
        health.observed_at = utcnow()
        uow.commit()
        uow.close()
        payload = {
            "name": f"{expected_contacts} contact control-plane load", "robot_code": "load-robot", "timezone": "UTC",
            "default_country_code": "1", "max_concurrent_calls": 225,
            "calls_per_minute": 60,
            "retry_policy": {"max_retries": 0, "retry_intervals_sec": [], "retry_on": []},
        }
        headers = {"Authorization": "Bearer openapi-load"}
        response = client.put(
            f"/openapi/v1/outbound-tasks/load-{expected_contacts}", json=payload, headers=headers
        )
        self.assertEqual(response.status_code, 200, response.text)
        task_id = response.json()["task_id"]
        import_started = time.time()
        for batch_start in range(0, expected_contacts, 500):
            batch_size = min(500, expected_contacts - batch_start)
            contacts = [
                {
                    "customer_contact_id": f"contact-{batch_start + index}",
                    "phone": f"+1202555{batch_start + index:04d}",
                    "variables": {"user_name": "Load"},
                }
                for index in range(batch_size)
            ]
            response = client.post(
                f"/openapi/v1/outbound-tasks/{task_id}/contacts",
                json={"contacts": contacts}, headers=headers,
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(response.json()["accepted_contacts"]), batch_size)
        response = client.post(
            f"/openapi/v1/outbound-tasks/{task_id}/start",
            json={"expected_state_version": 1}, headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        import_elapsed = time.time() - import_started

        async def occupy():
            dispatcher = ActiveDispatcher()
            dispatcher.uow_factory = lambda: SqlAlchemyUnitOfWork(self.sessions())
            scheduler = DialScheduler(
                dispatcher.uow_factory, dispatcher, codec, hmac,
                global_max_concurrent=225, global_calls_per_minute=60,
                reservation_timeout_sec=duration_sec + 3600,
                watchdog_pre_answer_timeout_sec=duration_sec + 3600,
                watchdog_answered_timeout_sec=duration_sec + 3600,
                watchdog_talking_timeout_sec=duration_sec + 3600,
            )
            active_statuses = (
                "reserved", "dialing", "ringing", "answered", "talking", "checking", "unknown",
            )
            active_samples = []

            def finish_expired_calls():
                uow = dispatcher.uow_factory()
                try:
                    expired_at = utcnow() - datetime.timedelta(seconds=180)
                    expired = uow.session.execute(
                        select(OutboundCallModel.id).where(
                            OutboundCallModel.status == "talking",
                            OutboundCallModel.conversation_started_at <= expired_at,
                        ).order_by(OutboundCallModel.conversation_started_at).limit(200)
                    ).scalars().all()
                    for call_id in expired:
                        FinalizeCallUseCase(uow).execute(
                            call_id, "succeeded", "USER_HANGUP", "succeeded", commit=False
                        )
                    uow.commit()
                except Exception:
                    uow.rollback()
                    raise
                finally:
                    uow.close()

            started = deadline = time.time()
            deadline += duration_sec
            last_report = started
            scan_count = 0
            while time.time() < deadline:
                finish_expired_calls()
                await scheduler.scan_once()
                scan_count += 1
                with self.sessions() as session:
                    active = session.execute(
                        select(func.count(OutboundCallModel.id)).where(
                            OutboundCallModel.status.in_(active_statuses)
                        )
                    ).scalar_one()
                sampled_at = time.time()
                active_samples.append((sampled_at - started, active))
                if sampled_at - last_report >= 60:
                    print({
                        "elapsed_seconds": int(sampled_at - started),
                        "authorized_calls": len(dispatcher.dispatch_times),
                        "active_calls": active,
                    }, flush=True)
                    last_report = sampled_at
                health_uow = SqlAlchemyUnitOfWork(self.sessions())
                try:
                    current = health_uow.routing.get_health(trunk["trunk_id"])
                    current.observed_at = utcnow()
                    health_uow.commit()
                finally:
                    health_uow.close()
                await asyncio.sleep(0.05)
            return dispatcher, scan_count, active_samples

        dispatcher, scan_count, active_samples = asyncio.run(occupy())
        with self.sessions() as session:
            contact_count = session.execute(
                select(func.count(TaskContactModel.id)).where(TaskContactModel.task_id == task_id)
            ).scalar_one()
            statuses = session.execute(
                select(OutboundCallModel.status, func.count())
                .group_by(OutboundCallModel.status)
            ).all()
            calls = session.execute(select(func.count(OutboundCallModel.id))).scalar_one()
        self.assertEqual(contact_count, expected_contacts)
        self.assertEqual(calls, len(dispatcher.dispatch_times))
        self.assertGreaterEqual(calls, 1)
        self.assertLessEqual(calls, duration_sec + 1)
        self.assertTrue(set(dict(statuses)) <= {"talking", "succeeded"})
        metrics = {
            "peak_active_calls": max(count for _, count in active_samples),
            "steady_min_active_calls": min(
                count for elapsed, count in active_samples if elapsed >= min(240, duration_sec / 2)
            ),
        }
        if duration_sec >= 3600:
            self.assertGreaterEqual(calls, 3500)
            self.assertGreaterEqual(metrics["peak_active_calls"], 150)
            self.assertGreaterEqual(metrics["steady_min_active_calls"], 1)
            dispatch_times = dispatcher.dispatch_times
            first = dispatch_times[0]
            per_minute = Counter(int((value - first) // 60) for value in dispatch_times)
            complete_minutes = int((dispatch_times[-1] - first) // 60)
            complete_counts = [per_minute[index] for index in range(complete_minutes)]
            self.assertGreaterEqual(len(complete_counts), 58)
            self.assertGreaterEqual(min(complete_counts), 55)
            rolling_max = 0
            left = 0
            for right, value in enumerate(dispatch_times):
                while dispatch_times[left] <= value - 60:
                    left += 1
                rolling_max = max(rolling_max, right - left + 1)
            max_gap = max(
                later - earlier for earlier, later in zip(dispatch_times, dispatch_times[1:])
            )
            self.assertLessEqual(rolling_max, 60)
            self.assertLessEqual(max_gap, 5)
            metrics.update({
                "complete_minutes": len(complete_counts),
                "minute_min_dispatches": min(complete_counts),
                "minute_max_dispatches": max(complete_counts),
                "rolling_60s_max_dispatches": rolling_max,
                "max_dispatch_gap_seconds": round(max_gap, 3),
            })
        print({
            "imported_contacts": contact_count,
            "import_seconds": round(import_elapsed, 2),
            "duration_seconds": duration_sec,
            "authorized_calls": calls,
            "call_statuses": dict(statuses),
            "scan_count": scan_count,
            **metrics,
        })

    @staticmethod
    def _config():
        from tests.unit.fastcall.fixtures import valid_config
        config = valid_config()
        config["app"] = {"code": "load-robot", "name": "Load Robot"}
        return config

    def _publish(self, uow, app_id):
        from fastcall.application.publication import PublicationUseCase
        from fastcall.application.validation import ValidateConfigUseCase
        from fastcall.capabilities.loader import load_catalog
        validator = ValidateConfigUseCase(load_catalog())
        report = validator.execute(self._config())
        PublicationUseCase(uow, validator).publish(app_id, 1, report.config_hash, "load")


if __name__ == "__main__":
    unittest.main()
