import os
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from deploy.freeswitch import entrypoint


class LocalUserTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.conf_directory = Path(self.temporary_directory.name)
        self.patches = [
            patch.object(entrypoint, "CONF_DIR", self.conf_directory),
            patch.object(
                entrypoint, "TEMPLATE_DIR",
                Path(entrypoint.__file__).parent / "templates",
            ),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temporary_directory.cleanup()

    def test_local_user_is_rendered_with_escaped_credentials(self):
        environment = {
            "FREESWITCH_LOCAL_USER": "8615908280801",
            "FREESWITCH_LOCAL_PASSWORD": 'password"<&12345',
        }
        with patch.dict(os.environ, environment, clear=False):
            entrypoint.configure_local_user()
        destination = self.conf_directory / "directory/default/fastcall-local-user.xml"
        root = ET.parse(destination).getroot()
        self.assertEqual(root.find("user").attrib["id"], "8615908280801")
        self.assertEqual(
            root.find("user/params/param").attrib["value"], 'password"<&12345'
        )
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)

    def test_short_password_is_rejected(self):
        with patch.dict(os.environ, {
            "FREESWITCH_LOCAL_USER": "8615908280801",
            "FREESWITCH_LOCAL_PASSWORD": "1001",
        }, clear=False):
            with self.assertRaisesRegex(RuntimeError, "FREESWITCH_LOCAL_PASSWORD"):
                entrypoint.configure_local_user()

    def test_weak_or_shared_local_password_is_rejected(self):
        cases = (
            {"FREESWITCH_LOCAL_PASSWORD": "aaaaaaaaaaaa"},
            {
                "FREESWITCH_LOCAL_PASSWORD": "Strong-pass-123",
                "FREESWITCH_ESL_PASSWORD": "Strong-pass-123",
            },
            {
                "FREESWITCH_LOCAL_PASSWORD": "Strong-pass-123",
                "FREESWITCH_SIP_PASSWORD": "Strong-pass-123",
            },
        )
        for environment in cases:
            with self.subTest(environment=environment):
                with patch.dict(os.environ, environment, clear=True):
                    with self.assertRaisesRegex(RuntimeError, "FREESWITCH_LOCAL_PASSWORD"):
                        entrypoint.configure_local_user()

    def test_wss_files_are_copied_with_restricted_permissions(self):
        source = self.conf_directory / "mounted"
        source.mkdir()
        for name in ("wss.crt", "wss.key", "wss.pem"):
            (source / name).write_text(name)
            (source / name).chmod(0o600)
        entrypoint.prepare_tls_certificates(source)
        for name in ("wss.crt", "wss.key", "wss.pem"):
            destination = self.conf_directory / "certs" / name
            self.assertEqual(destination.read_text(), name)
            expected_mode = 0o644 if name == "wss.crt" else 0o600
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), expected_mode)

    def test_missing_wss_files_fail_before_startup(self):
        with self.assertRaisesRegex(RuntimeError, "Missing WSS certificate"):
            entrypoint.prepare_tls_certificates(self.conf_directory / "missing")

    def test_gateway_name_and_host_must_be_set_together(self):
        for gateway, host in (("carrier", ""), ("", "sip.example.com")):
            with self.subTest(gateway=gateway, host=host):
                with self.assertRaisesRegex(RuntimeError, "must be set together"):
                    entrypoint.validate_gateway_settings(gateway, host)
        entrypoint.validate_gateway_settings("carrier", "sip.example.com")
        entrypoint.validate_gateway_settings("", "")

    def test_production_requires_a_trunk_and_gateway_dial_mode(self):
        for gateway, host in (("", ""), ("carrier", ""), ("", "sip.example.com")):
            with self.subTest(gateway=gateway, host=host):
                with self.assertRaisesRegex(RuntimeError, "APP_ENV=prod"):
                    entrypoint.validate_gateway_settings(gateway, host, app_env="prod")
        for dial_mode in ("user", "loopback"):
            with self.subTest(dial_mode=dial_mode):
                with self.assertRaisesRegex(RuntimeError, "must be gateway"):
                    entrypoint.validate_gateway_settings(
                        "carrier", "sip.example.com",
                        app_env="prod", dial_mode=dial_mode,
                    )
        entrypoint.validate_gateway_settings(
            "carrier", "sip.example.com", app_env="prod", dial_mode="gateway"
        )

    def test_wss_source_and_destination_must_be_separate(self):
        with self.assertRaisesRegex(RuntimeError, "must be different"):
            entrypoint.prepare_tls_certificates(self.conf_directory / "certs")

    def test_drop_privileges_owns_configuration_logs_and_database(self):
        log_directory = self.conf_directory / "log"
        database_directory = self.conf_directory / "db"
        run_directory = self.conf_directory / "run"
        log_directory.mkdir()
        database_directory.mkdir()
        run_directory.mkdir()
        log_file = log_directory / "freeswitch.log"
        database_file = database_directory / "core.db"
        log_file.touch()
        database_file.touch()
        account = Mock(pw_uid=999, pw_gid=999, pw_name="freeswitch")
        with patch.object(entrypoint, "LOG_DIR", log_directory), patch.object(
            entrypoint, "DB_DIR", database_directory
        ), patch.object(entrypoint, "RUN_DIR", run_directory), patch.object(
            entrypoint.os, "getuid", return_value=0
        ), patch.object(
            entrypoint.pwd, "getpwnam", return_value=account
        ), patch.object(entrypoint.os, "chown") as chown, patch.object(
            entrypoint.os, "initgroups"
        ), patch.object(entrypoint.os, "setgid"), patch.object(entrypoint.os, "setuid"):
            entrypoint.drop_privileges()
        chown.assert_any_call(log_file, 999, 999, follow_symlinks=False)
        chown.assert_any_call(database_file, 999, 999, follow_symlinks=False)
        chown.assert_any_call(run_directory, 999, 999, follow_symlinks=False)


