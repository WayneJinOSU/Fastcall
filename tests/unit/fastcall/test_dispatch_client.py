import unittest
from unittest.mock import patch

from fastcall.infrastructure.dispatch_client import AdapterDispatchClient
from fastcall_core.domain.errors import RobotConfigError


class FakeResponse:
    def __init__(self, status_code, body=None, invalid_json=False):
        self.status_code = status_code
        self.body = body
        self.invalid_json = invalid_json

    def json(self):
        if self.invalid_json:
            raise ValueError("invalid json")
        return self.body


class FakeClient:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, *args, **kwargs):
        return self.response


class DispatchClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_adapter_structured_error_code(self):
        response = FakeResponse(429, {"error": {"code": "APP_RATE_LIMITED"}})
        with patch(
            "fastcall.infrastructure.dispatch_client.httpx.AsyncClient",
            return_value=FakeClient(response),
        ):
            with self.assertRaises(RobotConfigError) as caught:
                await AdapterDispatchClient("http://adapter", "token").dispatch("call_1")
        self.assertEqual(caught.exception.code, "APP_RATE_LIMITED")

    async def test_non_json_error_uses_generic_dispatch_failure(self):
        response = FakeResponse(500, invalid_json=True)
        with patch(
            "fastcall.infrastructure.dispatch_client.httpx.AsyncClient",
            return_value=FakeClient(response),
        ):
            with self.assertRaises(RobotConfigError) as caught:
                await AdapterDispatchClient("http://adapter", "token").dispatch("call_1")
        self.assertEqual(caught.exception.code, "ADAPTER_DISPATCH_FAILED")


if __name__ == "__main__":
    unittest.main()
