import asyncio
import datetime
import logging
import os
import uuid

import uvicorn
from dotenv import load_dotenv

from fastcall_adapter.api.app import create_app
from fastcall_adapter.application.call_checks import CallCheckUseCase
from fastcall_adapter.application.cell_lifecycle import CellLifecycleService
from fastcall_adapter.application.cells import CellRegistrationError, CellRegistrationService
from fastcall_adapter.application.dispatch import DispatchService
from fastcall_adapter.application.hangup import ReconcileHangupsUseCase
from fastcall_adapter.application.media import AdapterMediaRuntime
from fastcall_adapter.application.ownership import AdapterOwnershipService
from fastcall_adapter.application.telephony_events import FreeSwitchEventPump, FreeSwitchEventService
from fastcall_adapter.application.trunk_health import TrunkHealthService
from fastcall_adapter.application.trunk_provisioning import TrunkProvisioner
from fastcall_adapter.infrastructure.crypto import phone_hmac_from_env, secret_codec_from_env
from fastcall_adapter.infrastructure.database import Database
from fastcall_adapter.infrastructure.gateways.esl import FreeSwitchESL
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_adapter.settings import Settings, result_changed_events_enabled
from fastcall_core.application.communication_facts import CommunicationFactProjector
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError


load_dotenv()
logger = logging.getLogger(__name__)


def _media_url():
    return os.getenv("FASTCALL_MEDIA_WS_URL", "ws://127.0.0.1:8767/internal/media")


def _event_source_timestamp(event):
    try:
        return str(int(event["Event-Date-Timestamp"]))
    except (KeyError, TypeError, ValueError):
        return None


def _event_occurred_at(event):
    timestamp = _event_source_timestamp(event)
    if timestamp is None:
        return utcnow()
    try:
        return datetime.datetime.fromtimestamp(
            int(timestamp) / 1_000_000, datetime.timezone.utc
        ).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        return utcnow()


async def _drain_until_stopped(lifecycle, media_tasks, timeout_seconds):
    await lifecycle.drain()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while True:
        active_calls = lifecycle.status()["active_calls"]
        if active_calls == 0:
            break
        remaining = deadline - loop.time()
        if remaining <= 0:
            logger.warning("Cell drain deadline exceeded; continuing process shutdown")
            return False
        await asyncio.sleep(min(2, remaining))
    if media_tasks:
        await asyncio.wait(
            set(media_tasks), timeout=max(0, deadline - loop.time())
        )
    return True


def _mark_media_event_processed(uow_factory, event_id, process_owner):
    uow = uow_factory()
    try:
        event = uow.telephony.get_call_event("freeswitch", event_id)
        if event is not None and event.process_status == "observed":
            uow.telephony.mark_event_processed(event.id, process_owner, utcnow())
            uow.commit()
    finally:
        uow.close()


def _project_communication_fact(uow_factory, event_id):
    uow = uow_factory()
    try:
        CommunicationFactProjector(uow).execute(event_id)
    except Exception:
        logger.exception("Communication fact projection failed event_id=%s", event_id)
    finally:
        uow.close()


def _mark_communication_fact_exception(uow_factory, call_id):
    uow = uow_factory()
    try:
        CommunicationFactProjector(uow).mark_exception(call_id)
    except Exception:
        logger.exception("Communication fact exception update failed call_id=%s", call_id)
    finally:
        uow.close()


def _recover_communication_facts(uow_factory, after_id=None):
    uow = uow_factory()
    try:
        call_ids = uow.communication_facts.list_recovery_call_ids(after_id=after_id)
    except Exception:
        logger.exception("Communication fact recovery scan failed")
        return after_id
    finally:
        uow.close()
    for call_id in call_ids:
        uow = uow_factory()
        try:
            CommunicationFactProjector(uow).rebuild(call_id)
        except Exception:
            logger.exception("Communication fact recovery failed call_id=%s", call_id)
        finally:
            uow.close()
    return call_ids[-1] if len(call_ids) == 50 else None


async def _handle_event_result(
    event_name, result, dispatcher, media, media_tasks, media_done,
    gateway=None, channel_uuid=None,
):
    call_id = result.get("call_id")
    if not call_id:
        return
    if event_name == "CHANNEL_DESTROY":
        await dispatcher.discard_context(call_id)
    if event_name == "CHANNEL_ANSWER":
        try:
            await gateway.record_call(channel_uuid, call_id)
        except Exception as error:
            logger.warning("Call recording failed for %s: %s", call_id, type(error).__name__)
        task = asyncio.create_task(
            media.run_call(call_id, claim_event_id=result["event_id"])
        )
        media_tasks.add(task)
        task.add_done_callback(media_done)



