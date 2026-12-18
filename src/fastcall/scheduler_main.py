import asyncio
import logging
import os

from dotenv import load_dotenv

from fastcall.application.billing import BillingCoordinator
from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase
from fastcall.application.line_costs import LineCostEstimateService
from fastcall.application.scheduler import DialScheduler
from fastcall.infrastructure.database import Database
from fastcall.infrastructure.dispatch_client import AdapterDispatchClient
from fastcall.infrastructure.cell_router import CellAdapterRouter
from fastcall.infrastructure.security import phone_hmac_from_env, secret_codec_from_env
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.settings import Settings


load_dotenv()
logger = logging.getLogger(__name__)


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
    secret_codec = secret_codec_from_env()
    billing_coordinator = BillingCoordinator(uow_factory, secret_codec)
    line_cost_estimates = LineCostEstimateService(uow_factory, secret_codec)
    scheduler = DialScheduler(
        uow_factory, dispatcher, secret_codec, phone_hmac_from_env(),
        global_max_concurrent=global_max_concurrent,
        global_calls_per_minute=global_calls_per_minute,
        cell_stale_seconds=settings.cell_stale_seconds,
        billing_coordinator=billing_coordinator,
        billing_enabled=settings.billing_enabled,
    )
    async def billing_loop():
        while True:
            if settings.billing_enabled:
                try:
                    await asyncio.to_thread(billing_coordinator.process_pending)
                except Exception:
                    logger.exception("Billing coordinator iteration failed")
            await asyncio.sleep(1)
    async def line_cost_loop():
        while True:
            if settings.line_cost_estimation_enabled:
                try:
                    await asyncio.to_thread(line_cost_estimates.process_pending)
                except Exception:
                    logger.exception("Line cost estimation iteration failed")
            await asyncio.sleep(1)
    try:
        await asyncio.gather(scheduler.run(), billing_loop(), line_cost_loop())
    finally:
        database.close()


if __name__ == "__main__":
    asyncio.run(run_scheduler())
