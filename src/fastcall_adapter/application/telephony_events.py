import hashlib
import json

from fastcall_core.application.call_results import FinalizeCallUseCase
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.outbound_ports import CallEventRecord
from fastcall_core.domain.calls import CallStatus
from fastcall_core.domain.telephony_results import SUCCESS_RESULTS, map_channel_hangup
from fastcall_core.domain.route_failover import route_failover_reason, technical_failure_reason
from fastcall_adapter.application.trunk_health import (
    record_dial_technical_failure,
    record_recovery_evidence,
)


class FreeSwitchEventService:
    def __init__(self, uow, clock=utcnow):
        self.uow = uow
        self.clock = clock

    def handle(
        self, *, instance_id, stream_epoch, event_type, event_sequence,
        channel_uuid, origination_uuid, fastcall_call_id,
        occurred_at, raw_hangup_cause=None, raw_sip_status=None,
    ):
        stable_parts = [
            instance_id, stream_epoch, channel_uuid, event_type,
            str(event_sequence) if event_sequence is not None else "",
        ]
        event_id = "freeswitch:" + ":".join(stable_parts)
        payload = {
            "event_type": event_type,
            "channel_uuid": channel_uuid,
            "origination_uuid": origination_uuid,
            "call_id": fastcall_call_id,
            "event_sequence": event_sequence,
            "raw_hangup_cause": raw_hangup_cause,
            "raw_sip_status": raw_sip_status,
            "occurred_at": occurred_at.isoformat() + "Z",
        }
        if event_sequence is None:
            event_id = "freeswitch:hash:" + hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        now = self.clock()
        try:
            call_id = self.uow.telephony.resolve_call(
                channel_uuid, origination_uuid, fastcall_call_id
            )
            call = self.uow.calls.get(call_id)
            inserted = self.uow.call_events.enqueue(CallEventRecord(
                id=new_id("evt"), source="freeswitch", event_id=event_id,
                event_type=event_type, task_id=call.task_id, contact_id=call.contact_id,
                call_id=call_id, occurred_at=occurred_at, received_at=now,
                payload_json=payload, payload_hash=digest, process_status="processed",
                process_owner=None, process_lease_until=None, process_attempts=1,
                next_process_at=None, processed_at=now, last_error=None,
            ))
            if not inserted:
                self.uow.commit()
                return {"event_id": event_id, "ack": "duplicate"}
            if call.status in (
                CallStatus.SUCCEEDED.value, CallStatus.FAILED.value, CallStatus.CANCELLED.value
            ):
                self.uow.commit()
                return {"event_id": event_id, "ack": "terminal_duplicate"}
            if call.trunk_id is not None:
                self.uow.telephony.lock_routed(call_id)
            call = self.uow.telephony.apply_channel_event(
                call_id, channel_uuid, event_type, raw_hangup_cause, now, raw_sip_status
            )
            contact = self.uow.contacts.get(call.contact_id)
            task = self.uow.tasks.get(call.task_id)
            technical_reason = (
                technical_failure_reason(raw_hangup_cause, raw_sip_status)
                if event_type in ("CHANNEL_DESTROY", "CHANNEL_HANGUP_COMPLETE")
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
            if event_type in ("CHANNEL_DESTROY", "CHANNEL_HANGUP_COMPLETE"):
                pending_failure = (
                    call.failure_code
                    if call.termination_reason in (
                        "AGENT_SESSION_FAILED", "ADAPTER_MEDIA_FAILED"
                    ) else None
                )
                if pending_failure and event_type == "CHANNEL_HANGUP_COMPLETE":
                    self.uow.commit()
                    return {"event_id": event_id, "ack": "processed", "call_id": call_id}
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
                self.uow.commit()
            return {"event_id": event_id, "ack": "processed", "call_id": call_id}
        except Exception:
            self.uow.rollback()
            raise
