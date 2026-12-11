from sqlalchemy import select

from fastcall_core.domain.calls import CallStatus, SessionState, validate_call_transition, DEFAULT_CELL_ID
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.outbound_tasks import TaskStatus
from fastcall_core.infrastructure.outbound_orm import (
    OutboundCallModel,
)
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall_core.infrastructure.routing_orm import (
    AdapterCellModel, SipTrunkHealthModel, SipTrunkModel, TenantTrunkGrantModel,
)
from fastcall_core.infrastructure.outbound_repositories import (
    SqlAlchemyCallEventRepository,
    SqlAlchemyOutboundCallRepository,
    SqlAlchemyOutboundTaskRepository,
    SqlAlchemyTaskContactRepository,
    _compare_and_set,
)


class SqlAlchemyAgentSessionRepository:
    def __init__(self, session):
        self.session = session
        self.calls = SqlAlchemyOutboundCallRepository(session)
        self.tasks = SqlAlchemyOutboundTaskRepository(session)
        self.contacts = SqlAlchemyTaskContactRepository(session)
        self.events = SqlAlchemyCallEventRepository(session)

    def _lock_aggregate(
        self, call_id, allow_terminal_task=False, allow_pending_failover=False
    ):
        existing = self.calls.get(call_id)
        if existing is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        task = self.tasks.get_for_update(existing.task_id)
        contact = self.contacts.get_for_update(existing.contact_id)
        call = self.calls.get_for_update(call_id)
        if task is None or contact is None or call is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        if contact.active_call_id != call_id and not (
            allow_pending_failover
            and contact.active_call_id is None
            and contact.pending_failover_from_call_id == call_id
        ):
            raise RobotConfigError("ACTIVE_CALL_MISMATCH", "Contact active_call_id does not match")
        if not allow_terminal_task and task.status in (
            TaskStatus.CANCELLED.value, TaskStatus.COMPLETED.value
        ):
            raise RobotConfigError("OUTBOUND_TASK_TERMINAL", "Task is already terminal")
        return task, contact, call

    def lock_routed(self, call_id, accepting=None, registration=None):
        existing = self.calls.get(call_id)
        if existing is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        task = self.tasks.get_for_update(existing.task_id)
        contact = self.contacts.get_for_update(existing.contact_id)
        cell_id = getattr(existing, "cell_id", None) or DEFAULT_CELL_ID
        cell = self.session.execute(
            select(AdapterCellModel).where(AdapterCellModel.id == cell_id)
            .with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if registration is not None and (
            cell is None
            or (
                cell.id,
                cell.adapter_boot_id,
                cell.registration_epoch,
                cell.freeswitch_instance_id,
            ) != registration
        ):
            raise RobotConfigError("CALL_NOT_OWNER", "Adapter Cell registration is stale")
        if accepting is not None and (
            cell is None
            or cell.admin_status != "enabled"
            or cell.lifecycle_drain_epoch is not None
            or (
                cell.id,
                cell.adapter_boot_id,
                cell.registration_epoch,
                cell.freeswitch_instance_id,
            ) != accepting
        ):
            raise RobotConfigError(
                "CELL_NOT_ACCEPTING", "Adapter Cell is draining, disabled, or stale"
            )
        self.session.execute(
            select(TenantModel).where(
                TenantModel.id == existing.tenant_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        trunk = self.session.execute(
            select(SipTrunkModel).where(
                SipTrunkModel.id == existing.trunk_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        grant = self.session.execute(
            select(TenantTrunkGrantModel).where(
                TenantTrunkGrantModel.trunk_id == existing.trunk_id,
                TenantTrunkGrantModel.tenant_id == existing.tenant_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        health = self.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.cell_id == cell_id,
                SipTrunkHealthModel.trunk_id == existing.trunk_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        call = self.calls.get_for_update(call_id)
        return task, contact, call, trunk, grant, health

    def _validate_claimable(self, call):
        if call.status != CallStatus.ANSWERED.value:
            raise RobotConfigError("SESSION_NOT_CLAIMABLE", "Call is not available for Agent Session")
        if call.session_ready_at is not None or call.session_state == SessionState.FAILED.value:
            raise RobotConfigError("SESSION_NOT_CLAIMABLE", "Session is ready or failed")
        if self.events.has_event(call.id, "session.failed"):
            raise RobotConfigError("SESSION_FAILED", "A session.failed event has already been recorded")

    def claim(self, call_id):
        task, contact, call = self._lock_aggregate(call_id)
        self._validate_claimable(call)
        if call.claim_generation:
            raise RobotConfigError("SESSION_ALREADY_CLAIMED", "Call already has an Agent Session")
        generation = 1
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call.id,
            call.state_version,
            {"claim_generation": generation, "session_state": SessionState.CLAIMED.value},
            (
                OutboundCallModel.session_ready_at.is_(None),
                OutboundCallModel.session_state != SessionState.FAILED.value,
            ),
        )
        self.session.flush()
        return self.calls.get(call_id)

    def mark_failure_pending(self, call_id, generation, result_code, message, termination_reason):
        task, contact, call = self._lock_aggregate(call_id)
        if generation != call.claim_generation:
            raise RobotConfigError("STALE_CLAIM_GENERATION", "Claim generation is not current")
        if call.status not in (CallStatus.ANSWERED.value, CallStatus.TALKING.value):
            raise RobotConfigError("SESSION_NOT_CLAIMABLE", "Call is not active")
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call.id,
            call.state_version,
            {
                "failure_code": result_code,
                "failure_message": message,
                "termination_reason": termination_reason,
            },
            (
                OutboundCallModel.claim_generation == generation,
                OutboundCallModel.status == call.status,
            ),
        )
        self.session.flush()

    def attach(self, call_id, generation, config_hash):
        task, contact, call = self._lock_aggregate(call_id)
        if call.config_hash != config_hash:
            raise RobotConfigError("CONFIG_HASH_MISMATCH", "Agent configuration hash does not match")
        if call.claim_generation != generation:
            raise RobotConfigError("STALE_CLAIM_GENERATION", "Claim generation is not current")
        if call.session_ready_at is not None:
            raise RobotConfigError("SESSION_ALREADY_READY", "Session is already ready")
        if call.session_state == SessionState.ATTACHED.value:
            return call
        if call.session_state != SessionState.CLAIMED.value:
            raise RobotConfigError("SESSION_NOT_CLAIMED", "Session has not been claimed")
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            call.state_version,
            {"session_state": SessionState.ATTACHED.value},
            (
                OutboundCallModel.claim_generation == generation,
                OutboundCallModel.session_state == SessionState.CLAIMED.value,
                OutboundCallModel.session_ready_at.is_(None),
            ),
        )
        self.session.flush()
        return self.calls.get(call_id)

    def ready(self, call_id, generation, config_hash, now):
        task, contact, call = self._lock_aggregate(call_id)
        if call.config_hash != config_hash:
            raise RobotConfigError("CONFIG_HASH_MISMATCH", "Agent configuration hash does not match")
        if call.claim_generation != generation:
            raise RobotConfigError("STALE_CLAIM_GENERATION", "Claim generation is not current")
        if call.session_ready_at is not None:
            return call
        if call.session_state != SessionState.ATTACHED.value:
            raise RobotConfigError("SESSION_NOT_ATTACHED", "Session is not attached")
        values = {"session_ready_at": now, "conversation_started_at": now}
        if call.status == CallStatus.ANSWERED.value:
            values["status"] = validate_call_transition(call.status, CallStatus.TALKING).value
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            call.state_version,
            values,
            (
                OutboundCallModel.claim_generation == generation,
                OutboundCallModel.session_state == SessionState.ATTACHED.value,
                OutboundCallModel.session_ready_at.is_(None),
            ),
        )
        self.session.flush()
        return self.calls.get(call_id)
