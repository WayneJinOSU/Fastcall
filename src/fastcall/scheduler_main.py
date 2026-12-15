import asyncio
import os

from dotenv import load_dotenv

from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase
from fastcall.application.scheduler import DialScheduler
from fastcall.infrastructure.database import Database
from fastcall.infrastructure.dispatch_client import AdapterDispatchClient
from fastcall.infrastructure.cell_router import CellAdapterRouter
from fastcall.infrastructure.security import phone_hmac_from_env, secret_codec_from_env
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.settings import Settings


load_dotenv()


async def run_scheduler():
    settings = Settings.from_env()
    settings.validate()
    database = Database.create(settings.database_url)
    database.verify()
    uow_factory = lambda: SqlAlchemyUnitOfWork(
        database.session_factory(), cell_stale_seconds=settings.cell_stale_seconds
    )
    global_max_concurrent = int(os.getenv("FASTCALL_GLOBAL_MAX_CONCURRENT", "50"))
    global_calls_per_minute = int(os.getenv("FASTCALL_GLOBAL_CALLS_PER_MINUTE", "60"))
    quota_uow = uow_factory()
    try:
        GlobalDialQuotaUseCase(quota_uow).initialize(
            global_max_concurrent, global_calls_per_minute
        )
    finally:
        quota_uow.close()
    adapter_url = os.environ["FASTCALL_ADAPTER_INTERNAL_URL"]
    dispatcher = AdapterDispatchClient(
        adapter_url, settings.adapter_token,
        CellAdapterRouter(uow_factory, adapter_url),
    )
    scheduler = DialScheduler(
        uow_factory, dispatcher, secret_codec_from_env(), phone_hmac_from_env(),
        global_max_concurrent=global_max_concurrent,
        global_calls_per_minute=global_calls_per_minute,
        cell_stale_seconds=settings.cell_stale_seconds,
    )
    try:
        await scheduler.run()
    finally:
        database.close()


if __name__ == "__main__":
    asyncio.run(run_scheduler())
