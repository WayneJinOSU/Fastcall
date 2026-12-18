import hashlib
import json
import logging

from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.outbound_ports import CallEventRecord
from fastcall_core.domain.calls import CallStatus, DEFAULT_CELL_ID
from fastcall_core.domain.telephony_results import SUCCESS_RESULTS, map_channel_hangup
from fastcall_core.domain.route_failover import route_failover_reason, technical_failure_reason
from fastcall_adapter.application.trunk_health import (
    record_dial_technical_failure,
    record_recovery_evidence,
)


logger = logging.getLogger(__name__)


class FreeSwitchEventService:
    def __init__(self, uow, clock=utcnow, cell_registration=None):
        self.uow = uow
        self.clock = clock
        self.cell_registration = cell_registration

    def handle(
        self, *, instance_id, stream_epoch, event_type, event_sequence,
        channel_uuid, origination_uuid, fastcall_call_id,
        occurred_at, raw_hangup_cause=None, raw_sip_status=None,
        source_timestamp=None, owner_boot_id=None, owner_epoch=None,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
    ):
        stable_parts = [
            instance_id, stream_epoch, channel_uuid, event_type,
            str(event_sequence) if event_sequence is not None else "",
            source_timestamp or "",
        ]
        event_id = "freeswitch:" + ":".join(stable_parts)
        payload = {
            "instance_id": instance_id,
            "stream_epoch": stream_epoch,
            "event_type": event_type,
            "channel_uuid": channel_uuid,
            "origination_uuid": origination_uuid,
            "call_id": fastcall_call_id,
            "event_sequence": event_sequence,
            "raw_hangup_cause": raw_hangup_cause,
            "raw_sip_status": raw_sip_status,
            "source_timestamp": source_timestamp,
            "occurred_at": occurred_at.isoformat() + "Z",
        }
        canonical_payload = dict(payload)
        canonical_payload.pop("occurred_at")
        canonical_json = json.dumps(
            canonical_payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        if event_sequence is None:
            event_id = "freeswitch:hash:" + hashlib.sha256(canonical_json).hexdigest()
        digest = hashlib.sha256(canonical_json).hexdigest()
        now = self.clock()
        event_row_id = None
        try:
            call_id = self.uow.telephony.resolve_call(
                channel_uuid, origination_uuid, fastcall_call_id
            )
            call = self.uow.calls.get(call_id)
            owner_boot_id = owner_boot_id or call.adapter_boot_id
            owner_epoch = (
                owner_epoch if owner_epoch is not None else call.adapter_owner_epoch
            )
            can_apply = self._can_apply(
                call, owner_boot_id, owner_epoch, cell_id, freeswitch_instance_id,
                instance_id,
            )
            inserted = self.uow.call_events.enqueue(CallEventRecord(
                id=new_id("evt"), source="freeswitch", event_id=event_id,
                event_type=event_type, task_id=call.task_id, contact_id=call.contact_id,
                call_id=call_id, occurred_at=occurred_at, received_at=now,
                payload_json=payload, payload_hash=digest, process_status="observed",
                process_owner=None, process_lease_until=None, process_attempts=0,
                next_process_at=None, processed_at=None, last_error=None,
            ))
            self.uow.commit()
            event = self.uow.telephony.get_call_event("freeswitch", event_id)
            event_row_id = event.id
            if event.process_status == "processed":
                self.uow.commit()
                return {"event_id": event_id, "ack": "duplicate"}
            if event.process_status == "dead":
                self.uow.commit()
                return {"event_id": event_id, "ack": "dead"}
            if not can_apply:
                self.uow.commit()
                return {"event_id": event_id, "ack": "observed"}
            if call.status in (
                CallStatus.SUCCEEDED.value, CallStatus.FAILED.value, CallStatus.CANCELLED.value
            ):
                self._mark_processed(event_row_id, owner_boot_id, owner_epoch, now)
                self.uow.commit()
                return {"event_id": event_id, "ack": "terminal_duplicate"}
            if call.trunk_id is not None:
                self.uow.telephony.lock_routed(call_id)
            call = self.uow.telephony.apply_channel_event(
                call_id, channel_uuid, event_type, raw_hangup_cause, now, raw_sip_status,
                expected_adapter_boot_id=owner_boot_id if owner_epoch else None,
                expected_owner_epoch=owner_epoch,
            )
            raw_hangup_cause = call.raw_hangup_cause
            raw_sip_status = call.raw_sip_status
            if event_type == "CHANNEL_HANGUP_COMPLETE":
                self._mark_processed(event_row_id, owner_boot_id, owner_epoch, now)
                self.uow.commit()
                return {"event_id": event_id, "ack": "processed", "call_id": call_id}
            contact = self.uow.contacts.get(call.contact_id)
            task = self.uow.tasks.get(call.task_id)
            technical_reason = (
                technical_failure_reason(raw_hangup_cause, raw_sip_status)
                if event_type == "CHANNEL_DESTROY"
                else None
            )
            failover_reason = (
                route_failover_reason(call, raw_hangup_cause, raw_sip_status)
                if technical_reason is not None and task.status == "running"
                else None
            )
            if technical_reason:
                record_dial_technical_failure(
                    self.uow, call, technical_reason, now
                )
            else:
                record_recovery_evidence(
                    self.uow, call, event_type, raw_sip_status, now
                )
            if event_type == "CHANNEL_DESTROY":
                pending_failure = (
                    call.failure_code
                    if call.termination_reason in (
                        "AGENT_SESSION_FAILED", "ADAPTER_MEDIA_FAILED"
                    ) else None
                )
                result_code = pending_failure or map_channel_hangup(
                    raw_hangup_cause,
                    answered=call.answered_at is not None,
                    ready=call.session_ready_at is not None,
                )
                target = "succeeded" if result_code in SUCCESS_RESULTS else "failed"
                contact_target = (
                    "pending_failover" if failover_reason
                    else "succeeded" if target == "succeeded" else "failed"
                )
                self._mark_processed(event_row_id, owner_boot_id, owner_epoch, now)
                FinalizeCallUseCase(self.uow, self.clock).execute(
                    call_id, target, result_code, contact_target,
                    raw_hangup_cause=raw_hangup_cause,
                    raw_sip_status=raw_sip_status,
                    failure_code=pending_failure,
                    failover_reason=failover_reason,
                    termination_reason="CHANNEL_HANGUP",
                    allow_retry=(
                        failover_reason is None
                        and call.status != CallStatus.UNKNOWN.value
                        and contact.status != "unknown"
                    ),
                )
            else:
                if event_type == "CHANNEL_ANSWER":
                    self.uow.commit()
                    return {
                        "event_id": event_id, "ack": "awaiting_media", "call_id": call_id
                    }
                self._mark_processed(event_row_id, owner_boot_id, owner_epoch, now)
                self.uow.commit()
            return {"event_id": event_id, "ack": "processed", "call_id": call_id}
        except Exception as error:
            self.uow.rollback()
            if event_row_id is not None:
                try:
                    self.uow.telephony.mark_event_retry(event_row_id, error, self.clock())
                    self.uow.commit()
                except Exception:
                    self.uow.rollback()
            raise

    def _can_apply(
        self, call, owner_boot_id, owner_epoch, cell_id, freeswitch_instance_id,
        event_instance_id,
    ):
        if self.cell_registration is not None and not self.uow.cells.is_current(
            self.cell_registration.cell_id,
            self.cell_registration.adapter_boot_id,
            self.cell_registration.registration_epoch,
            self.cell_registration.freeswitch_instance_id,
        ):
            return False
        if (call.cell_id or DEFAULT_CELL_ID) != cell_id:
            return False
        expected_instance_id = call.freeswitch_instance_id or freeswitch_instance_id
        if expected_instance_id is not None and event_instance_id != expected_instance_id:
            return False
        if (
            owner_boot_id != call.adapter_boot_id
            or owner_epoch != call.adapter_owner_epoch
        ):
            return False
        if call.adapter_owner_epoch == 0:
            return True
        return self.uow.ownership.is_owner(
            call.id, owner_boot_id, owner_epoch, cell_id, freeswitch_instance_id
        )

    def _mark_processed(self, event_row_id, owner_boot_id, owner_epoch, now):
        process_owner = (
            f"{owner_boot_id}:{owner_epoch}" if owner_boot_id and owner_epoch else None
        )
        self.uow.telephony.mark_event_processed(event_row_id, process_owner, now)


class FreeSwitchEventPump:
    def __init__(
        self, uow_factory, adapter_boot_id, clock=utcnow, on_processed=None,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None, cell_registration=None,
    ):
        self.uow_factory = uow_factory
        self.adapter_boot_id = adapter_boot_id
        self.clock = clock
        self.on_processed = on_processed
        self.cell_id = cell_id
        self.freeswitch_instance_id = freeswitch_instance_id
        self.cell_registration = cell_registration

    async def run_once(self):
        uow = self.uow_factory()
        try:
            events = uow.telephony.list_observed_for_owner(
                self.adapter_boot_id, self.clock(), self.cell_id, self.freeswitch_instance_id
            )
        finally:
            uow.close()
        events.sort(key=lambda item: (
            item[0].payload_json.get("source_timestamp") or "",
            item[0].payload_json.get("event_sequence")
            if item[0].payload_json.get("event_sequence") is not None else -1,
            item[0].event_id,
        ))
        processed = []
        for event, owner_epoch in events:
            payload = event.payload_json
            event_uow = self.uow_factory()
            try:
                result = FreeSwitchEventService(
                    event_uow, self.clock, cell_registration=self.cell_registration
                ).handle(
                    instance_id=payload["instance_id"],
                    stream_epoch=payload["stream_epoch"],
                    event_type=event.event_type,
                    event_sequence=payload["event_sequence"],
                    channel_uuid=payload["channel_uuid"],
                    origination_uuid=payload["origination_uuid"],
                    fastcall_call_id=payload["call_id"],
                    occurred_at=event.occurred_at,
                    raw_hangup_cause=payload["raw_hangup_cause"],
                    raw_sip_status=payload["raw_sip_status"],
                    source_timestamp=payload["source_timestamp"],
                    owner_boot_id=self.adapter_boot_id,
                    owner_epoch=owner_epoch,
                    cell_id=self.cell_id,
                    freeswitch_instance_id=self.freeswitch_instance_id,
                )
                if result["ack"] in {"processed", "awaiting_media", "terminal_duplicate"}:
                    if self.on_processed is not None:
                        await self.on_processed(event, result)
                    processed.append(event.id)
            except Exception as error:
                logger.warning(
                    "FreeSWITCH observed event application failed event_id=%s error=%s",
                    event.event_id, type(error).__name__,
                )
            finally:
                event_uow.close()
        return processed
