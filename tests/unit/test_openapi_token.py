import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from scripts.openapi_token import resolve_openapi_token


class OpenApiTokenTests(unittest.TestCase):
    def test_explicit_environment_token_takes_precedence(self):
        with patch.dict(os.environ, {"FASTCALL_OPENAPI_TOKEN": "explicit"}, clear=True):
            with patch("scripts.openapi_token.subprocess.run") as run:
                self.assertEqual(resolve_openapi_token({}), "explicit")
        run.assert_not_called()

    def test_current_container_credential_replaces_stale_file_token(self):
        result = Mock(stdout="current-token\n")
        with patch.dict(os.environ, {}, clear=True):
            with patch("scripts.openapi_token.subprocess.run", return_value=result) as run:
                token = resolve_openapi_token({"FASTCALL_OPENAPI_TOKEN": "stale-token"})
        self.assertEqual(token, "current-token")
        self.assertEqual(run.call_args.args[0][:3], [
            "docker", "exec", "fastcall-fastcall-api-1",
        ])

    def test_k3s_current_credential_is_used_when_compose_is_unavailable(self):
        result = Mock(stdout="k3s-token\n")
        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "scripts.openapi_token.subprocess.run",
                side_effect=[subprocess.CalledProcessError(1, "docker"), result],
            ) as run:
                token = resolve_openapi_token({
                    "FASTCALL_OPENAPI_TOKEN": "stale-token", "PROJECT": "fastcall-k8s",
                })
        self.assertEqual(token, "k3s-token")
        self.assertEqual(run.call_args_list[1].args[0][:5], [
            "kubectl", "-n", "fastcall-k8s", "exec", "deployment/fastcall-api",
        ])

    def test_file_token_is_only_a_fallback_when_container_is_unavailable(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "scripts.openapi_token.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "docker"),
            ):
                token = resolve_openapi_token({"FASTCALL_OPENAPI_TOKEN": "fallback-token"})
        self.assertEqual(token, "fallback-token")

    def test_missing_current_credential_has_a_clear_error(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "scripts.openapi_token.subprocess.run", side_effect=FileNotFoundError
            ):
                with self.assertRaisesRegex(RuntimeError, "No current Tenant Open API credential"):
                    resolve_openapi_token({})


if __name__ == "__main__":
    unittest.main()
