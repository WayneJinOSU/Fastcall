import os
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts.render_collection_agent_deploy import DEFAULTS, TEMPLATE_PATH, render


ROOT = Path(__file__).resolve().parents[2]


class CollectionAgentDeployTests(unittest.TestCase):
    def test_kubernetes_bundle_is_multi_replica_and_uses_runtime_port(self):
        documents = list(yaml.safe_load_all(render(TEMPLATE_PATH.read_text(), DEFAULTS)))
        deployment, service, pdb = documents
        container = deployment["spec"]["template"]["spec"]["containers"][0]

        self.assertEqual(deployment["spec"]["replicas"], 2)
        self.assertEqual(deployment["spec"]["strategy"]["type"], "RollingUpdate")
        self.assertEqual(deployment["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"], 0)
        self.assertEqual(container["ports"][0]["containerPort"], 8765)
        self.assertEqual(service["spec"]["ports"][0]["targetPort"], "http")
        self.assertEqual(pdb["spec"]["minAvailable"], 1)
        self.assertNotIn("Ingress", [document["kind"] for document in documents])

        probes = [container[name] for name in ("startupProbe", "livenessProbe", "readinessProbe")]
        self.assertTrue(all(probe["httpGet"]["port"] == "http" for probe in probes))
        self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/state/ready")
        self.assertGreaterEqual(deployment["spec"]["template"]["spec"]["terminationGracePeriodSeconds"], 240)

        environment = {item["name"]: item.get("value") for item in container["env"]}
        self.assertEqual(environment["APP_ENV"], "prod")
        self.assertEqual(environment["FASTCALL_ADAPTER_INTERNAL_URL"], "http://fastcall-adapter:8767")
        self.assertEqual(environment["STANDARD_BARGE_IN_GATE_MODE"], "off")
        self.assertEqual(environment["STANDARD_BARGE_IN_ACOUSTIC_ENABLED"], "true")
        volumes = {item["name"]: item for item in deployment["spec"]["template"]["spec"]["volumes"]}
        self.assertTrue(volumes["models"]["persistentVolumeClaim"]["readOnly"])
        self.assertIn("emptyDir", volumes["agent-data"])
        self.assertIn("emptyDir", volumes["agent-audio-cache"])

    def test_renderer_rejects_single_replica_pdb_bundle(self):
        with self.assertRaisesRegex(ValueError, "at least 2"):
            render(TEMPLATE_PATH.read_text(), {**DEFAULTS, "COLLECTION_AGENT_REPLICAS": "1"})

    def test_standalone_compose_has_no_fastcall_or_database_service(self):
        compose = yaml.safe_load((ROOT / "deploy/collection-agent-compose.yaml").read_text())
        self.assertEqual(list(compose["services"]), ["collection-agent"])
        agent = compose["services"]["collection-agent"]
        self.assertNotIn("depends_on", agent)
        self.assertEqual(agent["environment"]["DATABASE_URL"], "${AGENT_DATABASE_URL:?AGENT_DATABASE_URL is required}")
        self.assertEqual(agent["environment"]["STANDARD_BARGE_IN_GATE_MODE"], "${STANDARD_BARGE_IN_GATE_MODE:-off}")
        self.assertIn("/state/ready", agent["healthcheck"]["test"][-1])
        self.assertEqual(agent["stop_grace_period"], "300s")

    def test_renderer_uses_environment_without_reading_secret_files(self):
        with patch.dict(os.environ, {"COLLECTION_AGENT_REPLICAS": "3"}, clear=True):
            from scripts.render_collection_agent_deploy import main
            with patch("pathlib.Path.read_text", return_value="${COLLECTION_AGENT_REPLICAS}"), patch("builtins.print") as output:
                main()
        output.assert_called_once_with("3", end="")


if __name__ == "__main__":
    unittest.main()
