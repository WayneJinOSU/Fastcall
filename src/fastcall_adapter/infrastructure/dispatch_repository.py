import datetime

from sqlalchemy import and_, func, or_, select

from fastcall_core.domain.calling_windows import is_within_calling_window
from fastcall_core.domain.calls import CallStatus, DialPhase, DEFAULT_CELL_ID
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.outbound_tasks import TaskStatus
from fastcall_core.infrastructure.orm import RobotAppModel
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel, OutboundTaskModel
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel, SipTrunkModel, TenantTrunkGrantModel,
)
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall_core.infrastructure.outbound_repositories import (
    SqlAlchemyCallBlacklistRepository,
    SqlAlchemySchedulerStateRepository,
    _compare_and_set,
)
from fastcall_core.infrastructure.session_repository import SqlAlchemyAgentSessionRepository
from fastcall_adapter.infrastructure.ownership_repository import SqlAlchemyOwnershipRepository


def _cell_scope(statement, cell_id, freeswitch_instance_id):
    statement = statement.where(
        func.coalesce(OutboundCallModel.cell_id, DEFAULT_CELL_ID) == cell_id
    )
    if freeswitch_instance_id is not None:
        statement = statement.where(or_(
            OutboundCallModel.freeswitch_instance_id == freeswitch_instance_id,
            OutboundCallModel.freeswitch_instance_id.is_(None),
        ))
    return statement


