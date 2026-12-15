from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select, update

import datetime

from fastcall_core.application.dto import MIN_STORED_DATETIME
from fastcall_core.domain.calling_windows import is_within_calling_window
from fastcall_core.domain.calls import (
    ACTIVE_CALL_STATUSES, CallStatus, DialPhase, SessionState, DEFAULT_CELL_ID,
)
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.outbound_tasks import (
    ContactStatus,
    TERMINAL_CONTACT_STATUSES,
    TaskStatus,
)
from fastcall_core.infrastructure.orm import RobotAppModel
from fastcall_core.infrastructure.routing_orm import AdapterCellModel
from fastcall_core.infrastructure.outbound_orm import (
    OutboundCallModel,
    OutboundTaskModel,
    TaskContactModel,
)
from fastcall_core.infrastructure.outbound_repositories import (
    SqlAlchemyCallBlacklistRepository,
    SqlAlchemyOutboundCallRepository,
    SqlAlchemyOutboundTaskRepository,
    SqlAlchemySchedulerStateRepository,
    SqlAlchemyTaskContactRepository,
    _compare_and_set,
    _to_record,
)
from fastcall_core.application.outbound_ports import (
    OutboundCallRecord,
    OutboundTaskRecord,
    TaskContactRecord,
)
from fastcall.infrastructure.routing_repository import SqlAlchemyRoutingRepository


@dataclass(frozen=True)
class ReservationResult:
    call: OutboundCallRecord | None
    reason: str