class InventoryGatewayTests(unittest.TestCase):
    def test_render_multiple_gateways_from_non_secret_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            inventory = [
                {
                    "code": "carrier-a", "host": "sip-a.example.com", "register": True,
                    "username_env": "CARRIER_A_USERNAME", "password_env": "CARRIER_A_PASSWORD",
                },
                {
                    "code": "carrier-b", "host": "sip-b.example.com", "register": True,
                    "transport": "tcp", "port": 5061,
                },
            ]
            with patch.object(
                entrypoint, "TEMPLATE_DIR", Path(entrypoint.__file__).parent / "templates"
            ), patch.dict(os.environ, {
                "FASTCALL_SIP_INVENTORY_JSON": json.dumps(inventory),
                "CARRIER_A_USERNAME": "user-a",
                "CARRIER_A_PASSWORD": "secret-a",
                "FASTCALL_SIP_CREDENTIALS_JSON": json.dumps({
                    "carrier-b": {"username": "user-b", "password": "secret-b"},
                }),
            }, clear=False):
                entrypoint.render_inventory_gateways(target)
            first = target / "carrier-a.xml"
            second = target / "carrier-b.xml"
            self.assertIn('name="carrier-a"', first.read_text())
            self.assertIn('value="secret-a"', first.read_text())
            self.assertIn('name="carrier-b"', second.read_text())
            self.assertIn('value="secret-b"', second.read_text())
            self.assertNotIn("secret-a", second.read_text())
            self.assertNotIn("secret-b", first.read_text())
            self.assertIn('value="tcp"', second.read_text())
            self.assertEqual(stat.S_IMODE(first.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(second.stat().st_mode), 0o600)

    def test_empty_inventory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"FASTCALL_SIP_INVENTORY_JSON": "[]"}, clear=False
        ):
            with self.assertRaisesRegex(RuntimeError, "non-empty list"):
                entrypoint.render_inventory_gateways(Path(directory))


class PackageLayoutTests(unittest.TestCase):
    def test_official_package_paths_are_explicit(self):
        self.assertEqual(entrypoint.CONF_DIR, Path("/etc/freeswitch"))
        self.assertEqual(entrypoint.LOG_DIR, Path("/var/log/freeswitch"))
        self.assertEqual(entrypoint.DB_DIR, Path("/var/lib/freeswitch"))
        self.assertEqual(entrypoint.RUN_DIR, Path("/run/freeswitch"))
        self.assertEqual(
            entrypoint.WSS_CERT_SOURCE_DIR, Path("/run/fastcall-wss-certs")
        )


if __name__ == "__main__":
    unittest.main()