class SqlAlchemyDispatchRepository:
    def __init__(self, session):
        self.session = session
        self.aggregate = SqlAlchemyAgentSessionRepository(session)

    def authorize(
        self, call_id, expected_state_version, adapter_boot_id, now,
        hmac_versions,
        destination=None, owner_lease_seconds=30, originate_deadline_seconds=15,
        accepting=None, clock=None,
    ):
        scheduler_states = SqlAlchemySchedulerStateRepository(self.session)
        scheduler_state = scheduler_states.initialize()
        if clock is not None:
            now = clock()
        if scheduler_state.quota_version == 0:
            raise RobotConfigError(
                "GLOBAL_QUOTA_UNINITIALIZED", "Global dial quota is not initialized"
            )
        ownership = SqlAlchemyOwnershipRepository(self.session)
        existing = self.aggregate.calls.get(call_id)
        if existing is None:
            raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
        if existing.trunk_id is None:
            raise RobotConfigError("ROUTE_REQUIRED", "Dispatch requires a selected Trunk")
        unlocked_task = self.aggregate.tasks.get(existing.task_id)
        app = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.id == unlocked_task.robot_app_id,
                RobotAppModel.organization_id == unlocked_task.organization_id,
                RobotAppModel.tenant_id == unlocked_task.tenant_id,
            ).with_for_update()
        ).scalar_one_or_none()
        if app is None or not app.enabled:
            raise RobotConfigError("ROBOT_DISABLED", "Robot is disabled")
        if unlocked_task.quota_mode == "app" and (
            app.max_concurrent_calls is None or app.calls_per_minute is None
        ):
            raise RobotConfigError(
                "APP_QUOTA_REQUIRED", "App quota is required by this task"
            )
        task, contact, call, trunk, grant, health = self.aggregate.lock_routed(
            call_id, accepting=accepting
        )
        if call.state_version != expected_state_version:
            raise RobotConfigError("STATE_VERSION_CONFLICT", "Call changed before dispatch")
        if call.status != CallStatus.RESERVED.value or call.dial_requested_at is not None:
            raise RobotConfigError("DIAL_NOT_AUTHORIZED", "Call is not an unauthorized reservation")
        if contact.status != "calling" or contact.active_call_id != call_id:
            raise RobotConfigError("ACTIVE_CALL_MISMATCH", "Contact reservation is not active")
        self._authorize_route(task, grant, trunk, health, destination, now, call)
        if task.status != TaskStatus.RUNNING.value or task.health_status != "healthy":
            raise RobotConfigError("OUTBOUND_TASK_NOT_RUNNING", "Task is not healthy and running")
        if task.scheduled_start_at and task.scheduled_start_at > now:
            raise RobotConfigError("OUTSIDE_CALLING_WINDOW", "Task has not started")
        if task.scheduled_end_at and task.scheduled_end_at <= now:
            raise RobotConfigError("OUTSIDE_CALLING_WINDOW", "Task has ended")
        if not is_within_calling_window(
            now, task.timezone, task.calling_windows_json, task.excluded_dates_json
        ):
            raise RobotConfigError("OUTSIDE_CALLING_WINDOW", "Outside the task calling window")
        block = SqlAlchemyCallBlacklistRepository(self.session).get_active_block(
            hmac_versions, now, task.organization_id, task.tenant_id
        )
        if block is not None:
            if block.expires_at is None:
                raise RobotConfigError("CALL_BLACKLISTED", "Phone number is blacklisted")
            raise RobotConfigError(
                "CALL_BLACKLISTED_TEMPORARY", "Phone number is temporarily blacklisted"
            )
        if (
            app.max_concurrent_calls is not None
            and self.aggregate.calls.count_active_by_app(app.id) > app.max_concurrent_calls
        ):
            raise RobotConfigError("APP_CAPACITY_EXCEEDED", "App call capacity is exhausted")
        if app.next_dial_at and app.next_dial_at > now:
            raise RobotConfigError("APP_RATE_LIMITED", "App dial rate limit is active")
        if self.aggregate.calls.count_active() > scheduler_state.max_concurrent_calls:
            raise RobotConfigError("GLOBAL_CAPACITY_EXCEEDED", "Global call capacity is exhausted")
        if (
            task.quota_mode == "task"
            and self.aggregate.calls.count_active(task.id) > task.max_concurrent_calls
        ):
            raise RobotConfigError("TASK_CAPACITY_EXCEEDED", "Task call capacity is exhausted")
        if self.aggregate.calls.count_authorized_since(
            now - datetime.timedelta(seconds=60)
        ) >= scheduler_state.calls_per_minute:
            raise RobotConfigError("GLOBAL_RATE_LIMITED", "Global dial rate limit is active")
        if scheduler_state.next_dial_at and scheduler_state.next_dial_at > now:
            raise RobotConfigError("GLOBAL_RATE_LIMITED", "Global dial rate limit is active")
        if (
            task.quota_mode == "task"
            and task.next_dial_at and task.next_dial_at > now
        ):
            raise RobotConfigError("TASK_RATE_LIMITED", "Task dial rate limit is active")
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            expected_state_version,
            {
                "status": CallStatus.DIALING.value,
                "adapter_boot_id": adapter_boot_id,
                "adapter_owner_epoch": 1,
                "adapter_owner_lease_until": ownership.future_time(owner_lease_seconds),
                "originate_deadline_at": ownership.future_time(originate_deadline_seconds),
                "dial_requested_at": now,
                "dial_phase": DialPhase.ORIGINATING.value,
                "dialing_at": now,
            },
            (
                OutboundCallModel.status == CallStatus.RESERVED.value,
                OutboundCallModel.dial_requested_at.is_(None),
            ),
        )
        task_values = {"last_dispatched_at": now}
        if task.quota_mode == "task":
            task_values["next_dial_at"] = now + datetime.timedelta(
                seconds=60 / task.calls_per_minute
            )
        _compare_and_set(
            self.session,
            OutboundTaskModel,
            task.id,
            task.state_version,
            task_values,
            (OutboundTaskModel.status == TaskStatus.RUNNING.value,),
        )
        scheduler_state.next_dial_at = now + datetime.timedelta(
            seconds=60 / scheduler_state.calls_per_minute
        )
        scheduler_states.save(scheduler_state)
        if app.calls_per_minute is not None:
            app.next_dial_at = now + datetime.timedelta(
                seconds=60 / app.calls_per_minute
            )
        trunk.next_dial_at = now + datetime.timedelta(
            seconds=60 / trunk.calls_per_minute
        )
        trunk.last_dispatched_at = now
        grant.next_dial_at = now + datetime.timedelta(
            seconds=60 / grant.calls_per_minute
        )
        grant.last_dispatched_at = now
        self.session.flush()
        return self.aggregate.calls.get(call_id)

    def _authorize_route(self, task, grant, trunk, health, destination, now, call):
        tenant = self.session.execute(
            select(TenantModel).where(TenantModel.id == task.tenant_id).with_for_update()
        ).scalar_one_or_none()
        if tenant is None or tenant.status != "active":
            raise RobotConfigError("ROUTE_NOT_ELIGIBLE", "Tenant is not active")
        if (
            trunk is None or grant is None or health is None
            or trunk.organization_id != task.organization_id
            or grant.tenant_id != task.tenant_id
            or trunk.admin_status != "enabled"
            or grant.status != "enabled"
        ):
            raise RobotConfigError("ROUTE_NOT_ELIGIBLE", "Selected Trunk is not eligible")
        if (
            health.apply_state != "applied"
            or health.applied_config_revision != trunk.config_revision
            or health.health_observed_config_revision != trunk.config_revision
        ):
            raise RobotConfigError("ROUTE_CONFIG_STALE", "Selected Trunk config is not applied")
        if not destination or not destination.lstrip("+").startswith(trunk.destination_prefix):
            raise RobotConfigError("DESTINATION_NOT_COVERED", "Selected Trunk does not cover destination")
        recovery_probe = (
            health.health_state == "recovering"
            and health.recovering_probe_call_id == call.id
            and health.probe_lease_until is not None
            and health.probe_lease_until > now
        )
        if (
            not health.inventory_present
            or (
                health.health_state not in {"healthy", "suspect"}
                and not recovery_probe
            )
            or health.observed_at is None
            or now - health.observed_at > datetime.timedelta(seconds=30)
        ):
            raise RobotConfigError("ROUTE_UNHEALTHY", "Selected Trunk is not healthy")
        if trunk.next_dial_at and trunk.next_dial_at > now:
            raise RobotConfigError("TRUNK_RATE_LIMITED", "Trunk rate limit is active")
        if grant.next_dial_at and grant.next_dial_at > now:
            raise RobotConfigError("GRANT_RATE_LIMITED", "Grant rate limit is active")
        if self._route_active_count(trunk.id) > trunk.max_concurrent_calls:
            raise RobotConfigError("TRUNK_CAPACITY_EXCEEDED", "Trunk capacity is exhausted")
        if self._route_active_count(trunk.id, task.tenant_id) > grant.max_concurrent_calls:
            raise RobotConfigError("GRANT_CAPACITY_EXCEEDED", "Grant capacity is exhausted")

    def _route_active_count(self, trunk_id, tenant_id=None):
        statement = select(func.count(OutboundCallModel.id)).where(
            OutboundCallModel.trunk_id == trunk_id,
            OutboundCallModel.status.in_([
                "reserved", "dialing", "ringing", "answered", "talking", "checking", "unknown"
            ]),
        )
        if tenant_id is not None:
            statement = statement.where(OutboundCallModel.tenant_id == tenant_id)
        return self.session.execute(statement.with_for_update()).scalar_one()

    def get_trunk(self, trunk_id):
        return self.session.get(SipTrunkModel, trunk_id)

    def get_trunk_code(self, trunk_id):
        return self.session.execute(
            select(SipTrunkModel.code).where(SipTrunkModel.id == trunk_id)
        ).scalar_one_or_none()

    def acknowledge(self, call_id, freeswitch_uuid, now):
        task, contact, call = self.aggregate._lock_aggregate(call_id, allow_terminal_task=True)
        if call.dial_requested_at is None:
            raise RobotConfigError("DIAL_NOT_AUTHORIZED", "Call has no dial authorization")
        if call.freeswitch_uuid is not None and call.freeswitch_uuid != freeswitch_uuid:
            raise RobotConfigError("CHANNEL_UUID_CONFLICT", "Call already has a different channel UUID")
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            call.state_version,
            {
                "freeswitch_uuid": freeswitch_uuid,
                "dial_phase": DialPhase.ACKNOWLEDGED.value,
                "dial_acknowledged_at": now,
            },
            (OutboundCallModel.dial_requested_at.is_not(None),),
        )
        self.session.flush()
        return self.aggregate.calls.get(call_id)

    def list_unready_sessions(
        self, current_boot_id, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None
    ):
        statement = select(OutboundCallModel).join(
            OutboundTaskModel, OutboundTaskModel.id == OutboundCallModel.task_id
        ).where(
            or_(
                and_(
                    OutboundCallModel.status == CallStatus.ANSWERED.value,
                    OutboundCallModel.session_ready_at.is_(None),
                ),
                and_(
                    OutboundCallModel.status == CallStatus.TALKING.value,
                    OutboundCallModel.session_ready_at.is_not(None),
                ),
            ),
            OutboundCallModel.session_state.in_(["claimed", "attached"]),
            or_(
                OutboundCallModel.adapter_boot_id.is_(None),
                OutboundCallModel.adapter_boot_id != current_boot_id,
            ),
            OutboundTaskModel.origin != "mock_call",
        )
        models = self.session.execute(
            _cell_scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        return [self.aggregate.calls.get(model.id) for model in models]

    def list_pending_media_failures(
        self, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None
    ):
        statement = select(OutboundCallModel).where(
            OutboundCallModel.status.in_([CallStatus.ANSWERED.value, CallStatus.TALKING.value]),
            OutboundCallModel.termination_reason.in_([
                "AGENT_SESSION_FAILED", "ADAPTER_MEDIA_FAILED",
            ]),
            OutboundCallModel.failure_code.is_not(None),
        )
        models = self.session.execute(
            _cell_scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        return [self.aggregate.calls.get(model.id) for model in models]

    def list_checking(self, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None):
        statement = select(OutboundCallModel).where(
            OutboundCallModel.status == CallStatus.CHECKING.value
        )
        models = self.session.execute(
            _cell_scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        return [self.aggregate.calls.get(model.id) for model in models]

    def list_expired_checks(
        self, now, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None
    ):
        statement = select(OutboundCallModel).where(
            OutboundCallModel.status == CallStatus.CHECKING.value,
            OutboundCallModel.check_deadline_at <= now,
        )
        models = self.session.execute(
            _cell_scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        return [self.aggregate.calls.get(model.id) for model in models]

    def list_unacknowledged(self, cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None):
        statement = select(OutboundCallModel).where(
            OutboundCallModel.dial_requested_at.is_not(None),
            OutboundCallModel.dial_phase.in_([
                DialPhase.ORIGINATING.value, DialPhase.DIAL_REQUESTED.value, DialPhase.UNKNOWN.value
            ]),
            OutboundCallModel.status.in_([
                CallStatus.DIALING.value, CallStatus.CHECKING.value
            ]),
        )
        models = self.session.execute(
            _cell_scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        return [self.aggregate.calls.get(model.id) for model in models]

    def mark_checking(self, call_id, now, check_timeout_sec=900):
        task, contact, call = self.aggregate._lock_aggregate(call_id, allow_terminal_task=True)
        if call.status == CallStatus.CHECKING.value:
            return call
        if call.status not in (CallStatus.RESERVED.value, CallStatus.DIALING.value):
            raise RobotConfigError("CALL_NOT_CHECKABLE", "Only reserved or dialing Calls enter checking")
        _compare_and_set(
            self.session,
            OutboundCallModel,
            call_id,
            call.state_version,
            {
                "status": CallStatus.CHECKING.value,
                "dial_phase": DialPhase.UNKNOWN.value,
                "result_code": "ORIGINATE_RESULT_UNKNOWN",
                "check_deadline_at": now + datetime.timedelta(seconds=check_timeout_sec),
            },
            (OutboundCallModel.status == call.status,),
        )
        self.session.flush()
        return self.aggregate.calls.get(call_id)
