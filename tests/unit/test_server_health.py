import importlib.util
import logging
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from collection_agents.server.routes import register_routes


class ServerHealthTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        register_routes(app)
        self.client = TestClient(app)

    def test_liveness_does_not_depend_on_database(self):
        with patch("collection_agents.server.routes.DBClient.get_one") as get_one:
            response = self.client.get("/state/up")
        self.assertEqual(response.status_code, 200)
        get_one.assert_not_called()

    def test_readiness_checks_database(self):
        with patch("collection_agents.server.routes.DBClient.get_one", return_value={"alive": 1}) as get_one:
            response = self.client.get("/state/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(str(get_one.call_args.args[0]), "SELECT 1 AS alive")

    def test_readiness_fails_closed_without_database(self):
        with patch("collection_agents.server.routes.DBClient.get_one", side_effect=TimeoutError):
            response = self.client.get("/state/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["msg"], "database unavailable")


class DatabaseConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.module_path = (
            Path(__file__).resolve().parents[2]
            / "src/collection_agents/storage/db.py"
        )

    def load_module(self):
        spec = importlib.util.spec_from_file_location("agent_db_config_test", self.module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_missing_and_non_mysql_urls_are_rejected(self):
        for database_url in ("", "sqlite:///data/agents.db", "postgresql://localhost/agents"):
            with self.subTest(database_url=database_url), patch.dict(
                os.environ, {"DATABASE_URL": database_url}, clear=True
            ):
                with self.assertRaisesRegex(RuntimeError, "mysql\\+pymysql"):
                    self.load_module()

    def test_database_log_excludes_credentials_and_query_parameters(self):
        with patch.dict(os.environ, {
            "DATABASE_URL": "mysql+pymysql://agent:secret@mysql:3306/agents?password=also-secret",
        }, clear=True), patch.object(logging.Logger, "info") as log_info:
            module = self.load_module()
        module.engine.dispose()
        arguments = log_info.call_args.args
        message = arguments[0] % arguments[1:]
        self.assertIn("mysql/agents", message)
        self.assertNotIn("secret", message)


if __name__ == "__main__":
    unittest.main()
