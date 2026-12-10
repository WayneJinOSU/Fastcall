import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy.exc import OperationalError

from fastcall_core.application.lock_retry import run_with_lock_retry


def lock_error(code):
    return OperationalError("lock", {}, Exception(code, "lock contention"))


class LockRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_contention_retries_with_fresh_operation(self):
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            if calls < 3:
                raise lock_error(1213)
            return "recovered"

        with patch(
            "fastcall_core.application.lock_retry.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            self.assertEqual(await run_with_lock_retry(operation), "recovered")
        self.assertEqual(calls, 3)

    async def test_non_lock_error_is_not_retried(self):
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise lock_error(2006)

        with self.assertRaises(OperationalError):
            await run_with_lock_retry(operation)
        self.assertEqual(calls, 1)

    async def test_retry_is_bounded(self):
        calls = 0

        async def operation():
            nonlocal calls
            calls += 1
            raise lock_error(1205)

        with patch(
            "fastcall_core.application.lock_retry.asyncio.sleep",
            new_callable=AsyncMock,
        ), self.assertRaises(OperationalError):
            await run_with_lock_retry(operation)
        self.assertEqual(calls, 3)


if __name__ == "__main__":
    unittest.main()
