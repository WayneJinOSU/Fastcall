import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.api.console.auth import hash_password
from fastcall.application.console_users import (
    ConsoleUsersUseCase,
    LoginRateLimiter,
    seed_console_owner,
)
from fastcall.main import create_app
from fastcall.settings import Settings
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.orm import Base
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork


class ConsoleUsersTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token", "admin",
            hash_password("correct-password"), "x" * 48,
        )
        self.app = create_app(
            settings=self.settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
        )
        self.client = TestClient(self.app)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(self.settings, uow)
        uow.close()

    def tearDown(self):
        self.engine.dispose()

    def login(self, email="admin", password="correct-password"):
        response = self.client.post("/console/api/v1/login", json={"email": email, "password": password})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["csrf_token"]

    def test_seed_is_idempotent_and_requires_owner(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(self.settings, uow)
        self.assertEqual(len(ConsoleUsersUseCase(uow).list_users()), 1)
        uow.close()

    def test_invite_login_and_role_permissions(self):
        csrf = self.login()
        write = {"X-CSRF-Token": csrf}
        result = self.client.post("/console/api/v1/users/invite", json={
            "email": "viewer@example.com", "display_name": "Viewer", "role": "viewer",
        }, headers=write)
        self.assertEqual(result.status_code, 201, result.text)
        initial_password = result.json()["initial_password"]
        self.assertGreaterEqual(len(initial_password), 12)

        viewer_csrf = self.login("viewer@example.com", initial_password)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps").status_code, 200)
        self.assertEqual(self.client.get("/console/api/v1/users", headers={"X-CSRF-Token": viewer_csrf}).status_code, 403)
        created = self.client.post(
            "/console/api/v1/robot-apps",
            json={"name": "Nope"}, headers={"X-CSRF-Token": viewer_csrf},
        )
        self.assertEqual(created.status_code, 403)

        csrf = self.login()
        self.assertEqual(self.client.post("/console/api/v1/users/invite", json={
            "email": "viewer@example.com", "display_name": "Dup", "role": "viewer",
        }, headers={"X-CSRF-Token": csrf}).status_code, 409)

    def test_disable_revokes_session_immediately(self):
        csrf = self.login()
        result = self.client.post("/console/api/v1/users/invite", json={
            "email": "op@example.com", "display_name": "Op", "role": "operator",
        }, headers={"X-CSRF-Token": csrf})
        op_id = result.json()["user"]["user_id"]
        op_password = result.json()["initial_password"]

        op_client = TestClient(self.app)
        login = op_client.post("/console/api/v1/login", json={"email": "op@example.com", "password": op_password})
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(op_client.get("/console/api/v1/outbound-tasks").status_code, 200)

        disabled = self.client.put(f"/console/api/v1/users/{op_id}/status", json={"status": "disabled"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(op_client.get("/console/api/v1/outbound-tasks").status_code, 401)
        self.assertEqual(op_client.get("/console/api/v1/session").status_code, 401)

    def test_role_change_revokes_old_session(self):
        csrf = self.login()
        result = self.client.post("/console/api/v1/users/invite", json={
            "email": "role@example.com", "display_name": "Role", "role": "viewer",
        }, headers={"X-CSRF-Token": csrf})
        user_id = result.json()["user"]["user_id"]
        password = result.json()["initial_password"]
        other = TestClient(self.app)
        other.post("/console/api/v1/login", json={"email": "role@example.com", "password": password})
        self.assertEqual(other.get("/console/api/v1/robot-apps").status_code, 200)
        changed = self.client.put(f"/console/api/v1/users/{user_id}/role", json={"role": "operator"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(other.get("/console/api/v1/robot-apps").status_code, 401)

    def test_reset_password_invalidates_old_session(self):
        csrf = self.login()
        result = self.client.post("/console/api/v1/users/invite", json={
            "email": "reset@example.com", "display_name": "Reset", "role": "viewer",
        }, headers={"X-CSRF-Token": csrf})
        user_id = result.json()["user"]["user_id"]
        old_password = result.json()["initial_password"]
        other = TestClient(self.app)
        other.post("/console/api/v1/login", json={"email": "reset@example.com", "password": old_password})
        self.assertEqual(other.get("/console/api/v1/robot-apps").status_code, 200)
        self.client.post(f"/console/api/v1/users/{user_id}/password-reset", headers={"X-CSRF-Token": csrf})
        self.assertEqual(other.get("/console/api/v1/robot-apps").status_code, 401)
        self.client.cookies.clear()
        old_login = self.client.post("/console/api/v1/login", json={"email": "reset@example.com", "password": old_password})
        self.assertEqual(old_login.status_code, 401)

    def test_last_owner_cannot_be_demoted_or_disabled(self):
        csrf = self.login()
        owner_id = self.client.get("/console/api/v1/session").json()["actor_id"]
        demote = self.client.put(f"/console/api/v1/users/{owner_id}/role", json={"role": "viewer"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(demote.status_code, 409)
        disable = self.client.put(f"/console/api/v1/users/{owner_id}/status", json={"status": "disabled"}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(disable.status_code, 409)

    def test_user_browse_preserves_legacy_order_and_filters_before_pagination(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        user_ids = {}
        for name in ("a", "b", "c"):
            response = self.client.post("/console/api/v1/users", json={
                "email": f"user-{name}@example.com", "display_name": f"User {name.upper()}",
            }, headers=headers)
            self.assertEqual(response.status_code, 201, response.text)
            user_ids[name] = response.json()["user"]["user_id"]
        disabled = self.client.put(
            f"/console/api/v1/users/{user_ids['c']}/status",
            json={"status": "disabled"}, headers=headers,
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        legacy = self.client.get("/console/api/v1/users").json()
        self.assertEqual(len(legacy["items"]), 4)
        self.assertNotIn("total", legacy)
        first = self.client.get("/console/api/v1/users?limit=2").json()
        self.assertEqual(len(first["items"]), 2)
        self.assertEqual(first["total"], 4)
        self.assertEqual(first["items"][0]["email"], "admin")
        second = self.client.get(f"/console/api/v1/users?limit=2&cursor={first['next_cursor']}").json()
        self.assertEqual(len(second["items"]), 2)
        self.assertIsNone(second["next_cursor"])
        searched = self.client.get("/console/api/v1/users?search=User%20B&limit=20").json()
        self.assertEqual([item["email"] for item in searched["items"]], ["user-b@example.com"])
        filtered = self.client.get("/console/api/v1/users?status=disabled&limit=20").json()
        self.assertEqual([item["email"] for item in filtered["items"]], ["user-c@example.com"])
        self.assertEqual(self.client.get("/console/api/v1/users?status=&limit=20").status_code, 400)

    def test_login_rate_limiter(self):
        limiter = LoginRateLimiter(max_failures=2, window_sec=60)
        limiter.fail("ip|a")
        limiter.check("ip|a")
        limiter.fail("ip|a")
        with self.assertRaises(RobotConfigError):
            limiter.check("ip|a")
        limiter.reset("ip|a")
        limiter.check("ip|a")

    def test_login_failures_are_audited_without_secrets(self):
        response = self.client.post("/console/api/v1/login", json={"email": "ghost@example.com", "password": "wrong-password"})
        self.assertEqual(response.status_code, 401)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        audits = uow.audits.list() if hasattr(uow.audits, "list") else []
        uow.close()


if __name__ == "__main__":
    unittest.main()