async def run_adapter():
    logging.basicConfig(level=os.getenv("FASTCALL_LOG_LEVEL", "INFO"))
    settings = Settings.from_env()
    settings.validate()
    database = Database.create(settings.database_url)
    database.verify()
    codec = secret_codec_from_env()
    hmac_keys = phone_hmac_from_env()
    uow_factory = lambda: SqlAlchemyAdapterUnitOfWork(
        database.session_factory(), result_changed_enabled=result_changed_events_enabled
    )
    gateway = FreeSwitchESL(
        os.getenv("FREESWITCH_HOST", "127.0.0.1"),
        int(os.getenv("FREESWITCH_ESL_PORT", "8021")),
        os.environ["FREESWITCH_ESL_PASSWORD"],
        "",
        _media_url(),
        dial_mode=settings.freeswitch_dial_mode,
        media_token=settings.media_token,
        production=settings.app_env == "prod",
        echo_cancel_tail_samples=settings.freeswitch_echo_cancel_tail_samples,
    )
    adapter_boot_id = uuid.uuid4().hex
    cell_registration = CellRegistrationService(
        uow_factory, gateway, settings.cell_id, settings.cell_dispatch_url,
        settings.cell_max_concurrent, adapter_boot_id,
    )
    dispatcher = DispatchService(
        uow_factory, gateway, codec, hmac_keys,
        sip_enabled=settings.sip_enabled,
        cell_id=settings.cell_id, adapter_boot_id=adapter_boot_id,
        cell_registration=cell_registration,
    )
    await cell_registration.initialize()
    await cell_registration.assert_current()
    cell_lifecycle = CellLifecycleService(uow_factory, cell_registration)
    dispatcher.freeswitch_instance_id = cell_registration.freeswitch_instance_id
    media = AdapterMediaRuntime(
        uow_factory, codec, gateway, settings.collection_agent_ws_url, settings.agent_token,
        cell_id=settings.cell_id,
        freeswitch_instance_id=cell_registration.freeswitch_instance_id,
        cell_registration=cell_registration,
        on_claimed=lambda event_id: _mark_media_event_processed(
            uow_factory, event_id, adapter_boot_id
        ),
    )
    trunk_health = TrunkHealthService(
        uow_factory, gateway, cell_registration=cell_registration
    )
    provisioner = TrunkProvisioner(
        uow_factory, gateway, codec,
        os.getenv("FASTCALL_GATEWAY_CONFIG_DIR", "/run/fastcall-gateways"),
        cell_registration=cell_registration,
    )
    app = create_app(
        settings=settings, database=database, secret_codec=codec, phone_hmac=hmac_keys,
        uow_factory=uow_factory, freeswitch_gateway=gateway, media_runtime=media,
        dispatcher=dispatcher,
        cell_id=settings.cell_id,
        freeswitch_instance_id=cell_registration.freeswitch_instance_id,
        cell_lifecycle=cell_lifecycle,
    )
    ownership = AdapterOwnershipService(
        uow_factory, dispatcher.adapter_boot_id,
        lease_seconds=dispatcher.owner_lease_seconds,
        cell_id=settings.cell_id,
        freeswitch_instance_id=cell_registration.freeswitch_instance_id,
    )
    await media.fail_unready_sessions(dispatcher.adapter_boot_id)
    ownership.initialize()
    await cell_registration.assert_current()
    dispatcher.recover_unacknowledged()
    await cell_registration.assert_current()
    media_tasks = set()

    def media_done(task):
        media_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            error = task.exception()
            logger.error(
                "Media task failed", exc_info=(type(error), error, error.__traceback__)
            )

    async def on_processed(event, result):
        await cell_registration.assert_current()
        _project_communication_fact(uow_factory, event.event_id)
        await _handle_event_result(
            event.event_type, result, dispatcher, media, media_tasks, media_done,
            gateway=gateway, channel_uuid=event.payload_json["channel_uuid"],
        )

    event_pump = FreeSwitchEventPump(
        uow_factory, dispatcher.adapter_boot_id, on_processed=on_processed,
        cell_id=settings.cell_id,
        freeswitch_instance_id=cell_registration.freeswitch_instance_id,
        cell_registration=cell_registration,
    )
    await event_pump.run_once()

    async def on_event(event):
        if (
            not event.get("variable_fastcall_call_id")
            or event.get("Unique-ID") != event.get("variable_origination_uuid")
        ):
            return
        event_uow = uow_factory()
        try:
            result = FreeSwitchEventService(
                event_uow, cell_registration=cell_registration
            ).handle(
                instance_id=event.get("Core-UUID") or os.getenv("FREESWITCH_INSTANCE_ID", "default"),
                stream_epoch=event.get("Core-UUID") or os.getenv("FREESWITCH_INSTANCE_ID", "default"),
                event_type=event["Event-Name"],
                event_sequence=event.get("Event-Sequence"),
                channel_uuid=event.get("Unique-ID"),
                origination_uuid=event.get("variable_origination_uuid"),
                fastcall_call_id=event.get("variable_fastcall_call_id"),
                occurred_at=_event_occurred_at(event),
                source_timestamp=_event_source_timestamp(event),
                owner_boot_id=dispatcher.adapter_boot_id,
                cell_id=settings.cell_id,
                freeswitch_instance_id=cell_registration.freeswitch_instance_id,
                raw_hangup_cause=event.get("Hangup-Cause"),
                raw_sip_status=event.get("variable_sip_term_status"),
            )
            if result.get("ack") not in {"observed", "dead"}:
                _project_communication_fact(uow_factory, result["event_id"])
            await cell_registration.assert_current()
            await _handle_event_result(
                event["Event-Name"], result, dispatcher, media, media_tasks, media_done,
                gateway=gateway, channel_uuid=event.get("Unique-ID"),
            )
        except RobotConfigError as error:
            if error.code == "CHANNEL_UUID_CONFLICT":
                _mark_communication_fact_exception(
                    uow_factory, event["variable_fastcall_call_id"]
                )
            logger.exception("FreeSWITCH event processing failed")
        except Exception:
            logger.exception("FreeSWITCH event processing failed")
        finally:
            event_uow.close()

    hangups = ReconcileHangupsUseCase(
        uow_factory, gateway, cell_id=settings.cell_id,
        freeswitch_instance_id=cell_registration.freeswitch_instance_id,
        cell_registration=cell_registration,
    )

    async def heartbeat_cell():
        while True:
            await cell_registration.run_once()
            await asyncio.sleep(settings.cell_heartbeat_seconds)

    async def check_expired():
        communication_recovery_cursor = None
        while True:
            await cell_registration.assert_current()
            uow = uow_factory()
            try:
                ownership.run_once()
                await event_pump.run_once()
                communication_recovery_cursor = _recover_communication_facts(
                    uow_factory, communication_recovery_cursor
                )
                checks = CallCheckUseCase(
                    uow, gateway, cell_id=settings.cell_id,
                    freeswitch_instance_id=cell_registration.freeswitch_instance_id,
                    cell_registration=cell_registration,
                )
                await checks.restore_answered_channels()
                await checks.expire_checks()
                await media.fail_unready_sessions(dispatcher.adapter_boot_id)
                await media.reconcile_pending_failures()
                await hangups.run_once()
            except CellRegistrationError:
                uow.rollback()
                raise
            except Exception as error:
                uow.rollback()
                logger.warning("Call check loop iteration failed: %s", type(error).__name__)
            finally:
                uow.close()
            await asyncio.sleep(1)

    async def probe_trunks():
        while True:
            try:
                await trunk_health.run_once()
            except CellRegistrationError:
                raise
            except Exception as error:
                logger.warning(
                    "Trunk health observation iteration failed: %s", type(error).__name__
                )
            await asyncio.sleep(10)

    async def provision_trunks():
        while True:
            try:
                await provisioner.run_once()
            except CellRegistrationError:
                raise
            except Exception as error:
                logger.warning(
                    "Trunk provisioning iteration failed: %s", type(error).__name__
                )
            await asyncio.sleep(5)

    server = uvicorn.Server(uvicorn.Config(
        app, host="0.0.0.0", port=int(os.getenv("FASTCALL_ADAPTER_PORT", "8767")), log_level="info"
    ))
    server_task = asyncio.create_task(server.serve())
    tasks = [
        server_task,
        asyncio.create_task(gateway.listen_events(on_event)),
        asyncio.create_task(heartbeat_cell()),
        asyncio.create_task(check_expired()),
        asyncio.create_task(probe_trunks()),
        asyncio.create_task(provision_trunks()),
    ]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    if server_task in done:
        await _drain_until_stopped(
            cell_lifecycle, media_tasks, settings.cell_drain_timeout_seconds
        )
    server.should_exit = True
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    for task in done:
        task.result()


if __name__ == "__main__":
    asyncio.run(run_adapter())
