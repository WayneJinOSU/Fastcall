import asyncio
import random

from sqlalchemy.exc import OperationalError


LOCK_CONTENTION_CODES = {1205, 1213}


def is_lock_contention(error):
    original = getattr(error, "orig", None)
    args = getattr(original, "args", ())
    return bool(args) and args[0] in LOCK_CONTENTION_CODES


async def run_with_lock_retry(operation, max_attempts=3):
    for attempt in range(max_attempts):
        try:
            return await operation()
        except OperationalError as error:
            if not is_lock_contention(error) or attempt + 1 == max_attempts:
                raise
            await asyncio.sleep(0.05 * (2 ** attempt) + random.random() * 0.05)
    raise AssertionError("unreachable")
