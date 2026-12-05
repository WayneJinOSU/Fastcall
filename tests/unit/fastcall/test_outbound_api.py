import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.application.robot_apps import RobotAppsUseCase
from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.dto import utcnow
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import WebhookDeliveryModel, WebhookEndpointModel
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.main import create_app
from fastcall.settings import Settings
from tests.unit.fastcall.fixtures import seed_primary_credential, valid_config


class FakeReviewClient:
    def __init__(self):
        self.calls = []

    async def review(self, call_id, payload, actor):
        self.calls.append((call_id, payload, actor))
        return SimpleNamespace(
            content=b'{"status":"reviewed"}', status_code=202,
            headers={"content-type": "application/json"},
        )


class OutboundApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token",
            openapi_token="open-token", admin_token="admin-token",
            adapter_token="adapter-token", agent_token="agent-token", media_token="media-token",
        )
        app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
            secret_codec=SecretCodec({"v1": b"k" * 32}, "v1"),
            phone_hmac=PhoneHmac({"v1": b"h" * 32}, "v1"),
        )
        self.client = TestClient(app)
        seed_uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_primary_credential(seed_uow)
        seed_uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://example.test/callback",
            status="active", created_at=utcnow(), updated_at=utcnow(),
        ))
        seed_uow.commit()
        seed_uow.close()
        self.management = {"Authorization": "Bearer management-token", "X-Actor-Id": "user-1"}
        self.open = {"Authorization": "Bearer management-token"}
        self.admin = {"Authorization": "Bearer admin-token", "X-Actor-Id": "reviewer"}
        self._publish_robot()

    def tearDown(self):
        self.engine.dispose()

    def _publish_robot(self):
        response = self.client.post("/api/v1/robot-apps", headers=self.management, json={
            "app_code": "example-standard-en", "name": "Standard English", "config": valid_config(),
        })
        app_id = response.json()["app_id"]
        report = self.client.post(
            f"/api/v1/robot-apps/{app_id}/validate", headers=self.management,
            json={"draft_revision": 1},
        ).json()
        response = self.client.post(
            f"/api/v1/robot-apps/{app_id}/publish", headers=self.management,
            json={"draft_revision": 1, "config_hash": report["config_hash"]},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def _task_payload(self):
        return {
            "name": "Campaign", "robot_code": "example-standard-en",
            "timezone": "Asia/Shanghai", "default_country_code": "1",
            "max_concurrent_calls": 2, "calls_per_minute": 30,
            "retry_policy": {
                "max_retries": 1, "retry_intervals_sec": [60], "retry_on": ["NO_ANSWER"]
            },
        }

    def _create_task(self):
        response = self.client.put(
            "/openapi/v1/outbound-tasks/customer-task-1", headers=self.open,
            json=self._task_payload(),
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _import(self, task_id, contacts):
        return self.client.post(
            f"/openapi/v1/outbound-tasks/{task_id}/contacts", headers=self.open,
            json={"contacts": contacts},
        )

    def test_app_quota_mode_is_persistent_and_idempotent_across_quota_changes(self):
        payload = self._task_payload()
        payload.pop("max_concurrent_calls")
        payload.pop("calls_per_minute")
        missing = self.client.put(
            "/openapi/v1/outbound-tasks/customer-app-task", headers=self.open, json=payload
        )
        self.assertEqual(missing.status_code, 422, missing.text)
        self.assertEqual(missing.json()["error"]["code"], "APP_QUOTA_REQUIRED")
        uow = SqlAlchemyUnitOfWork(self.sessions())
        app = uow.apps.get_by_code("example-standard-en", "tenant_default")
        apps = RobotAppsUseCase(uow)
        apps.update_quota(app.id, 10, 60, 1, "test")
        created = self.client.put(
            "/openapi/v1/outbound-tasks/customer-app-task", headers=self.open, json=payload
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["quota_mode"], "app")
        self.assertIsNone(created.json()["max_concurrent_calls"])
        self.assertIsNone(created.json()["calls_per_minute"])
        self.assertEqual(created.json()["effective_quota"], {
            "source": "app", "max_concurrent_calls": 10, "calls_per_minute": 60,
        })
        self._import(created.json()["task_id"], [{
            "customer_contact_id": "app-contact", "phone": "+12025550101",
            "variables": {"user_name": "Alice"},
        }])
        started = self.client.post(
            f"/openapi/v1/outbound-tasks/{created.json()['task_id']}/start",
            headers=self.open, json={"expected_state_version": 1},
        )
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["quota_mode"], "app")
        self.assertEqual(started.json()["status"], "running")
        apps.update_quota(app.id, 5, 45, 2, "test")
        repeated = self.client.put(
            "/openapi/v1/outbound-tasks/customer-app-task", headers=self.open, json=payload
        )
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()["task_id"], created.json()["task_id"])
        self.assertEqual(repeated.json()["effective_quota"]["max_concurrent_calls"], 5)
        cancelled = self.client.post(
            f"/openapi/v1/outbound-tasks/{created.json()['task_id']}/cancel",
            headers=self.open,
            json={"expected_state_version": started.json()["state_version"]},
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        apps.update_quota(app.id, None, None, 3, "test")
        after_disable = self.client.put(
            "/openapi/v1/outbound-tasks/customer-app-task", headers=self.open, json=payload
        )
        self.assertEqual(after_disable.status_code, 200, after_disable.text)
        self.assertEqual(after_disable.json()["task_id"], created.json()["task_id"])
        changed = {**payload, "name": "Changed"}
        conflict = self.client.put(
            "/openapi/v1/outbound-tasks/customer-app-task", headers=self.open, json=changed
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["error"]["code"], "OUTBOUND_TASK_EXISTS")
        uow.close()
        explicit = self._create_task()
        self.assertEqual(explicit["quota_mode"], "task")
        self.assertEqual(explicit["max_concurrent_calls"], 2)
        self.assertEqual(explicit["effective_quota"]["source"], "task")

    def test_task_quota_rejects_partial_and_explicit_null_fields(self):
        for values in (
            {"max_concurrent_calls": None, "calls_per_minute": 30},
            {"max_concurrent_calls": None, "calls_per_minute": None},
        ):
            payload = self._task_payload()
            payload.update(values)
            response = self.client.put(
                "/openapi/v1/outbound-tasks/customer-invalid-quota",
                headers=self.open, json=payload,
            )
            self.assertEqual(response.status_code, 422, response.text)

    def test_task_contact_start_pause_resume_and_cancel(self):
        task = self._create_task()
        repeated = self.client.put(
            "/openapi/v1/outbound-tasks/customer-task-1", headers=self.open,
            json=self._task_payload(),
        )
        self.assertEqual(repeated.json()["task_id"], task["task_id"])
        changed = self._task_payload()
        changed["name"] = "Other"
        self.assertEqual(self.client.put(
            "/openapi/v1/outbound-tasks/customer-task-1", headers=self.open, json=changed,
        ).status_code, 409)
        response = self._import(task["task_id"], [
            {"customer_contact_id": "c1", "phone": "+12025550101", "variables": {"user_name": "Alice"}},
            {"customer_contact_id": "c2", "phone": "+12025550101", "variables": {"user_name": "Bob"}},
        ])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["accepted_contacts"]), 1)
        self.assertEqual(response.json()["duplicate_contacts"][0]["error_code"], "DUPLICATE_PHONE")
        started = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/start", headers=self.open,
            json={"expected_state_version": 1},
        )
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["status"], "running")
        self.assertIsNotNone(started.json()["robot_version_id"])
        self.assertEqual(self._import(task["task_id"], [
            {"customer_contact_id": "c3", "phone": "+12025550103", "variables": {"user_name": "C"}}
        ]).status_code, 409)
        paused = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/pause", headers=self.open,
            json={"expected_state_version": started.json()["state_version"]},
        )
        self.assertEqual(paused.json()["status"], "paused")
        resumed = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/resume", headers=self.open,
            json={"expected_state_version": paused.json()["state_version"]},
        )
        cancelled = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/cancel", headers=self.open,
            json={"expected_state_version": resumed.json()["state_version"]},
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "cancelled")
        contact = self.client.get(
            "/openapi/v1/task-contacts/contact_missing", headers=self.open
        )
        self.assertEqual(contact.status_code, 404)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        self.assertEqual(uow.session.query(WebhookDeliveryModel).count(), 2)
        self.assertEqual(uow.contacts.get_by_customer_id(task["task_id"], "c1").status, "cancelled")
        uow.close()

    def test_sip_disabled_rejects_task_start(self):
        task = self._create_task()
        self._import(task["task_id"], [
            {"customer_contact_id": "c1", "phone": "+12025550101", "variables": {"user_name": "A"}},
        ])
        from dataclasses import replace
        self.client.app.state.settings = replace(
            self.client.app.state.settings, sip_enabled=False
        )
        response = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/start", headers=self.open,
            json={"expected_state_version": 1},
        )
        self.assertEqual(response.status_code, 503, response.text)
        self.assertIn("SIP_NOT_CONFIGURED", response.text)
        current = self.client.get(
            f"/openapi/v1/outbound-tasks/{task['task_id']}", headers=self.open
        )
        self.assertEqual(current.json()["status"], "draft")

    def test_keyset_cursor_binds_filters_and_primary_token_covers_openapi(self):
        task = self._create_task()
        self._import(task["task_id"], [
            {"customer_contact_id": "c1", "phone": "+12025550101", "variables": {"user_name": "A"}},
            {"customer_contact_id": "c2", "phone": "+12025550102", "variables": {"user_name": "B"}},
        ])
        first = self.client.get(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/contacts?limit=1", headers=self.open
        )
        self.assertEqual(first.status_code, 200, first.text)
        cursor = first.json()["next_cursor"]
        self.assertTrue(cursor)
        second = self.client.get(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/contacts?limit=1&cursor={cursor}",
            headers=self.open,
        )
        self.assertEqual(second.json()["items"][0]["customer_contact_id"], "c2")
        invalid = self.client.get(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/contacts?limit=1&cursor={cursor}&status=pending",
            headers=self.open,
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.client.get(
            f"/openapi/v1/outbound-tasks/{task['task_id']}", headers=self.management
        ).status_code, 200)

    def test_review_proxy_preserves_status_payload_and_actor(self):
        client = FakeReviewClient()
        self.client.app.state.review_client = client
        response = self.client.post(
            "/adminapi/v1/calls/call_1/review",
            headers=self.admin,
            json={
                "expected_state_version": 1, "resolution": "failed",
                "result_code": "CONFIRMED_NOT_DIALED", "evidence_type": "CDR",
                "evidence_ref": "cdr-1", "note": "Verified", "force_release": False,
            },
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"status": "reviewed"})
        self.assertEqual(client.calls[0][0], "call_1")
        self.assertEqual(client.calls[0][2], "reviewer")
        self.assertEqual(client.calls[0][1]["resolution"], "failed")

    def test_resume_completes_task_when_last_call_finished_while_paused(self):
        task = self._create_task()
        self._import(task["task_id"], [
            {"customer_contact_id": "c1", "phone": "+12025550101", "variables": {"user_name": "A"}}
        ])
        started = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/start", headers=self.open,
            json={"expected_state_version": 1},
        ).json()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        contact = uow.contacts.get_by_customer_id(task["task_id"], "c1")
        uow.calls.reserve(contact.id, "call_1", "origin_1", utcnow(), utcnow())
        uow.commit()
        uow.close()
        paused = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/pause", headers=self.open,
            json={"expected_state_version": started["state_version"]},
        ).json()
        finalizer_uow = SqlAlchemyUnitOfWork(self.sessions())
        FinalizeCallUseCase(finalizer_uow).execute(
            "call_1", "failed", "CALL_REJECTED", "failed"
        )
        self.assertEqual(finalizer_uow.tasks.get(task["task_id"]).status, "paused")
        finalizer_uow.close()
        resumed = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/resume", headers=self.open,
            json={"expected_state_version": paused["state_version"]},
        )
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(resumed.json()["status"], "completed")
        verify = SqlAlchemyUnitOfWork(self.sessions())
        self.assertEqual(verify.session.query(WebhookDeliveryModel).count(), 2)
        verify.close()


if __name__ == "__main__":
    unittest.main()