class SqlAlchemySchedulerRepository:
    def __init__(self, session):
        self.session = session
        self.tasks = SqlAlchemyOutboundTaskRepository(session)
        self.contacts = SqlAlchemySchedulingContactRepository(session)
        self.calls = SqlAlchemySchedulingCallRepository(session)
        self.routing = SqlAlchemyRoutingRepository(session)

    def promote_scheduled_tasks(self, now):
        models = self.session.execute(
            select(OutboundTaskModel).where(
                OutboundTaskModel.status == TaskStatus.SCHEDULED.value,
                or_(OutboundTaskModel.scheduled_start_at.is_(None), OutboundTaskModel.scheduled_start_at <= now),
            ).order_by(OutboundTaskModel.id).limit(200)
        ).scalars().all()
        promoted = []
        for model in models:
            self.tasks.transition_status(model.id, TaskStatus.RUNNING.value, model.state_version, now)
            promoted.append(model.id)
        return promoted

    def list_running_tasks(self, after=None, limit=200):
        dispatched_at = func.coalesce(
            OutboundTaskModel.last_dispatched_at, MIN_STORED_DATETIME
        )
        statement = select(OutboundTaskModel).where(
            OutboundTaskModel.status == TaskStatus.RUNNING.value
        )
        if after is not None:
            after_dispatched_at, after_created_at, after_id = after
            statement = statement.where(or_(
                dispatched_at > after_dispatched_at,
                and_(
                    dispatched_at == after_dispatched_at,
                    OutboundTaskModel.created_at > after_created_at,
                ),
                and_(
                    dispatched_at == after_dispatched_at,
                    OutboundTaskModel.created_at == after_created_at,
                    OutboundTaskModel.id > after_id,
                ),
            ))
        models = self.session.execute(
            statement.order_by(
                dispatched_at, OutboundTaskModel.created_at, OutboundTaskModel.id
            ).limit(limit)
        ).scalars().all()
        return [_to_record(OutboundTaskRecord, model) for model in models]

    def list_completable_tasks(self):
        nonterminal = select(TaskContactModel.id).where(
            TaskContactModel.task_id == OutboundTaskModel.id,
            TaskContactModel.status.not_in([status.value for status in TERMINAL_CONTACT_STATUSES]),
        )
        models = self.session.execute(
            select(OutboundTaskModel).where(
                OutboundTaskModel.status == TaskStatus.RUNNING.value,
                ~nonterminal.exists(),
            ).order_by(OutboundTaskModel.id).limit(200)
        ).scalars().all()
        return [_to_record(OutboundTaskRecord, model) for model in models]

    def list_deadline_exceeded_tasks(self, hard_stop_before):
        models = self.session.execute(
            select(OutboundTaskModel).where(
                OutboundTaskModel.status.in_([TaskStatus.RUNNING.value, TaskStatus.PAUSED.value]),
                OutboundTaskModel.scheduled_end_at.is_not(None),
                OutboundTaskModel.scheduled_end_at <= hard_stop_before,
            ).order_by(OutboundTaskModel.id).limit(200)
        ).scalars().all()
        return [_to_record(OutboundTaskRecord, model) for model in models]

    def list_stale_active_calls(
        self, now, *, pre_answer_timeout_sec, answered_timeout_sec, talking_timeout_sec, limit=50,
    ):
        pre_answer_before = now - datetime.timedelta(seconds=pre_answer_timeout_sec)
        answered_before = now - datetime.timedelta(seconds=answered_timeout_sec)
        talking_before = now - datetime.timedelta(seconds=talking_timeout_sec)
        models = self.session.execute(
            select(OutboundCallModel).where(or_(
                and_(
                    OutboundCallModel.status == CallStatus.DIALING.value,
                    func.coalesce(OutboundCallModel.dialing_at, OutboundCallModel.created_at) <= pre_answer_before,
                ),
                and_(
                    OutboundCallModel.status == CallStatus.RINGING.value,
                    func.coalesce(OutboundCallModel.ringing_at, OutboundCallModel.dialing_at, OutboundCallModel.created_at) <= pre_answer_before,
                ),
                and_(
                    OutboundCallModel.status == CallStatus.ANSWERED.value,
                    func.coalesce(OutboundCallModel.answered_at, OutboundCallModel.created_at) <= answered_before,
                ),
                and_(
                    OutboundCallModel.status == CallStatus.TALKING.value,
                    func.coalesce(OutboundCallModel.conversation_started_at, OutboundCallModel.answered_at, OutboundCallModel.created_at) <= talking_before,
                ),
            )).order_by(OutboundCallModel.created_at).limit(limit)
        ).scalars().all()
        return [_to_record(OutboundCallRecord, model) for model in models]

    def list_expired_reservations(self, now):
        models = self.session.execute(
            select(OutboundCallModel).where(
                OutboundCallModel.status == CallStatus.RESERVED.value,
                OutboundCallModel.dial_requested_at.is_(None),
                OutboundCallModel.reserved_until <= now,
            ).order_by(OutboundCallModel.created_at, OutboundCallModel.id).limit(200)
        ).scalars().all()
        return [_to_record(OutboundCallRecord, model) for model in models]

    def promote_due_retries(self, task_id, now):
        models = self.session.execute(
            select(TaskContactModel).where(
                TaskContactModel.task_id == task_id,
                TaskContactModel.status == ContactStatus.WAITING_RETRY.value,
                TaskContactModel.next_call_at <= now,
            ).order_by(TaskContactModel.next_call_at, TaskContactModel.import_seq, TaskContactModel.id).limit(200)
        ).scalars().all()
        promoted = []
        for model in models:
            contact = self.contacts.get_for_update(model.id)
            _compare_and_set(
                self.session,
                TaskContactModel,
                contact.id,
                contact.state_version,
                {"status": ContactStatus.PENDING.value, "updated_at": now},
                (TaskContactModel.status == ContactStatus.WAITING_RETRY.value,),
            )
            promoted.append(contact.id)
        self.session.flush()
        return promoted

    def reserve_dialable(
        self, contact_id, call_id, origination_uuid, now, reserved_until,
        hmac_versions,
        auto_route=False, phone=None, excluded_trunk_id=None,
        cell_stale_seconds=30, clock=None,
    ):
        state = SqlAlchemySchedulerStateRepository(self.session).initialize()
        if clock is not None:
            previous_now = now
            now = clock()
            reserved_until = now + (reserved_until - previous_now)
        if state.quota_version == 0:
            raise RobotConfigError(
                "GLOBAL_QUOTA_UNINITIALIZED", "Global dial quota is not initialized"
            )
        existing = self.contacts.get(contact_id)
        task = self.tasks.get(existing.task_id) if existing else None
        if existing is None or task is None:
            return ReservationResult(None, "not_found")
        if task.status != TaskStatus.RUNNING.value or task.health_status != "healthy":
            return ReservationResult(None, "task_not_running")
        if task.scheduled_start_at and task.scheduled_start_at > now:
            return ReservationResult(None, "outside_calling_window")
        if task.scheduled_end_at and task.scheduled_end_at <= now:
            return ReservationResult(None, "outside_calling_window")
        if not is_within_calling_window(
            now, task.timezone, task.calling_windows_json, task.excluded_dates_json
        ):
            return ReservationResult(None, "outside_calling_window")
        if state.next_dial_at and state.next_dial_at > now:
            return ReservationResult(None, "global_rate_limited")
        if (
            task.quota_mode == "task"
            and task.next_dial_at and task.next_dial_at > now
        ):
            return ReservationResult(None, "task_rate_limited")
        if self.calls.count_authorized_since(
            now - datetime.timedelta(seconds=60)
        ) >= state.calls_per_minute:
            return ReservationResult(None, "global_rate_limited")
        if self.calls.count_active() >= state.max_concurrent_calls:
            return ReservationResult(None, "global_capacity_exceeded")
        if (
            task.quota_mode == "task"
            and self.calls.count_active(task.id) >= task.max_concurrent_calls
        ):
            return ReservationResult(None, "task_capacity_exceeded")
        app = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.id == task.robot_app_id,
                RobotAppModel.organization_id == task.organization_id,
                RobotAppModel.tenant_id == task.tenant_id,
            ).with_for_update()
        ).scalar_one_or_none()
        if app is None or not app.enabled:
            return ReservationResult(None, "robot_disabled")
        if task.quota_mode == "app" and (
            app.max_concurrent_calls is None or app.calls_per_minute is None
        ):
            return ReservationResult(None, "app_quota_missing")
        if (
            app.max_concurrent_calls is not None
            and self.calls.count_active_by_app(app.id) >= app.max_concurrent_calls
        ):
            return ReservationResult(None, "app_backpressure")
        if app.next_dial_at and app.next_dial_at > now:
            return ReservationResult(None, "app_backpressure")
        if SqlAlchemyCallBlacklistRepository(self.session).is_blocked(
            hmac_versions, now, task.organization_id, task.tenant_id
        ):
            return ReservationResult(None, "call_blacklisted")
        selector = None
        failover_parent_id = existing.pending_failover_from_call_id if existing else None
        if auto_route and failover_parent_id:
            excluded_trunk_id = self.calls.get(failover_parent_id).trunk_id
        if auto_route:
            selector = lambda task, locked_contact: self.routing.select_route_for_reservation(
                task, locked_contact, phone, now, excluded_trunk_id, call_id=call_id,
                cell_stale_seconds=cell_stale_seconds,
            )
        call = self.calls.reserve(
            contact_id, call_id, origination_uuid, now, reserved_until,
            trunk_selector=selector, failover_parent_id=failover_parent_id,
            cell_stale_seconds=cell_stale_seconds,
        )
        if call is None:
            return ReservationResult(None, "no_eligible_route")
        return ReservationResult(call, "reserved")


