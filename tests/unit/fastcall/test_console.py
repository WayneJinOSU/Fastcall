import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.api.console.auth import hash_password
from fastcall.application.console_users import seed_console_owner
from fastcall_core.infrastructure.orm import Base, RobotConfigAuditLogModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.main import create_app
from fastcall.settings import Settings


class ConsoleApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token", "admin",
            hash_password("correct-password"), "x" * 48,
        )
        self.app = create_app(
            settings=settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
        )
        self.client = TestClient(self.app)
        seed_uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(settings, seed_uow)
        seed_uow.close()

    def tearDown(self):
        self.engine.dispose()

    def login(self):
        response = self.client.post("/console/api/v1/login", json={"actor_id": "admin", "password": "correct-password"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["csrf_token"]

    def test_session_login_and_csrf(self):
        self.assertEqual(self.client.get("/console/api/v1/robot-apps").status_code, 401)
        bad = self.client.post("/console/api/v1/login", json={"actor_id": "admin", "password": "wrong"})
        self.assertEqual(bad.status_code, 401)
        csrf = self.login()
        session = self.client.get("/console/api/v1/session")
        self.assertEqual(session.status_code, 200)
        self.assertEqual(session.json()["actor_id"], "admin")
        self.assertNotIn("management-token", session.text)
        self.assertNotIn("resolve-token", session.text)
        payload = {"app_code": "console-app", "name": "Console App"}
        self.assertEqual(self.client.post("/console/api/v1/robot-apps", json=payload).status_code, 403)
        created = self.client.post("/console/api/v1/robot-apps", json=payload, headers={"X-CSRF-Token": csrf})
        self.assertEqual(created.status_code, 201, created.text)
        with self.sessions() as session_db:
            audit = session_db.execute(select(RobotConfigAuditLogModel).where(RobotConfigAuditLogModel.action == "app.create")).scalar_one()
            self.assertEqual(audit.actor, "admin")

    def test_logout_deletes_fastcall_cookie(self):
        csrf = self.login()
        response = self.client.post(
            "/console/api/v1/logout", headers={"X-CSRF-Token": csrf}
        )
        self.assertEqual(response.status_code, 200)
        cookies = response.headers.get_list("set-cookie")
        self.assertTrue(any("fastcall_console_session" in cookie for cookie in cookies))

    def test_legacy_cookie_name_is_not_accepted(self):
        self.login()
        token = self.client.cookies.get("fastcall_console_session")
        self.client.cookies.delete("fastcall_console_session")
        self.client.cookies.set("robot_config_console_session", token)
        response = self.client.get("/console/api/v1/robot-apps")
        self.assertEqual(response.status_code, 401)

    def test_default_uow_factory_uses_database_session(self):
        from fastcall.infrastructure.database import Database

        app = create_app(
            settings=self.app.state.settings,
            database=Database(self.engine, self.sessions),
            validate_startup=False,
        )
        client = TestClient(app)
        client.post("/console/api/v1/login", json={"actor_id": "admin", "password": "correct-password"})
        response = client.get("/console/api/v1/robot-apps")
        self.assertEqual(response.status_code, 200, response.text)

    def test_app_code_is_generated_from_name_only(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        first = self.client.post("/console/api/v1/robot-apps", json={"name": "Duplicate Name"}, headers=headers)
        second = self.client.post("/console/api/v1/robot-apps", json={"name": "Duplicate Name"}, headers=headers)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 201, second.text)
        first_code = first.json()["app_code"]
        self.assertRegex(first_code, r"^robot_[0-9a-f]{32}$")
        self.assertNotEqual(first_code, second.json()["app_code"])
        self.assertEqual(first.json()["draft"]["app"]["code"], first_code)

    def test_app_browse_searches_filters_and_paginates_without_changing_legacy_list(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        for code, name in (("robot-a", "Alpha"), ("robot-b", "Beta"), ("robot-c", "Alpha Plus"), ("robot-d", "Delta")):
            response = self.client.post(
                "/console/api/v1/robot-apps", json={"app_code": code, "name": name},
                headers=headers,
            )
            self.assertEqual(response.status_code, 201, response.text)
        app_b = self.client.get("/console/api/v1/robot-apps").json()["items"][1]
        disabled = self.client.put(
            f"/console/api/v1/robot-apps/{app_b['app_id']}/enabled",
            json={"enabled": False}, headers=headers,
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)

        legacy = self.client.get("/console/api/v1/robot-apps").json()
        self.assertEqual(len(legacy["items"]), 4)
        self.assertNotIn("total", legacy)
        first = self.client.get("/console/api/v1/robot-apps?limit=2").json()
        self.assertEqual([item["app_code"] for item in first["items"]], ["robot-a", "robot-b"])
        self.assertEqual(first["total"], 4)
        self.assertEqual(first["summary"], {"total": 4, "enabled": 3, "disabled": 1, "unpublished": 4})
        second = self.client.get(
            f"/console/api/v1/robot-apps?limit=2&cursor={first['next_cursor']}"
        ).json()
        self.assertEqual([item["app_code"] for item in second["items"]], ["robot-c", "robot-d"])
        self.assertIsNone(second["next_cursor"])

        searched = self.client.get("/console/api/v1/robot-apps?search=Alpha&limit=12").json()
        self.assertEqual([item["app_code"] for item in searched["items"]], ["robot-a", "robot-c"])
        self.assertEqual(searched["total"], 2)
        self.assertEqual(searched["summary"]["total"], 4)
        filtered = self.client.get("/console/api/v1/robot-apps?status=disabled&limit=12").json()
        self.assertEqual([item["app_code"] for item in filtered["items"]], ["robot-b"])
        self.assertEqual(filtered["total"], 1)
        stale = self.client.get(
            f"/console/api/v1/robot-apps?search=Beta&limit=2&cursor={first['next_cursor']}"
        )
        self.assertEqual(stale.status_code, 400, stale.text)
        self.assertEqual(stale.json()["error"]["code"], "INVALID_CURSOR")

    def test_app_browse_uses_literal_case_and_accent_sensitive_search(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        for code, name in (("robot-Alpha", "Alpha"), ("robot-accent", "Éclair"), ("robot-percent", "100%_Real")):
            response = self.client.post(
                "/console/api/v1/robot-apps", json={"app_code": code, "name": name}, headers=headers,
            )
            self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?search=Alpha&limit=12").json()["total"], 1)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?search=alpha&limit=12").json()["total"], 0)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?search=Éclair&limit=12").json()["total"], 1)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?search=éclair&limit=12").json()["total"], 0)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?search=%25&limit=12").json()["total"], 1)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?search=_&limit=12").json()["total"], 1)
        self.assertEqual(self.client.get("/console/api/v1/robot-apps?status=&limit=12").status_code, 400)

    def test_quota_update_uses_independent_version_and_supports_disable(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        created = self.client.post(
            "/console/api/v1/robot-apps", json={"name": "Quota"}, headers=headers
        )
        app = created.json()
        self.assertIsNone(app["quota"]["max_concurrent_calls"])
        response = self.client.put(
            f"/console/api/v1/robot-apps/{app['app_id']}/quota",
            json={
                "max_concurrent_calls": 10, "calls_per_minute": 60,
                "expected_quota_version": 1,
            }, headers=headers,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["quota"], {
            "max_concurrent_calls": 10, "calls_per_minute": 60, "quota_version": 2,
            "active_call_count": 0,
        })
        self.assertEqual(response.json()["draft_revision"], 1)
        conflict = self.client.put(
            f"/console/api/v1/robot-apps/{app['app_id']}/quota",
            json={
                "max_concurrent_calls": 5, "calls_per_minute": 30,
                "expected_quota_version": 1,
            }, headers=headers,
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["error"]["code"], "APP_QUOTA_VERSION_CONFLICT")
        disabled = self.client.put(
            f"/console/api/v1/robot-apps/{app['app_id']}/quota",
            json={
                "max_concurrent_calls": None, "calls_per_minute": None,
                "expected_quota_version": 2,
            }, headers=headers,
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertIsNone(disabled.json()["quota"]["max_concurrent_calls"])
        self.assertIsNone(disabled.json()["quota"]["calls_per_minute"])

    def test_duplicate_route_creates_copy_with_new_identity(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        created = self.client.post("/console/api/v1/robot-apps", json={"name": "Origin"}, headers=headers)
        self.assertEqual(created.status_code, 201, created.text)
        app_id = created.json()["app_id"]
        duplicated = self.client.post(f"/console/api/v1/robot-apps/{app_id}/duplicate", headers=headers)
        self.assertEqual(duplicated.status_code, 201, duplicated.text)
        clone = duplicated.json()
        self.assertEqual(clone["name"], "Origin 副本")
        self.assertTrue(clone["app_code"].endswith("-copy"))
        self.assertEqual(clone["draft"]["app"]["code"], clone["app_code"])
        self.assertNotEqual(clone["app_id"], app_id)


class ConsoleStaticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "assets").mkdir()
        (root / "index.html").write_text("<html><body>Robot Config</body></html>")
        (root / "assets" / "app.js").write_text("console.log('ok')")
        settings = Settings("test", "mysql+pymysql://u:p@host/db", "a", "b", "admin", "hash", "x" * 48)
        self.client = TestClient(create_app(settings=settings, console_static_dir=root, validate_startup=False))

    def tearDown(self):
        self.temp.cleanup()

    def test_spa_assets_cache_and_api_404(self):
        root = self.client.get("/", follow_redirects=False)
        self.assertEqual(root.headers["location"], "/console/tasks")
        deep = self.client.get("/console/apps/app_1/edit")
        self.assertEqual(deep.status_code, 200)
        self.assertEqual(deep.headers["cache-control"], "no-cache")
        asset = self.client.get("/console/assets/app.js")
        self.assertEqual(asset.status_code, 200)
        self.assertIn("immutable", asset.headers["cache-control"])
        missing = self.client.get("/console/api/v1/not-found")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()


class ConsoleLayeringTests(unittest.TestCase):
    def test_console_controller_does_not_import_management_controller(self):
        import ast

        path = Path("src/fastcall/api/console/routes.py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imported.update(
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        )
        self.assertNotIn("fastcall.api.management", imported)
        self.assertIn("fastcall.application.publication", imported)
        self.assertIn("fastcall.application.robot_apps", imported)
