import hashlib
import json
import logging


logger = logging.getLogger(__name__)

from fastcall_core.application.webhook_events import enqueue_event
from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.dto import isoformat, new_id, utcnow
from fastcall_core.application.outbound_ports import CallEventRecord, WebhookDeliveryRecord
from fastcall_core.application.views import call_view
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.calls import DEFAULT_CELL_ID
from fastcall_adapter.application.cells import CellRegistrationError


class CallCheckUseCase:
    def __init__(
        self, uow, gateway=None, clock=utcnow,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None, cell_registration=None,
    ):
        self.uow = uow
        self.gateway = gateway
        self.clock = clock
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id
        self.cell_registration = cell_registration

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

    def _lock_current_registration(self, call_id):
        if self.cell_registration is None:
            return
        self.uow.telephony.lock_routed(
            call_id,
            registration=(
                self.cell_registration.cell_id,
                self.cell_registration.adapter_boot_id,
                self.cell_registration.registration_epoch,
                self.cell_registration.freeswitch_instance_id,
            ),
        )

    async def restore_answered_channels(self):
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()
        if self.gateway is None:
            return []
        restored = []
        for call in self.uow.dispatch.list_checking(
            self.cell_id, self.freeswitch_instance_id
        ):
            try:
                if (
                    call.answered_at is not None and call.freeswitch_uuid
                    and await self.gateway.channel_exists(call.freeswitch_uuid)
                ):
                    self._lock_current_registration(call.id)
                    self.uow.telephony.restore_active(call.id, call.state_version, self.clock())
                    self.uow.commit()
                    restored.append(call.id)
                    logger.info("Restored answered channel after dispatch check call_id=%s", call.id)
            except CellRegistrationError:
                self.uow.rollback()
                raise
            except Exception as error:
                self.uow.rollback()
                logger.warning("Call restore failed call_id=%s error=%s", call.id, type(error).__name__)
        if restored:
            self.uow.commit()
        return restored

    async def expire_checks(self):
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()
        now = self.clock()
        expired = []
        for call in self.uow.dispatch.list_expired_checks(
            now, self.cell_id, self.freeswitch_instance_id
        ):
            try:
                self._lock_current_registration(call.id)
                FinalizeCallUseCase(self.uow, self.clock).execute(
                    call.id, "unknown", "CALL_CHECK_TIMEOUT", "unknown",
                    failure_code="CALL_CHECK_TIMEOUT", termination_reason="CHECK_DEADLINE_EXCEEDED",
                )
                expired.append(call.id)
                logger.error(
                    "Call check timed out; manual review required call_id=%s",
                    call.id,
                )
            except CellRegistrationError:
                self.uow.rollback()
                raise
            except Exception as error:
                self.uow.rollback()
                logger.warning("Call check failed call_id=%s error=%s", call.id, type(error).__name__)
        return expired

    async def review(self, call_id, request, actor):
        if self.cell_registration is not None:
            await self.cell_registration.assert_current()
        now = self.clock()
        call = self.uow.calls.get(call_id)
        if call is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        self._validate_call_cell(call)
        if call.status not in ("checking", "unknown"):
            raise RobotConfigError("CALL_NOT_REVIEWABLE", "Only checking or unknown Calls can be reviewed")
        if self.gateway is None:
            raise RobotConfigError(
                "CALL_REVIEW_UNAVAILABLE", "FreeSWITCH gateway is required for safe review"
            )
        if request["expected_state_version"] != call.state_version:
            raise RobotConfigError("STATE_VERSION_CONFLICT", "Call state version does not match")
        if self.gateway and call.freeswitch_uuid:
            if self.cell_registration is not None:
                await self.cell_registration.assert_current()
            active = await self.gateway.channel_exists(call.freeswitch_uuid)
            if active and request["resolution"] != "restore_active":
                if not request.get("force_release"):
                    raise RobotConfigError("CHANNEL_STILL_ACTIVE", "Active channel requires force_release")
                if self.cell_registration is not None:
                    await self.cell_registration.assert_current()
                await self.gateway.kill_channel(call.freeswitch_uuid, "NORMAL_CLEARING")
                raise RobotConfigError(
                    "CHANNEL_STILL_ACTIVE", "Channel hangup was requested; review after its terminal event"
                )
        if request["resolution"] == "restore_active":
            if call.status != "checking" or not await self.gateway.channel_exists(call.freeswitch_uuid):
                raise RobotConfigError("CALL_NOT_RESTORABLE", "No active channel can be restored")
            self._lock_current_registration(call_id)
            call = self.uow.telephony.restore_active(
                call_id, request["expected_state_version"], now
            )
            self.uow.commit()
            return call_view(call)
        if request["resolution"] not in ("succeeded", "failed"):
            raise RobotConfigError("INVALID_REVIEW_RESOLUTION", "Unknown review resolution")
        if not request.get("result_code"):
            raise RobotConfigError("INVALID_REVIEW_RESOLUTION", "result_code is required")
        previous_result = call.result_code
        self._lock_current_registration(call_id)
        result = FinalizeCallUseCase(self.uow, self.clock).execute(
            call_id, request["resolution"], request["result_code"], request["resolution"],
            expected_state_version=request["expected_state_version"],
            reviewed_by=actor, review_evidence_ref=request["evidence_ref"],
            review_note=request["note"], termination_reason="MANUAL_REVIEW",
            commit=False, revision_event=False,
        )
        review_payload = {
            "call_id": call_id, "resolution": request["resolution"],
            "result_code": request["result_code"], "evidence_type": request["evidence_type"],
            "evidence_ref": request["evidence_ref"], "note": request["note"],
            "reviewed_by": actor, "reviewed_at": isoformat(now),
        }
        self.uow.call_events.enqueue(CallEventRecord(
            id=new_id("evt"), source="admin",
            event_id=f"review:{call_id}:{request['expected_state_version']}",
            event_type="call.reviewed", task_id=result["task"].id,
            contact_id=result["contact"].id, call_id=call_id, occurred_at=now,
            received_at=now, payload_json=review_payload,
            payload_hash=hashlib.sha256(json.dumps(
                review_payload, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest(),
            process_status="processed", process_owner=None, process_lease_until=None,
            process_attempts=1, next_process_at=None, processed_at=now, last_error=None,
        ))
        contact = result["contact"]
        task = result["task"]
        if (
            self.uow.result_changed_enabled()
            and not result["contact_first_terminal"]
        ):
            history = self.uow.results.call_history(contact.id)
            payload = {
                "task_id": task.id, "customer_task_id": task.customer_task_id,
                "contact_id": contact.id, "customer_contact_id": contact.customer_contact_id,
                "status": contact.status, "result_code": contact.final_result_code,
                "previous_result_code": previous_result, "result_revision": contact.result_revision,
                **history, "call_id": call_id, "reason": request["note"],
                "evidence_ref": request["evidence_ref"], "changed_at": isoformat(now),
            }
            enqueue_event(
                self.uow, task, event_type="contact.result_changed",
                event_id=f"contact.result_changed:{contact.id}:{contact.result_revision}",
                aggregate_type="contact", aggregate_id=contact.id,
                aggregate_revision=contact.result_revision,
                contact_id=contact.id, call_id=call_id, payload=payload, now=now,
            )
        self.uow.commit()
        return call_view(result["call"])