class SqlAlchemySchedulingContactRepository(SqlAlchemyTaskContactRepository):
    def defer_until(self, contact_id, expected_state_version, next_call_at, now):
        contact = self.get_for_update(contact_id)
        if contact is None:
            raise RobotConfigError("TASK_CONTACT_NOT_FOUND", "Task contact not found")
        _compare_and_set(
            self.session,
            TaskContactModel,
            contact_id,
            expected_state_version,
            {"next_call_at": next_call_at, "updated_at": now},
            (
                TaskContactModel.status.in_([
                    ContactStatus.PENDING.value,
                    ContactStatus.PENDING_FAILOVER.value,
                ]),
                TaskContactModel.active_call_id.is_(None),
            ),
        )

    def list_due(self, task_id, now, after=None, limit=200):
        next_call_at = func.coalesce(TaskContactModel.next_call_at, MIN_STORED_DATETIME)
        statement = select(TaskContactModel).where(
            TaskContactModel.task_id == task_id,
            TaskContactModel.status.in_([
                ContactStatus.PENDING.value,
                ContactStatus.PENDING_FAILOVER.value,
            ]),
            TaskContactModel.active_call_id.is_(None),
            or_(
                TaskContactModel.next_call_at.is_(None),
                TaskContactModel.next_call_at <= now,
            ),
        )
        if after is not None:
            after_next_call_at, after_import_seq, after_id = after
            statement = statement.where(or_(
                next_call_at > after_next_call_at,
                and_(
                    next_call_at == after_next_call_at,
                    TaskContactModel.import_seq > after_import_seq,
                ),
                and_(
                    next_call_at == after_next_call_at,
                    TaskContactModel.import_seq == after_import_seq,
                    TaskContactModel.id > after_id,
                ),
            ))
        models = self.session.execute(
            statement.order_by(
                next_call_at, TaskContactModel.import_seq, TaskContactModel.id
            ).limit(limit)
        ).scalars().all()
        return [_to_record(TaskContactRecord, model) for model in models]


