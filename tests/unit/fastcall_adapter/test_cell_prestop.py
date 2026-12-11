import unittest
from unittest.mock import AsyncMock, patch

from fastcall_adapter.main import _drain_until_stopped
from fastcall_adapter.prestop import wait_for_drain


class CellPrestopTests(unittest.IsolatedAsyncioTestCase):
    def test_prestop_drains_and_waits_for_zero_active_calls(self):
        responses = iter([{"active_calls": 1}, {"active_calls": 0}])
        calls = []

        def request(base_url, path, token, method="GET"):
            calls.append((path, method))
            return request_json_response(method, responses)

        with patch("fastcall_adapter.prestop.request_json", side_effect=request), patch(
            "fastcall_adapter.prestop.time.sleep", return_value=None
        ):
            result = wait_for_drain("http://127.0.0.1:8767", "token", 10)
        self.assertEqual(result["active_calls"], 0)
        self.assertEqual(calls, [
            ("/internal/v1/cell/drain", "POST"),
            ("/internal/v1/cell/status", "GET"),
            ("/internal/v1/cell/status", "GET"),
        ])

    async def test_normal_shutdown_waits_for_active_calls(self):
        class Lifecycle:
            def __init__(self):
                self.drained = False
                self.reads = 0

            async def drain(self):
                self.drained = True

            def status(self):
                self.reads += 1
                return {"active_calls": 0 if self.reads > 1 else 1}

        lifecycle = Lifecycle()
        with patch("fastcall_adapter.main.asyncio.sleep", new_callable=AsyncMock):
            result = await _drain_until_stopped(lifecycle, set(), 10)
        self.assertTrue(result)
        self.assertTrue(lifecycle.drained)
        self.assertEqual(lifecycle.reads, 2)

    async def test_shutdown_timeout_does_not_claim_call_completion(self):
        class Lifecycle:
            async def drain(self):
                return None

            def status(self):
                return {"active_calls": 1}

        with self.assertLogs("fastcall_adapter.main", level="WARNING"):
            result = await _drain_until_stopped(Lifecycle(), set(), 0.001)
        self.assertFalse(result)


def request_json_response(method, responses):
    if method == "POST":
        return {"accepting": False}
    return next(responses)
