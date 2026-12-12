import datetime

from fastcall_core.domain.calls import CallStatus, validate_call_transition, DEFAULT_CELL_ID
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel
from fastcall_adapter.infrastructure.ownership_repository import SqlAlchemyOwnershipRepository
from fastcall_core.infrastructure.outbound_repositories import _compare_and_set
from fastcall_core.infrastructure.session_repository import SqlAlchemyAgentSessionRepository
from sqlalchemy import func, or_, select


class SqlAlchemyTelephonyRepository:
    def __init__(self, session):
        self.session = session
        self.aggregate = SqlAlchemyAgentSessionRepository(session)

    def resolve_call(self, channel_uuid, origination_uuid, fastcall_call_id):
        conditions = []
        if origination_uuid:
            conditions.append(OutboundCallModel.origination_uuid == origination_uuid)
        if channel_uuid:
            conditions.append(OutboundCallModel.freeswitch_uuid == channel_uuid)
        if not conditions:
            raise RobotConfigError("CHANNEL_NOT_ASSOCIATED", "No channel identifier was supplied")
        model = self.session.execute(
            select(OutboundCallModel).where(conditions[0])
        ).scalar_one_or_none()
        if model is None and len(conditions) > 1:
            model = self.session.execute(
                select(OutboundCallModel).where(conditions[1])
            ).scalar_one_or_none()
        if model is None:
            raise RobotConfigError("CHANNEL_NOT_ASSOCIATED", "Channel does not match a Fast-Call Call")
        if fastcall_call_id != model.id:
            raise RobotConfigError("CHANNEL_CALL_MISMATCH", "Channel fastcall_call_id does not match")
        if model.origination_uuid != origination_uuid:
            raise RobotConfigError("CHANNEL_CALL_MISMATCH", "Channel origination UUID does not match")
        if model.freeswitch_uuid and channel_uuid and model.freeswitch_uuid != channel_uuid:
            raise RobotConfigError("CHANNEL_UUID_CONFLICT", "Channel UUID changed during the Call")
        return model.id

    def lock_routed(self, call_id, accepting=None, registration=None):
        return self.aggregate.lock_routed(
            call_id, accepting=accepting, registration=registration
        )

    def restore_active(self, call_id, expected_state_version, now):
        task, contact, call = self.aggregate._lock_aggregate(call_id)
        if call.state_version != expected_state_version:
            raise RobotConfigError("STATE_VERSION_CONFLICT", "Call state version does not match")
        if call.status != CallStatus.CHECKING.value or contact.status != "calling":
            raise RobotConfigError("CALL_NOT_RESTORABLE", "Only a checking Call can be restored")
        if call.answered_at is None or not call.freeswitch_uuid:
            raise RobotConfigError("CALL_NOT_RESTORABLE", "An answered active channel is required")
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            expected_state_version,
            {"status": CallStatus.TALKING.value if call.session_ready_at else CallStatus.ANSWERED.value},
            (OutboundCallModel.status == CallStatus.CHECKING.value,),
        )
        self.session.flush()
        return self.aggregate.calls.get(call_id)

    def apply_channel_event(
        self, call_id, channel_uuid, event_type, raw_cause, now, raw_sip_status=None,
        expected_adapter_boot_id=None, expected_owner_epoch=None,
    ):
        task, contact, call = self.aggregate._lock_aggregate(call_id, allow_terminal_task=True)
        if call.freeswitch_uuid and call.freeswitch_uuid != channel_uuid:
            raise RobotConfigError("CHANNEL_UUID_CONFLICT", "Channel UUID changed during the Call")
        values = {"freeswitch_uuid": channel_uuid}
        target = None
        if event_type in ("CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA") and call.status == CallStatus.DIALING.value:
            target = CallStatus.RINGING
            values["ringing_at"] = now
        elif event_type == "CHANNEL_ANSWER":
            if call.session_ready_at is not None:
                target = CallStatus.TALKING
            elif call.status in (
                CallStatus.DIALING.value, CallStatus.RINGING.value, CallStatus.CHECKING.value
            ):
                target = CallStatus.ANSWERED
            values["answered_at"] = call.answered_at or now
        elif event_type in ("CHANNEL_DESTROY", "CHANNEL_HANGUP_COMPLETE"):
            if raw_cause and raw_cause.strip() and not (call.raw_hangup_cause or "").strip():
                values["raw_hangup_cause"] = raw_cause
            if raw_sip_status and raw_sip_status.strip() and not (call.raw_sip_status or "").strip():
                values["raw_sip_status"] = raw_sip_status
        if target is not None and target != call.status:
            values["status"] = validate_call_transition(call.status, target).value
        if event_type in ("CHANNEL_CREATE", "CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA", "CHANNEL_ANSWER") and call.dial_phase in ("originating", "dial_requested"):
            values["dial_phase"] = "acknowledged"
            values["dial_acknowledged_at"] = now
        conditions = [OutboundCallModel.status == call.status]
        if expected_adapter_boot_id is not None and expected_owner_epoch:
            conditions.extend([
                OutboundCallModel.adapter_boot_id == expected_adapter_boot_id,
                OutboundCallModel.adapter_owner_epoch == expected_owner_epoch,
                OutboundCallModel.adapter_owner_lease_until > SqlAlchemyOwnershipRepository(
                    self.session
                ).now(),
            ])
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            call.state_version,
            values,
            tuple(conditions),
        )
        self.session.flush()
        return self.aggregate.calls.get(call_id)

    def get_call_event(self, source, event_id):
        return self.session.execute(
            select(CallEventModel).where(
                CallEventModel.source == source,
                CallEventModel.event_id == event_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def mark_event_processed(self, event_row_id, process_owner, now):
        model = self.session.get(CallEventModel, event_row_id)
        model.process_status = "processed"
        model.process_owner = process_owner
        model.processed_at = now
        model.next_process_at = None
        model.last_error = None
        self.session.flush()

    def mark_event_retry(self, event_row_id, error, now, max_attempts=10):
        model = self.session.get(CallEventModel, event_row_id)
        model.process_attempts += 1
        model.process_owner = None
        model.last_error = type(error).__name__[:1024]
        model.process_status = "dead" if model.process_attempts >= max_attempts else "observed"
        model.next_process_at = (
            None if model.process_status == "dead"
            else now + datetime.timedelta(seconds=min(300, 2 ** model.process_attempts))
        )
        self.session.flush()

    def list_observed_for_owner(
        self, adapter_boot_id, now, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None
    ):
        ownership = SqlAlchemyOwnershipRepository(self.session)
        statement = select(CallEventModel, OutboundCallModel.adapter_owner_epoch).join(
            OutboundCallModel, OutboundCallModel.id == CallEventModel.call_id
        ).where(
            CallEventModel.source == "freeswitch",
            CallEventModel.process_status == "observed",
            OutboundCallModel.adapter_boot_id == adapter_boot_id,
            OutboundCallModel.adapter_owner_lease_until > ownership.now(),
            func.coalesce(OutboundCallModel.cell_id, DEFAULT_CELL_ID) == cell_id,
            or_(
                CallEventModel.next_process_at.is_(None),
                CallEventModel.next_process_at <= now,
            ),
        )
        if freeswitch_instance_id is not None:
            statement = statement.where(or_(
                OutboundCallModel.freeswitch_instance_id == freeswitch_instance_id,
                OutboundCallModel.freeswitch_instance_id.is_(None),
            ))
        rows = self.session.execute(statement).all()
        return [(event, owner_epoch) for event, owner_epoch in rows]
