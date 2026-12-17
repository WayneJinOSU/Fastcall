import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import bootstrap_k8s


class BootstrapK8sTests(unittest.TestCase):
    def test_scheduler_adapter_url_is_in_shared_secret_keys(self):
        self.assertIn("FASTCALL_ADAPTER_INTERNAL_URL", bootstrap_k8s.FASTCALL_SECRET_KEYS)

    def test_database_url_uses_service_without_changing_credentials_or_name(self):
        value = bootstrap_k8s.database_url_for_k8s(
            "mysql+pymysql://fastcall:secret@host.docker.internal:3306/fastcall?charset=utf8mb4"
        )
        self.assertEqual(
            value, "mysql+pymysql://fastcall:secret@mysql/fastcall?charset=utf8mb4"
        )

    def test_external_ip_is_repeated_for_each_cell(self):
        self.assertEqual(
            bootstrap_k8s.external_ips({
                "FASTCALL_CELL_REPLICAS": "2", "FREESWITCH_EXTERNAL_IP": "203.0.113.10",
            }),
            "203.0.113.10,203.0.113.10",
        )
        with self.assertRaisesRegex(RuntimeError, "one IP per Cell"):
            bootstrap_k8s.external_ips({
                "FASTCALL_CELL_REPLICAS": "2", "FREESWITCH_EXTERNAL_IPS": "203.0.113.10",
            })

    def test_mysql_bootstrap_is_idempotent_and_has_no_data_deletion(self):
        accounts = [
            bootstrap_k8s.mysql_account("mysql+pymysql://fastcall:secret@mysql/fastcall"),
            bootstrap_k8s.mysql_account("mysql+pymysql://agent:other@mysql/collection_agents"),
        ]
        sql = bootstrap_k8s.mysql_bootstrap_sql(accounts)
        self.assertIn("CREATE DATABASE IF NOT EXISTS `fastcall`", sql)
        self.assertIn("CREATE USER IF NOT EXISTS 'fastcall'@'%'", sql)
        self.assertIn("GRANT ALL PRIVILEGES ON `collection_agents`.* TO 'agent'@'%'", sql)
        self.assertNotIn("DROP ", sql.upper())
        self.assertNotIn("DELETE ", sql.upper())
        self.assertNotIn("TRUNCATE ", sql.upper())

    def test_existing_databases_skip_schema_import(self):
        with patch.object(
            bootstrap_k8s, "schema_table_names", return_value={"outbound_call"}
        ), patch.object(
            bootstrap_k8s, "mysql_command", return_value=SimpleNamespace(stdout="1\n")
        ) as command:
            bootstrap_k8s.initialize_databases(
                {"PROJECT": "fastcall-k8s"},
                [bootstrap_k8s.mysql_account("mysql+pymysql://fastcall:secret@mysql/fastcall")],
            )
        self.assertEqual(command.call_count, 2)

    def test_empty_databases_import_current_schemas(self):
        with patch.object(
            bootstrap_k8s, "mysql_command", return_value=SimpleNamespace(stdout="0\n")
        ) as command:
            bootstrap_k8s.initialize_databases(
                {"PROJECT": "fastcall-k8s"},
                [bootstrap_k8s.mysql_account("mysql+pymysql://fastcall:secret@mysql/fastcall")],
            )
        self.assertEqual(command.call_count, 3)
        self.assertIn("CREATE TABLE", command.call_args.args[1])

    def test_secret_is_sent_as_json_over_stdin_not_process_arguments(self):
        applied = []
        with patch.object(bootstrap_k8s, "apply", side_effect=lambda document, namespace: applied.append((document, namespace))):
            bootstrap_k8s.apply_secret("fastcall-secret", {"TOKEN": "secret-value"}, "fastcall-k8s")
        document = applied[0][0]
        self.assertIn('"apiVersion": "v1"', document)
        self.assertIn('"kind": "Secret"', document)
        self.assertIn('"data"', document)
        self.assertNotIn("secret-value", document)

    def test_agent_schema_table_names_are_detected_without_backticks(self):
        names = bootstrap_k8s.schema_table_names(
            bootstrap_k8s.DEPLOY / "mysql/agent_current_schema.sql"
        )
        self.assertEqual(names, {"call_record", "call_transcript", "call_analysis"})

    def test_api_service_can_be_exposed_without_caddy(self):
        document = bootstrap_k8s.render_control({
            "PROJECT": "fastcall-k8s", "FASTCALL_IMAGE": "fastcall:dev",
            "COLLECTION_AGENT_WS_URL": "ws://collection-agent/ws-v2",
            "APP_ENV": "prod", "FASTCALL_CELL_STALE_SECONDS": "30",
        })
        self.assertIn("type: LoadBalancer", document)
        self.assertIn("targetPort: 8766", document)
        self.assertIn("port: 443", document)
        self.assertIn("secretName: fastcall-console-tls", document)
        self.assertIn("name: COLLECTION_AGENT_WS_URL", document)
        self.assertIn("value: ws://collection-agent/ws-v2", document)

    def test_mysql_manifest_reuses_named_pvc(self):
        document = bootstrap_k8s.render_mysql({
            "PROJECT": "fastcall-k8s", "K8S_MYSQL_IMAGE": "mysql:8.4",
            "K8S_MYSQL_STORAGE": "5Gi",
        })
        self.assertIn("name: mysql-data", document)
        self.assertIn("claimName: mysql-data", document)
        self.assertIn("type: Recreate", document)
        self.assertNotIn("delete", document.lower())


if __name__ == "__main__":
    unittest.main()