class SqlAlchemySchedulingCallRepository(SqlAlchemyOutboundCallRepository):
    def count_active_by_cell(self, cell_id):
        return self.session.execute(
            select(func.count(OutboundCallModel.id)).where(
                func.coalesce(OutboundCallModel.cell_id, DEFAULT_CELL_ID) == cell_id,
                OutboundCallModel.status.in_([
                    status.value for status in ACTIVE_CALL_STATUSES
                ]),
            )
        ).scalar_one()

    def reserve(
        self, contact_id, call_id, origination_uuid, now, reserved_until,
        trunk_selector=None, failover_parent_id=None,
        cell_id=DEFAULT_CELL_ID, cell_stale_seconds=30,
    ):
        existing = self.contacts.get(contact_id)
        if existing is None:
            raise RobotConfigError("TASK_CONTACT_NOT_FOUND", "Task contact not found")
        task = self.tasks.get_for_update(existing.task_id)
        contact = self.contacts.get_for_update(contact_id)
        if task is None or contact is None:
            raise RobotConfigError("OUTBOUND_TASK_NOT_FOUND", "Outbound task not found")
        if task.status != TaskStatus.RUNNING.value:
            raise RobotConfigError("OUTBOUND_TASK_NOT_RUNNING", "Task is not running")
        if (
            contact.task_id != task.id
            or contact.organization_id != task.organization_id
            or contact.tenant_id != task.tenant_id
        ):
            raise RobotConfigError("CONTACT_OWNERSHIP_MISMATCH", "Task and Contact ownership differ")
        if not task.robot_version_id or not task.config_hash:
            raise RobotConfigError("ROBOT_VERSION_NOT_PINNED", "Task Robot version is not pinned")
        parent = None
        if contact.status == ContactStatus.PENDING.value:
            if contact.active_call_id is not None:
                raise RobotConfigError("CONTACT_NOT_DIALABLE", "Contact is not available for dialing")
        elif contact.status == ContactStatus.PENDING_FAILOVER.value:
            parent = self.get(failover_parent_id) if failover_parent_id else None
            if (
                contact.active_call_id is not None
                or contact.pending_failover_from_call_id != failover_parent_id
                or parent is None
                or parent.task_id != task.id
                or parent.contact_id != contact.id
                or parent.organization_id != task.organization_id
                or parent.tenant_id != task.tenant_id
                or parent.route_attempt_no != 1
                or parent.trunk_id is None
                or trunk_selector is None
            ):
                raise RobotConfigError("INVALID_FAILOVER_CONTINUATION", "Invalid failover parent")
        else:
            raise RobotConfigError("CONTACT_NOT_DIALABLE", "Contact is not available for dialing")
        cell = None
        if trunk_selector is not None:
            selected = trunk_selector(task, contact)
            if isinstance(selected, tuple):
                cell, trunk_id = selected
            else:
                trunk_id = selected
        else:
            trunk_id = None
        if parent is not None and trunk_id == parent.trunk_id:
            raise RobotConfigError("FAILOVER_TRUNK_REUSED", "Failover must use another Trunk")
        if trunk_selector is not None and trunk_id is None:
            return None
        call_no = self.session.execute(
            select(func.max(OutboundCallModel.call_no)).where(
                OutboundCallModel.contact_id == contact_id
            )
        ).scalar() or 0
        record = OutboundCallRecord(
            id=call_id,
            organization_id=task.organization_id,
            tenant_id=task.tenant_id,
            task_id=task.id,
            contact_id=contact.id,
            trunk_id=trunk_id,
            cell_id=cell.id if cell is not None else None,
            freeswitch_instance_id=cell.freeswitch_instance_id if cell is not None else None,
            failover_from_call_id=failover_parent_id,
            route_attempt_no=2 if parent is not None else 1,
            call_no=call_no + 1,
            status=CallStatus.RESERVED.value,
            result_code=None,
            retryable=None,
            robot_version_id=task.robot_version_id,
            config_hash=task.config_hash,
            adapter_boot_id=None,
            reserved_until=reserved_until,
            origination_uuid=origination_uuid,
            freeswitch_uuid=None,
            claim_generation=0,
            session_state=SessionState.UNCLAIMED.value,
            session_ready_at=None,
            dial_phase=DialPhase.PREPARED.value,
            dial_requested_at=None,
            dial_acknowledged_at=None,
            check_deadline_at=None,
            answered_by_human=None,
            raw_hangup_cause=None,
            hangup_source=None,
            failure_code=None,
            failure_message=None,
            termination_reason=None,
            reviewed_by=None,
            reviewed_at=None,
            review_evidence_ref=None,
            review_note=None,
            state_version=1,
            created_at=now,
            dialing_at=None,
            ringing_at=None,
            answered_at=None,
            conversation_started_at=None,
            ended_at=None,
            duration_sec=None,
        )
        self.session.add(OutboundCallModel(**record.__dict__))
        result = self.session.execute(
            update(TaskContactModel)
            .where(
                TaskContactModel.id == contact_id,
                TaskContactModel.state_version == contact.state_version,
                TaskContactModel.status == contact.status,
                TaskContactModel.active_call_id.is_(None),
            )
            .values(
                status=ContactStatus.CALLING.value,
                active_call_id=call_id,
                pending_failover_from_call_id=None,
                state_version=contact.state_version + 1,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        self.session.expire_all()
        if result.rowcount != 1:
            raise RobotConfigError("CONTACT_RESERVATION_CONFLICT", "Contact reservation changed")
        self.session.flush()
        return record
