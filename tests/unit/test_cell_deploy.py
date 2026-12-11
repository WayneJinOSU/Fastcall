import os
import unittest
from unittest.mock import patch

import yaml

from scripts.render_cell_deploy import DEFAULTS, TEMPLATE_PATH, cell_ports, render


class CellDeployTests(unittest.TestCase):
    def values(self):
        return {
            **DEFAULTS,
            "FASTCALL_CELL_REPLICAS": "2",
            "FREESWITCH_EXTERNAL_IPS": "203.0.113.10,203.0.113.11",
        }

    def test_statefulset_has_stable_identity_sidecar_probes_and_safe_lifecycle(self):
        documents = list(yaml.safe_load_all(render(
            TEMPLATE_PATH.read_text(), self.values()
        )))
        headless, analysis, statefulset, first_service, second_service = documents
        self.assertEqual(headless["spec"]["clusterIP"], "None")
        self.assertTrue(headless["spec"]["publishNotReadyAddresses"])
        self.assertEqual(headless["metadata"]["name"], "fastcall-cell")
        self.assertEqual(analysis["metadata"]["name"], "fastcall-adapter")
        self.assertEqual(statefulset["spec"]["replicas"], 2)
        self.assertEqual(statefulset["spec"]["podManagementPolicy"], "OrderedReady")
        self.assertEqual(statefulset["spec"]["updateStrategy"]["type"], "RollingUpdate")
        pod = statefulset["spec"]["template"]["spec"]
        self.assertEqual(pod["terminationGracePeriodSeconds"], 300)
        volume_init, freeswitch = pod["initContainers"]
        self.assertEqual(volume_init["name"], "cell-volume-init")
        self.assertEqual(freeswitch["restartPolicy"], "Always")
        self.assertIn("mod_audio_stream", freeswitch["startupProbe"]["exec"]["command"][-1])
        adapter = pod["containers"][0]
        self.assertEqual(
            adapter["lifecycle"]["preStop"]["exec"]["command"],
            ["python", "-m", "fastcall_adapter.prestop"],
        )
        self.assertEqual(adapter["readinessProbe"]["httpGet"]["path"], "/state/ready")
        environment = {
            item["name"]: item.get("value") for item in adapter["env"]
        }
        self.assertEqual(environment["FASTCALL_ADAPTER_PORT"], "8767")
        self.assertEqual(environment["FASTCALL_CELL_ID"], "$(POD_NAME)")
        self.assertEqual(
            environment["FASTCALL_CELL_DISPATCH_URL"],
            "http://$(POD_NAME).fastcall-cell:8767",
        )
        self.assertEqual(environment["FREESWITCH_HOST"], "127.0.0.1")
        self.assertEqual(
            environment["FASTCALL_MEDIA_WS_URL"], "ws://127.0.0.1:8767/internal/media"
        )
        volumes = {item["name"]: item for item in pod["volumes"]}
        self.assertEqual(volumes["wss-certificates"]["secret"]["secretName"], "fastcall-wss-tls")
        self.assertEqual(
            freeswitch["volumeMounts"][0]["mountPath"],
            "/etc/freeswitch/sip_profiles/external",
        )
        self.assertEqual(
            adapter["volumeMounts"][0]["mountPath"], "/run/fastcall-gateways"
        )
        self.assertEqual(
            freeswitch["volumeMounts"][0]["name"], adapter["volumeMounts"][0]["name"]
        )
        self.assertEqual(
            [item["metadata"]["name"] for item in statefulset["spec"]["volumeClaimTemplates"]],
            ["freeswitch-logs", "freeswitch-db"],
        )
        for ordinal, service in enumerate((first_service, second_service)):
            self.assertEqual(service["spec"]["type"], "LoadBalancer")
            self.assertEqual(
                service["spec"]["selector"]["statefulset.kubernetes.io/pod-name"],
                f"fastcall-cell-{ordinal}",
            )

    def test_cell_external_ports_are_one_to_one_and_non_overlapping(self):
        first = cell_ports(0, 100)
        second = cell_ports(1, 100)
        self.assertEqual(first[:3], [
            ("sip-tcp", 5080, "TCP"), ("sip-udp", 5080, "UDP"), ("wss", 7443, "TCP"),
        ])
        self.assertEqual(second[:3], [
            ("sip-tcp", 5081, "TCP"), ("sip-udp", 5081, "UDP"), ("wss", 7444, "TCP"),
        ])
        self.assertEqual((first[-1][1], second[-1][1]), (16483, 16583))
        self.assertTrue({port for _, port, _ in first}.isdisjoint(
            port for _, port, _ in second
        ))
        with self.assertRaises(ValueError):
            cell_ports(600, 100)

    def test_renderer_requires_one_valid_external_ip_per_cell(self):
        with self.assertRaisesRegex(ValueError, "one IP per Cell"):
            render(TEMPLATE_PATH.read_text(), self.values() | {
                "FREESWITCH_EXTERNAL_IPS": "203.0.113.10"
            })
        with self.assertRaises(ValueError):
            render(TEMPLATE_PATH.read_text(), self.values() | {
                "FREESWITCH_EXTERNAL_IPS": "invalid,203.0.113.11"
            })

    def test_renderer_uses_environment_without_reading_secret_files(self):
        from scripts.render_cell_deploy import main
        with patch.dict(os.environ, {
            "FREESWITCH_EXTERNAL_IPS": "203.0.113.10"
        }, clear=True), patch("builtins.print") as output:
            main()
        self.assertIn("kind: StatefulSet", output.call_args.args[0])

    def test_compose_adapter_stop_budget_covers_drain_timeout(self):
        compose = yaml.safe_load(
            (TEMPLATE_PATH.parents[1] / "compose.yaml").read_text()
        )
        self.assertEqual(compose["services"]["adapter"]["stop_grace_period"], "300s")

    def test_outbound_bundle_has_no_competing_adapter_deployment(self):
        documents = list(yaml.safe_load_all(
            (TEMPLATE_PATH.parent / "fastcall-outbound-deploy.yaml").read_text()
            .replace("${PROJECT}", "fastcall")
            .replace("${FASTCALL_IMAGE}", "fastcall:dev")
            .replace("${APP_ENV}", "prod")
            .replace("${FASTCALL_CELL_STALE_SECONDS}", "30")
        ))
        self.assertEqual(
            [document["metadata"]["name"] for document in documents],
            ["fastcall-scheduler", "fastcall-webhook-worker"],
        )
        scheduler_env = documents[0]["spec"]["template"]["spec"]["containers"][0]["env"]
        stale = next(item for item in scheduler_env if item["name"] == "FASTCALL_CELL_STALE_SECONDS")
        self.assertIsInstance(stale["value"], str)
        self.assertEqual(stale["value"], "30")


if __name__ == "__main__":
    main()
