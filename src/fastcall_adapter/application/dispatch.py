import asyncio
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy.exc import OperationalError

from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.lock_retry import is_lock_contention, run_with_lock_retry
from fastcall_core.application.reservations import ReleaseUnauthorizedReservationUseCase
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.outbound_ports import CallEventRecord
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.calls import DEFAULT_CELL_ID
from fastcall_adapter.application.dial_numbers import dial_callee, validate_callee
from fastcall_adapter.application.cells import CellRegistrationError


logger = logging.getLogger(__name__)


@dataclass
class _SendContext:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    state: str = "NONE"


class DispatchService:
    def __init__(
        self, uow_factory, gateway, secret_codec, phone_hmac, *,
        global_max_concurrent=50, global_calls_per_minute=60, clock=utcnow,
        adapter_boot_id=None, sip_enabled=True,
        owner_lease_seconds=30, originate_deadline_seconds=15,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None, cell_registration=None,
    ):
        self.uow_factory = uow_factory
        self.gateway = gateway
        self.secret_codec = secret_codec
        self.phone_hmac = phone_hmac
        self.global_max_concurrent = global_max_concurrent
        self.global_calls_per_minute = global_calls_per_minute
        self.clock = clock
        self.adapter_boot_id = adapter_boot_id or uuid.uuid4().hex
        self.sip_enabled = sip_enabled
        self.owner_lease_seconds = owner_lease_seconds
        self.originate_deadline_seconds = originate_deadline_seconds
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id
        self.cell_registration = cell_registration
        self._contexts = {}
        self._contexts_lock = asyncio.Lock()

    async def _context(self, call_id):
        async with self._contexts_lock:
            return self._contexts.setdefault(call_id, _SendContext())

    async def discard_context(self, call_id):
        async with self._contexts_lock:
            context = self._contexts.get(call_id)
        if context is None:
            return
        async with context.lock:
            self._contexts.pop(call_id, None)

    def _phone(self, uow, call):
        contact = uow.contacts.get(call.contact_id)
        return self.secret_codec.decrypt(
            contact.phone_ciphertext, contact.encryption_key_version
        )

    def _hmac_versions(self, uow, call, phone=None):
        return self.phone_hmac.all_versions(phone or self._phone(uow, call))

    def _validate_call_cell(self, call):
        if (call.cell_id or DEFAULT_CELL_ID) != self.cell_id:
            raise RobotConfigError("CALL_CELL_MISMATCH", "Call belongs to another Adapter Cell")
        if (
            self.freeswitch_instance_id is not None
            and call.freeswitch_instance_id is not None
            and call.freeswitch_instance_id != self.freeswitch_instance_id
        ):
            raise RobotConfigError(
                "CALL_CELL_MISMATCH", "Call belongs to another FreeSWITCH incarnation"
            )

    def _assert_accepting(self, uow):
        if getattr(self.cell_registration, "registration_epoch", None) is None:
            return
        if not uow.cells.is_accepting(
            self.cell_id,
            self.adapter_boot_id,
            self.cell_registration.registration_epoch,
            self.freeswitch_instance_id,
        ):
            raise RobotConfigError(
                "CELL_NOT_ACCEPTING", "Adapter Cell is draining, disabled, or stale"
            )

    async def _check_capability(self, uow, call):
        try:
            trunk = uow.dispatch.get_trunk(call.trunk_id)
            if trunk is None:
                raise RobotConfigError("ROUTE_NOT_ELIGIBLE", "Selected Trunk is missing")
            await asyncio.wait_for(
                self.gateway.probe_gateway(trunk.code, trunk.register), timeout=2
            )
        except RobotConfigError:
            raise
        except Exception as error:
            raise RobotConfigError(
                "SIP_UNAVAILABLE", "SIP capability is unavailable"
            ) from error

    async def dispatch(self, call_id):
        context = await self._context(call_id)
        async with context.lock:
            if self.cell_registration is not None:
                async with self.cell_registration.lifecycle_lock:
                    return await self._dispatch_current(call_id, context)
            return await self._dispatch_current(call_id, context)

    async def _dispatch_current(self, call_id, context):
        if context.state == "STARTED":
            return {"call_id": call_id, "dispatch": "already_started"}
        authorization = await run_with_lock_retry(
            lambda: self._authorize_call(call_id, context)
        )
        if authorization is not None:
            return authorization
        return await self._originate_once(call_id, context)

    async def _authorize_call(self, call_id, context):
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            if call is None:
                raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
            self._validate_call_cell(call)
            self._assert_accepting(uow)
            if call.dial_requested_at is not None or call.status != "reserved":
                return self._checking(uow, call_id)
            task = uow.tasks.get(call.task_id)
            if task.origin == "mock_call":
                raise RobotConfigError("MOCK_CALL_DISABLED", "Mock Call has been removed")
            if not self.sip_enabled:
                raise RobotConfigError("SIP_NOT_CONFIGURED", "SIP is not configured")
            phone = validate_callee(self._phone(uow, call))
            await self._check_capability(uow, call)
            uow.dispatch.authorize(
                call_id,
                call.state_version,
                self.adapter_boot_id,
                self.clock(),
                self._hmac_versions(uow, call, phone),
                self.global_max_concurrent,
                self.global_calls_per_minute,
                destination=phone,
                owner_lease_seconds=self.owner_lease_seconds,
                originate_deadline_seconds=self.originate_deadline_seconds,
                accepting=(
                    (
                        self.cell_id,
                        self.adapter_boot_id,
                        self.cell_registration.registration_epoch,
                        self.freeswitch_instance_id,
                    ) if getattr(
                        self.cell_registration, "registration_epoch", None
                    ) is not None else None
                ),
            )
            uow.commit()
        except RobotConfigError as error:
            uow.rollback()
            if error.code != "CALL_CELL_MISMATCH":
                self._release_or_fail(uow, call_id, error.code)
            raise
        except OperationalError as error:
            uow.rollback()
            if is_lock_contention(error):
                raise
            return await self._after_unknown_commit(call_id, context)
        except Exception:
            uow.rollback()
            uow.close()
            return await self._after_unknown_commit(call_id, context)
        finally:
            if not uow.session.is_active:
                uow.rollback()
            uow.close()
        return None

    async def _after_unknown_commit(self, call_id, context):
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            if call is None:
                raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
            self._validate_call_cell(call)
            if call.dial_requested_at is None and call.status == "reserved":
                ReleaseUnauthorizedReservationUseCase(uow, self.clock).execute(call_id)
                return {"call_id": call_id, "dispatch": "not_authorized"}
            if call.adapter_boot_id == self.adapter_boot_id and context.state == "NONE":
                uow.close()
                return await self._originate_once(call_id, context)
            return self._checking(uow, call_id)
        finally:
            if not uow.session.is_active:
                uow.rollback()
            uow.close()

    def _checking(self, uow, call_id):
        try:
            call = uow.calls.get(call_id)
            if call.status in ("reserved", "dialing"):
                uow.dispatch.mark_checking(call_id, self.clock())
                uow.commit()
            logger.warning(
                "Dispatch outcome is unknown; Call requires channel reconciliation call_id=%s",
                call_id,
            )
            return {"call_id": call_id, "dispatch": "checking"}
        finally:
            uow.close()

    def _release_or_fail(self, uow, call_id, error_code):
        try:
            call = uow.calls.get(call_id)
            if call and call.status == "reserved" and call.dial_requested_at is None:
                if error_code in (
                    "CALL_BLACKLISTED", "ROBOT_DISABLED", "MOCK_CALL_DISABLED",
                ):
                    FinalizeCallUseCase(uow, self.clock).execute(
                        call_id, "failed", error_code, "failed",
                        failure_code=error_code, termination_reason="DIAL_PRECHECK_FAILED",
                    )
                else:
                    ReleaseUnauthorizedReservationUseCase(uow, self.clock).execute(
                        call_id, failure_code=error_code,
                        termination_reason="DIAL_PRECHECK_FAILED",
                    )
        except Exception:
            uow.rollback()
        finally:
            uow.close()

    async def _originate_once(self, call_id, context):
        if context.state == "STARTED":
            return {"call_id": call_id, "dispatch": "already_started"}
        context.state = "STARTED"
        uow = self.uow_factory()
        response = None
        try:
            call = uow.calls.get(call_id)
            self._validate_call_cell(call)
            if not uow.ownership.is_owner(
                call_id, self.adapter_boot_id, call.adapter_owner_epoch,
                self.cell_id, self.freeswitch_instance_id,
            ):
                raise RobotConfigError("CALL_NOT_OWNER", "Call ownership is not current")
            contact = uow.contacts.get(call.contact_id)
            trunk = uow.dispatch.get_trunk(call.trunk_id)
            if trunk is None:
                raise RobotConfigError("ROUTE_NOT_ELIGIBLE", "Selected Trunk is missing")
            callee = dial_callee(
                self.secret_codec.decrypt(
                    contact.phone_ciphertext, contact.encryption_key_version
                ),
                trunk.outbound_plus_replacement,
            )
            if self.cell_registration is not None:
                self._assert_accepting(uow)
                await self.cell_registration.assert_current()
            response = await self.gateway.originate(
                call_id=call.id,
                origination_uuid=call.origination_uuid,
                callee=callee,
                task_id=call.task_id,
                contact_id=call.contact_id,
                gateway=trunk.code,
            )
            if self.cell_registration is not None:
                await self.cell_registration.assert_current()
            now = self.clock()
            payload = {"call_id": call_id, "job_uuid": response.get("job_uuid")}
            uow.call_events.enqueue(CallEventRecord(
                id=new_id("evt"), source="adapter",
                event_id=f"adapter:{self.adapter_boot_id}:{call_id}:originate",
                event_type="command.originate", task_id=call.task_id,
                contact_id=call.contact_id, call_id=call_id, occurred_at=now,
                received_at=now, payload_json=payload,
                payload_hash=hashlib.sha256(json.dumps(
                    payload, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")).hexdigest(),
                process_status="processed", process_owner=None, process_lease_until=None,
                process_attempts=1, next_process_at=None, processed_at=now, last_error=None,
            ))
            uow.commit()
            uow.dispatch.acknowledge(
                call_id, response.get("uuid") or call.origination_uuid, self.clock()
            )
            uow.commit()
            return {"call_id": call_id, "dispatch": "started", "job_uuid": response.get("job_uuid")}
        except CellRegistrationError as error:
            uow.rollback()
            if response is not None:
                try:
                    await self.gateway.kill_channel(
                        response.get("uuid") or call.origination_uuid, "NORMAL_CLEARING"
                    )
                except Exception as kill_error:
                    logger.warning(
                        "Failed to stop originated Call after Cell fencing loss call_id=%s error=%s",
                        call_id, type(kill_error).__name__,
                    )
            uow.close()
            if response is None:
                failure_uow = self.uow_factory()
                try:
                    FinalizeCallUseCase(failure_uow, self.clock).execute(
                        call_id, "failed", "ADAPTER_CELL_LOST", "failed",
                        failure_code="ADAPTER_CELL_LOST",
                        termination_reason="CELL_REGISTRATION_LOST_BEFORE_ORIGINATE",
                    )
                finally:
                    failure_uow.close()
                raise RobotConfigError("CALL_NOT_OWNER", "Adapter Cell ownership was lost") from error
            checking_uow = self.uow_factory()
            return self._checking(checking_uow, call_id)
        except RobotConfigError as error:
            uow.rollback()
            if error.code == "CALL_CELL_MISMATCH":
                raise
            uow.close()
            checking_uow = self.uow_factory()
            return self._checking(checking_uow, call_id)
        except Exception:
            uow.rollback()
            uow.close()
            checking_uow = self.uow_factory()
            return self._checking(checking_uow, call_id)
        finally:
            if not uow.session.is_active:
                uow.rollback()
            uow.close()

    def recover_unacknowledged(self):
        uow = self.uow_factory()
        try:
            recovered = []
            for call in uow.dispatch.list_unacknowledged(
                self.cell_id, self.freeswitch_instance_id
            ):
                uow.dispatch.mark_checking(call.id, self.clock())
                recovered.append(call.id)
            uow.commit()
            return recovered
        finally:
            uow.close()
