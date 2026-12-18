import asyncio
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.api.console.auth import ConsoleSession, console_session, hash_password
from fastcall.application.call_transcripts import CallTranscriptUseCase
from fastcall.application.console_users import seed_console_owner
from fastcall.application.outbound_queries import OutboundQueryUseCase
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import TenantScope
from fastcall_core.infrastructure.orm import Base, RobotConfigAuditLogModel
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.main import create_app
from fastcall.settings import Settings
from tests.unit.fastcall.fixtures import seed_primary_credential, valid_config


class FakeAgentReportClient:
    def __init__(self):
        self.filters = None
        self.scope = None
        self.error = None
        self.transcript_calls = []

    async def list_transcript_messages(self, call_uuid, scope=None):
        self.transcript_calls.append((call_uuid, scope))
        return {
            "call_uuid": call_uuid,
            "messages": [{"role": "user", "content": "你好", "timestamp": 1}],
            "message_count": 1, "transcript_count": 1, "truncated": False,
        }

    async def list_records(self, filters, scope=None):
        self.filters = filters
        self.scope = scope
        if self.error:
            raise self.error
        return {
            "items": [{"record_id": 7, "call_uuid": "call_1", "total_cost": 0.04}],
            "summary": {"total_cost": 0.04, "missing_cost_records": 0}, "next_cursor": None,
        }

    async def get_summary(self, filters, scope=None):
        self.filters = filters
        self.scope = scope
        return {"logical_calls": 2, "voicemail_rate": 50, "total_cost": 0.04}

    async def get_daily(self, filters, scope=None):
        self.filters = filters
        self.scope = scope
        return {
            "items": [{"date": "2026-11-14", "total_cost": 0.04}],
            "start_at": filters["start_at"], "end_at": filters["end_at"],
        }

    async def get_facets(self, scope=None):
        return {"robot_codes": ["robot-1"], "bot_modes": ["standard"]}

    async def list_unassigned(self, filters):
        self.filters = filters
        return {"items": [], "summary": {}, "next_cursor": None}

    async def get_record(self, record_id, scope=None):
        if self.error:
            raise self.error
        return {
            "record_id": record_id, "call_uuid": "call_1", "total_cost": 0.04,
            "asr_cost": 0.01, "llm_cost": 0.02, "tts_cost": 0.01,
            "technical_config": {
                "asr": {"provider": "test"}, "pricing": {"version": "v1", "currency": "USD"},
            },
        }


class ConsoleOutboundApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.agent = FakeAgentReportClient()
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token", "admin",
            hash_password("correct-password"), "x" * 48,
            openapi_token="open-token", admin_token="admin-token",
            adapter_token="adapter-token", agent_token="agent-token", media_token="media-token",
        )
        self.app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
            secret_codec=SecretCodec({"v1": b"k" * 32}, "v1"),
            phone_hmac=PhoneHmac({"v1": b"h" * 32}, "v1"),
            agent_report_client=self.agent,
        )
        self.client = TestClient(self.app)
        seed_uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(settings, seed_uow)
        seed_primary_credential(seed_uow)
        seed_uow.close()
        self.management = {"Authorization": "Bearer management-token", "X-Actor-Id": "user-1"}
        self.open = {"Authorization": "Bearer management-token"}
        login = self.client.post(
            "/console/api/v1/login",
            json={"actor_id": "admin", "password": "correct-password"},
        )
        self.csrf = login.json()["csrf_token"]
        self.write = {"X-CSRF-Token": self.csrf}
        self._publish_robot()

    def tearDown(self):
        self.engine.dispose()

    def _publish_robot(self):
        response = self.client.post("/api/v1/robot-apps", headers=self.management, json={
            "app_code": "example-standard-en", "name": "Standard English", "config": valid_config(),
        })
        app_id = response.json()["app_id"]
        quota = self.client.put(
            f"/console/api/v1/robot-apps/{app_id}/quota",
            json={
                "max_concurrent_calls": 10, "calls_per_minute": 60,
                "expected_quota_version": 1,
            }, headers=self.write,
        )
        self.assertEqual(quota.status_code, 200, quota.text)
        report = self.client.post(
            f"/api/v1/robot-apps/{app_id}/validate", headers=self.management,
            json={"draft_revision": 1},
        ).json()
        response = self.client.post(
            f"/api/v1/robot-apps/{app_id}/publish", headers=self.management,
            json={"draft_revision": 1, "config_hash": report["config_hash"]},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def _create_task(self, customer_id="customer-task-1"):
        response = self.client.put(
            f"/openapi/v1/outbound-tasks/{customer_id}", headers=self.open,
            json={
                "name": "Campaign", "robot_code": "example-standard-en",
                "timezone": "Asia/Shanghai", "default_country_code": "1",
                "max_concurrent_calls": 2, "calls_per_minute": 30,
                "retry_policy": {
                    "max_retries": 1, "retry_intervals_sec": [60], "retry_on": ["NO_ANSWER"]
                },
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _import_contact(self, task_id):
        response = self.client.post(
            f"/openapi/v1/outbound-tasks/{task_id}/contacts", headers=self.open,
            json={"contacts": [{
                "customer_contact_id": "c1", "phone": "+12025550101",
                "variables": {"user_name": "Alice"},
            }]},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def _reserve_call(self, task_id):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        contact = uow.contacts.get_by_customer_id(task_id, "c1")
        uow.calls.reserve(contact.id, "call_1", "origin_1", utcnow(), utcnow())
        uow.commit()
        uow.close()

    def test_global_call_history_exact_search_filters_and_tenant_scope(self):
        task = self._create_task()
        self._import_contact(task["task_id"])
        started = self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/start",
            headers=self.open, json={"expected_state_version": 1},
        )
        self.assertEqual(started.status_code, 200, started.text)
        self._reserve_call(task["task_id"])
        exact = self.client.get("/console/api/v1/calls?call_id=call_1")
        self.assertEqual(exact.status_code, 200, exact.text)
        self.assertEqual(len(exact.json()["items"]), 1)
        self.assertEqual(exact.json()["items"][0]["call_id"], "call_1")
        self.assertEqual(exact.json()["items"][0]["task_name"], "Campaign")
        self.assertNotIn("failure_message", exact.text)
        missing = self.client.get("/console/api/v1/calls?call_id=call_missing")
        self.assertEqual(missing.json()["items"], [])
        failed = self.client.get("/console/api/v1/calls?status=failed")
        self.assertEqual(failed.status_code, 200, failed.text)
        self.assertEqual(failed.json()["items"], [])
        invalid = self.client.get("/console/api/v1/calls?start_at=not-a-date")
        self.assertEqual(invalid.status_code, 422, invalid.text)
        from fastcall_core.domain.tenancy import TenantScope
        other = OutboundQueryUseCase(
            SqlAlchemyUnitOfWork(self.sessions()), TenantScope("org_default", "tenant_other")
        ).browse_calls("call_1", None, None, None, None, None, None, 50)
        self.assertEqual(other["items"], [])

    def test_default_time_window_cursor_reuses_boundaries_and_sorts_by_id(self):
        task = self._create_task()
        self._import_contact(task["task_id"])
        self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/start",
            headers=self.open, json={"expected_state_version": 1},
        )
        self._reserve_call(task["task_id"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        base = uow.session.get(OutboundCallModel, "call_1")
        values = {
            column.name: getattr(base, column.name)
            for column in OutboundCallModel.__table__.columns
        }
        for index in range(50):
            values.update({
                "id": f"call_history_{index:03d}",
                "origination_uuid": f"origin_history_{index:03d}",
                "call_no": index + 2,
            })
            uow.session.add(OutboundCallModel(**values))
        uow.commit()
        uow.close()
        first = self.client.get("/console/api/v1/calls")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(len(first.json()["items"]), 50)
        self.assertEqual(first.json()["items"][0]["call_id"], "call_history_049")
        cursor = first.json()["next_cursor"]
        self.assertTrue(cursor)
        second = self.client.get(f"/console/api/v1/calls?cursor={cursor}")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(len(second.json()["items"]), 1)
        ids = {
            item["call_id"] for item in first.json()["items"] + second.json()["items"]
        }
        self.assertEqual(len(ids), 51)

    def test_transcript_bff_enforces_scope_role_and_metadata_audit(self):
        task = self._create_task()
        self._import_contact(task["task_id"])
        self.client.post(
            f"/openapi/v1/outbound-tasks/{task['task_id']}/start",
            headers=self.open, json={"expected_state_version": 1},
        )
        self._reserve_call(task["task_id"])
        response = self.client.get("/console/api/v1/calls/call_1/transcripts")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["messages"][0]["content"], "你好")
        self.assertEqual(self.agent.transcript_calls[0][0], "call_1")
        with self.sessions() as session:
            audit = session.query(RobotConfigAuditLogModel).filter_by(
                action="call.transcript.read"
            ).one()
            self.assertNotIn("你好", audit.detail_json.__str__())
        viewer_uow = SqlAlchemyUnitOfWork(self.sessions())
        with self.assertRaises(RobotConfigError) as viewer:
            asyncio.run(CallTranscriptUseCase(
                viewer_uow, self.agent, TenantScope("org_default", "tenant_default")
            ).execute("call_1", "viewer", "viewer"))
        self.assertEqual(viewer.exception.code, "CONSOLE_FORBIDDEN")
        viewer_uow.close()
        other_uow = SqlAlchemyUnitOfWork(self.sessions())
        with self.assertRaises(RobotConfigError) as other:
            asyncio.run(CallTranscriptUseCase(
                other_uow, self.agent, TenantScope("org_default", "tenant_other")
            ).execute("call_1", "admin", "admin"))
        self.assertEqual(other.exception.code, "OUTBOUND_CALL_NOT_FOUND")
        other_uow.close()
        other_viewer_uow = SqlAlchemyUnitOfWork(self.sessions())
        with self.assertRaises(RobotConfigError) as other_viewer:
            asyncio.run(CallTranscriptUseCase(
                other_viewer_uow, self.agent, TenantScope("org_default", "tenant_other")
            ).execute("call_1", "viewer", "viewer"))
        self.assertEqual(other_viewer.exception.code, "OUTBOUND_CALL_NOT_FOUND")
        other_viewer_uow.close()
        no_role_uow = SqlAlchemyUnitOfWork(self.sessions())
        with self.assertRaises(RobotConfigError) as no_role:
            asyncio.run(CallTranscriptUseCase(
                no_role_uow, self.agent, TenantScope("org_default", "tenant_default")
            ).execute("call_1", "unknown", None))
        self.assertEqual(no_role.exception.code, "CONSOLE_FORBIDDEN")
        no_role_uow.close()
        self.assertEqual(len(self.agent.transcript_calls), 1)

    def test_console_import_preview_and_create_with_import(self):
        content = "phone,customer_contact_id,user_name\n+12025550101,c1,Alice\n+12025550102,,Bob\n".encode()
        preview = self.client.post(
            "/console/api/v1/outbound-tasks/import-preview",
            headers=self.write,
            data={"robot_code": "example-standard-en", "default_country_code": "1"},
            files={"file": ("contacts.csv", content, "text/csv")},
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        body = preview.json()
        self.assertEqual(body["valid_count"], 2)
        self.assertEqual(body["errors"], [])
        self.assertEqual(body["sample"][0]["phone_last4"], "0101")
        self.assertNotIn("phone", body["sample"][0])

        created = self.client.post(
            "/console/api/v1/outbound-tasks",
            headers=self.write,
            data={
                "name": "Console Campaign", "robot_code": "example-standard-en",
                "default_country_code": "1", "scheduled_end_at": "2030-01-01T00:00:00+08:00",
            },
            files={"file": ("contacts.csv", content, "text/csv")},
        )
        self.assertEqual(created.status_code, 201, created.text)
        task = created.json()
        self.assertEqual(task["imported_contacts"], 2)
        self.assertNotIn("callback_secret_ref", task)
        self.assertEqual(task["status"], "draft")
        contacts = self.client.get(f"/console/api/v1/outbound-tasks/{task['task_id']}/contacts").json()
        self.assertEqual(len(contacts["items"]), 2)

    def test_console_create_rejects_invalid_rows_without_writes(self):
        content = "phone,user_name\nbad-phone,Alice\n".encode()
        created = self.client.post(
            "/console/api/v1/outbound-tasks",
            headers=self.write,
            data={"name": "Bad Campaign", "robot_code": "example-standard-en"},
            files={"file": ("contacts.csv", content, "text/csv")},
        )
        self.assertEqual(created.status_code, 422, created.text)
        self.assertEqual(created.json()["error"]["code"], "IMPORT_VALIDATION_FAILED")
        self.assertEqual(created.json()["error"]["details"]["errors"][0]["code"], "PHONE_INVALID")
        tasks = self.client.get("/console/api/v1/outbound-tasks").json()
        self.assertEqual(tasks["items"], [])

    def test_console_create_rejects_unpublished_robot(self):
        config = valid_config()
        config["app"] = {"code": "unpublished-app", "name": "Unpublished"}
        self.client.post("/api/v1/robot-apps", headers=self.management, json={
            "app_code": "unpublished-app", "name": "Unpublished", "config": config,
        })
        content = "phone,user_name\n+12025550101,Alice\n".encode()
        created = self.client.post(
            "/console/api/v1/outbound-tasks",
            headers=self.write,
            data={"name": "Campaign", "robot_code": "unpublished-app"},
            files={"file": ("contacts.csv", content, "text/csv")},
        )
        self.assertEqual(created.status_code, 409, created.text)

    def test_console_create_uses_published_variables_not_draft(self):
        app_id = self.client.get("/api/v1/robot-apps", headers=self.management).json()["items"][0]["app_id"]
        changed = valid_config()
        changed["variables"] = [{"key": "other_name", "type": "string", "required": True}]
        draft = self.client.put(
            f"/api/v1/robot-apps/{app_id}/draft", headers=self.management,
            json={"draft_revision": 1, "config": changed},
        )
        self.assertEqual(draft.status_code, 200, draft.text)
        content = "phone,user_name\n+12025550101,Alice\n".encode()
        created = self.client.post(
            "/console/api/v1/outbound-tasks",
            headers=self.write,
            data={"name": "Campaign", "robot_code": "example-standard-en"},
            files={"file": ("contacts.csv", content, "text/csv")},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["imported_contacts"], 1)

    def test_console_create_rejects_invalid_timezone(self):
        content = "phone,user_name\n+12025550101,Alice\n".encode()
        for bad_timezone in ("Not/AZone", "Asia//Shanghai"):
            created = self.client.post(
                "/console/api/v1/outbound-tasks",
                headers=self.write,
                data={
                    "name": "Campaign", "robot_code": "example-standard-en",
                    "timezone": bad_timezone, "scheduled_start_at": "2030-01-01T10:00:00",
                },
                files={"file": ("contacts.csv", content, "text/csv")},
            )
            self.assertEqual(created.status_code, 422, f"{bad_timezone}: {created.text}")
            self.assertEqual(created.json()["error"]["code"], "INVALID_TIMEZONE")


    def test_console_create_rejects_blank_name(self):
        content = "phone,user_name\n+12025550101,Alice\n".encode()
        created = self.client.post(
            "/console/api/v1/outbound-tasks",
            headers=self.write,
            data={"name": "   ", "robot_code": "example-standard-en"},
            files={"file": ("contacts.csv", content, "text/csv")},
        )
        self.assertEqual(created.status_code, 422, created.text)

    def test_create_with_import_rolls_back_on_import_failure(self):
        from unittest.mock import patch
        from fastcall.application.outbound_tasks import OutboundTasksUseCase
        content = "phone,user_name\n+12025550101,Alice\n".encode()
        with patch.object(
            OutboundTasksUseCase, "import_contacts",
            side_effect=RobotConfigError("VARIABLE_VALIDATION_FAILED", "boom"),
        ):
            created = self.client.post(
                "/console/api/v1/outbound-tasks",
                headers=self.write,
                data={"name": "Campaign", "robot_code": "example-standard-en"},
                files={"file": ("contacts.csv", content, "text/csv")},
            )
        self.assertEqual(created.status_code, 422, created.text)
        tasks = self.client.get("/console/api/v1/outbound-tasks").json()
        self.assertEqual(tasks["items"], [])

    def test_read_models_are_aggregated_and_sanitized(self):
        task = self._create_task()
        self._import_contact(task["task_id"])
        started = self.client.post(
            f"/console/api/v1/outbound-tasks/{task['task_id']}/start",
            headers=self.write, json={"expected_state_version": 1},
        )
        self.assertEqual(started.status_code, 200, started.text)
        self._reserve_call(task["task_id"])
        response = self.client.get("/console/api/v1/outbound-tasks")
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["items"][0]
        self.assertEqual(item["robot_name"], "Standard English")
        self.assertEqual(item["contact_statistics"], {"calling": 1})
        self.assertEqual(item["active_call_count"], 1)
        self.assertNotIn("callback_secret_ref", item)
        self.assertNotIn("callback_url", item)
        detail = self.client.get(f"/console/api/v1/outbound-tasks/{task['task_id']}")
        self.assertEqual(detail.json()["task_id"], task["task_id"])
        contacts = self.client.get(
            f"/console/api/v1/outbound-tasks/{task['task_id']}/contacts"
        )
        self.assertEqual(contacts.json()["items"][0]["phone_last4"], "0101")
        self.assertNotIn("phone_ciphertext", contacts.text)
        calls = self.client.get(f"/console/api/v1/outbound-tasks/{task['task_id']}/calls")
        self.assertEqual(calls.json()["items"][0]["call_id"], "call_1")
        self.assertNotIn("failure_message", calls.text)
        call = self.client.get("/console/api/v1/calls/call_1")
        self.assertEqual(call.json()["task_id"], task["task_id"])
        self.assertNotIn("failure_message", call.text)

    def test_controls_require_csrf_and_return_console_task(self):
        task = self._create_task()
        self._import_contact(task["task_id"])
        path = f"/console/api/v1/outbound-tasks/{task['task_id']}/start"
        self.assertEqual(self.client.post(path, json={"expected_state_version": 1}).status_code, 403)
        started = self.client.post(path, headers=self.write, json={"expected_state_version": 1})
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["status"], "running")
        self.assertEqual(started.json()["robot_name"], "Standard English")
        paused = self.client.post(
            f"/console/api/v1/outbound-tasks/{task['task_id']}/pause",
            headers=self.write, json={"expected_state_version": started.json()["state_version"]},
        )
        self.assertEqual(paused.json()["status"], "paused")
        conflict = self.client.post(
            f"/console/api/v1/outbound-tasks/{task['task_id']}/resume",
            headers=self.write, json={"expected_state_version": 1},
        )
        self.assertEqual(conflict.status_code, 409)
        resumed = self.client.post(
            f"/console/api/v1/outbound-tasks/{task['task_id']}/resume",
            headers=self.write, json={"expected_state_version": paused.json()["state_version"]},
        )
        cancelled = self.client.post(
            f"/console/api/v1/outbound-tasks/{task['task_id']}/cancel",
            headers=self.write,
            json={"expected_state_version": resumed.json()["state_version"], "hangup_active": True},
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "cancelled")

    def test_task_cursor_binds_filters(self):
        first_task = self._create_task("task-a")
        self._create_task("task-b")
        first = self.client.get("/console/api/v1/outbound-tasks?limit=1")
        self.assertTrue(first.json()["next_cursor"])
        second = self.client.get(
            f"/console/api/v1/outbound-tasks?limit=1&cursor={first.json()['next_cursor']}"
        )
        self.assertNotEqual(first.json()["items"][0]["task_id"], second.json()["items"][0]["task_id"])
        changed = self.client.get(
            f"/console/api/v1/outbound-tasks?limit=1&cursor={first.json()['next_cursor']}&status=draft"
        )
        self.assertEqual(changed.status_code, 400)
        searched = self.client.get("/console/api/v1/outbound-tasks?search=task-a")
        self.assertEqual(searched.json()["items"][0]["task_id"], first_task["task_id"])

    def test_agent_report_proxy_and_independent_error_mapping(self):
        self.assertEqual(
            TestClient(self.app).get("/console/api/v1/agent-call-records").status_code, 401
        )
        response = self.client.get(
            "/console/api/v1/agent-call-records?source=all&call_uuid=call_1"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["items"][0]["total_cost"], 0.04)
        self.assertEqual(response.json()["summary"]["missing_cost_records"], 0)
        self.assertNotIn("source", self.agent.filters)
        self.assertEqual(self.agent.filters["call_uuid"], "call_1")
        detail = self.client.get("/console/api/v1/agent-call-records/7")
        self.assertEqual(detail.json()["record_id"], 7)
        self.assertEqual(detail.json()["technical_config"]["pricing"]["version"], "v1")
        self.assertEqual(detail.json()["total_cost"], 0.04)
        self.agent.error = RobotConfigError("AGENT_REPORT_TIMEOUT", "timeout")
        timeout = self.client.get("/console/api/v1/agent-call-records")
        self.assertEqual(timeout.status_code, 504)
        self.assertEqual(timeout.json()["error"]["code"], "AGENT_REPORT_TIMEOUT")

    def test_agent_cost_fields_are_removed_for_tenant_roles(self):
        for role in ("admin", "operator", "viewer"):
            with self.subTest(role=role):
                self.app.dependency_overrides[console_session] = lambda: ConsoleSession(
                    actor="tenant-user", csrf_token="csrf", role=role,
                )
                try:
                    responses = [
                        self.client.get("/console/api/v1/agent-call-records"),
                        self.client.get("/console/api/v1/agent-call-records/summary"),
                        self.client.get(
                            "/console/api/v1/agent-call-records/daily"
                            "?start_at=2026-11-14T00:00:00Z&end_at=2026-11-15T00:00:00Z"
                        ),
                        self.client.get("/console/api/v1/agent-call-records/7"),
                    ]
                finally:
                    self.app.dependency_overrides.clear()
                for response in responses:
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertNotIn("cost", response.text)
                    self.assertNotIn("pricing", response.text)
                self.assertEqual(responses[0].json()["items"][0]["record_id"], 7)
                self.assertEqual(responses[1].json()["logical_calls"], 2)
                self.assertEqual(responses[3].json()["technical_config"]["asr"]["provider"], "test")

    def test_agent_summary_daily_and_facets_proxies(self):
        summary = self.client.get(
            "/console/api/v1/agent-call-records/summary?start_at=2026-11-14T00:00:00Z&end_at=2026-11-15T00:00:00Z&robot_code=robot-1"
        )
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()["voicemail_rate"], 50)
        self.assertEqual(summary.json()["total_cost"], 0.04)
        daily = self.client.get(
            "/console/api/v1/agent-call-records/daily?start_at=2026-11-14T00:00:00Z&end_at=2026-11-15T00:00:00Z&bot_mode=standard"
        )
        self.assertEqual(daily.status_code, 200, daily.text)
        self.assertEqual(daily.json()["items"][0]["total_cost"], 0.04)
        self.assertEqual(self.agent.filters["bot_mode"], "standard")
        facets = self.client.get("/console/api/v1/agent-call-records/facets")
        self.assertEqual(facets.json()["robot_codes"], ["robot-1"])


if __name__ == "__main__":
    unittest.main()
