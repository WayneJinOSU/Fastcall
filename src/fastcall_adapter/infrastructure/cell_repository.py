from sqlalchemy import func, or_, select, update

from fastcall_core.domain.calls import ACTIVE_CALL_STATUSES, CallStatus
from fastcall_core.infrastructure.routing_orm import (
    AdapterCellModel, SipTrunkHealthModel, SipTrunkModel,
)
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel
from fastcall_core.infrastructure.outbound_repositories import SqlAlchemySchedulerStateRepository
from fastcall_adapter.infrastructure.ownership_repository import SqlAlchemyOwnershipRepository


class SqlAlchemyCellRepository:
    def __init__(self, session):
        self.session = session

    def get(self, cell_id):
        return self.session.get(AdapterCellModel, cell_id)

    def register(
        self, cell_id, dispatch_url, max_concurrent_calls, adapter_boot_id,
        freeswitch_instance_id,
    ):
        SqlAlchemySchedulerStateRepository(self.session).initialize()
        now = SqlAlchemyOwnershipRepository(self.session).now()
        model = self.session.execute(
            select(AdapterCellModel).where(
                AdapterCellModel.id == cell_id
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if model is None:
            model = AdapterCellModel(
                id=cell_id,
                dispatch_url=dispatch_url,
                admin_status="enabled",
                max_concurrent_calls=max_concurrent_calls,
                adapter_boot_id=adapter_boot_id,
                registration_epoch=1,
                freeswitch_instance_id=freeswitch_instance_id,
                last_heartbeat_at=now,
                created_at=now,
                updated_at=now,
            )
            self.session.add(model)
        else:
            if (
                model.registration_epoch == 0
                and model.adapter_boot_id is None
                and model.freeswitch_instance_id is None
            ):
                model.admin_status = "enabled"
            if model.freeswitch_instance_id != freeswitch_instance_id:
                model.previous_freeswitch_instance_id = model.freeswitch_instance_id
            if (
                model.adapter_boot_id != adapter_boot_id
                or model.freeswitch_instance_id != freeswitch_instance_id
            ):
                model.registration_epoch += 1
            model.dispatch_url = dispatch_url
            model.max_concurrent_calls = max_concurrent_calls
            model.adapter_boot_id = adapter_boot_id
            model.freeswitch_instance_id = freeswitch_instance_id
            model.last_heartbeat_at = now
            model.updated_at = now
        model.lifecycle_drain_epoch = None
        model.lifecycle_drain_boot_id = None
        self._revoke_other_writers(model)
        self._ensure_trunk_states(model)
        self.session.flush()
        return model.registration_epoch

    def _revoke_other_writers(self, cell):
        self.session.execute(
            update(OutboundCallModel)
            .where(
                func.coalesce(OutboundCallModel.cell_id, "cell-default") == cell.id,
                OutboundCallModel.adapter_boot_id.is_not(None),
                OutboundCallModel.adapter_boot_id != cell.adapter_boot_id,
                OutboundCallModel.status.in_([
                    status.value for status in ACTIVE_CALL_STATUSES
                ]),
            )
            .values(adapter_owner_lease_until=SqlAlchemyOwnershipRepository(self.session).now())
            .execution_options(synchronize_session=False)
        )

    def ensure_trunk_states(
        self, cell_id, freeswitch_instance_id, registration_epoch
    ):
        SqlAlchemySchedulerStateRepository(self.session).initialize()
        cell = self.session.execute(
            select(AdapterCellModel).where(
                AdapterCellModel.id == cell_id,
                AdapterCellModel.freeswitch_instance_id == freeswitch_instance_id,
                AdapterCellModel.registration_epoch == registration_epoch,
            ).execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if cell is None:
            return False
        trunks = self.session.execute(select(SipTrunkModel)).scalars().all()
        for trunk in trunks:
            if self.session.get(SipTrunkHealthModel, (cell.id, trunk.id)) is None:
                self.session.add(SipTrunkHealthModel(
                    cell_id=cell.id, trunk_id=trunk.id,
                    freeswitch_instance_id=cell.freeswitch_instance_id,
                    registration_epoch=cell.registration_epoch,
                    inventory_present=False, health_state="unknown",
                    registration_state="unknown", observed_at=None,
                    last_success_at=None, last_failure_at=None,
                    consecutive_failures=0, consecutive_successes=0,
                    last_error_code=None, unhealthy_reason="none",
                    recent_window_started_at=None, recent_technical_failure_count=0,
                    recent_distinct_failure_call_count=0, recovering_probe_call_id=None,
                    probe_lease_until=None, apply_state="pending",
                    applied_config_revision=None, health_observed_config_revision=None,
                    apply_error=None, apply_failed_at=None,
                ))
        self.session.flush()
        return True

    def _ensure_trunk_states(self, cell):
        trunks = self.session.execute(select(SipTrunkModel)).scalars().all()
        for trunk in trunks:
            health = self.session.get(SipTrunkHealthModel, (cell.id, trunk.id))
            if health is None:
                health = SipTrunkHealthModel(trunk_id=trunk.id)
                self.session.add(health)
            health.cell_id = cell.id
            health.freeswitch_instance_id = cell.freeswitch_instance_id
            health.registration_epoch = cell.registration_epoch
            health.inventory_present = False
            health.health_state = "unknown"
            health.registration_state = "unknown"
            health.observed_at = None
            health.last_success_at = None
            health.last_failure_at = None
            health.consecutive_failures = 0
            health.consecutive_successes = 0
            health.last_error_code = None
            health.unhealthy_reason = "none"
            health.recent_window_started_at = None
            health.recent_technical_failure_count = 0
            health.recent_distinct_failure_call_count = 0
            health.recovering_probe_call_id = None
            health.probe_lease_until = None
            health.apply_state = "pending"
            health.applied_config_revision = None
            health.health_observed_config_revision = None
            health.apply_error = None
            health.apply_failed_at = None
        self.session.flush()

    def heartbeat(self, cell_id, adapter_boot_id, registration_epoch, freeswitch_instance_id):
        now = SqlAlchemyOwnershipRepository(self.session).now()
        result = self.session.execute(
            update(AdapterCellModel)
            .where(
                AdapterCellModel.id == cell_id,
                AdapterCellModel.adapter_boot_id == adapter_boot_id,
                AdapterCellModel.registration_epoch == registration_epoch,
                AdapterCellModel.freeswitch_instance_id == freeswitch_instance_id,
            )
            .values(last_heartbeat_at=now, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        self.session.flush()
        return result.rowcount == 1

    def is_current(self, cell_id, adapter_boot_id, registration_epoch, freeswitch_instance_id):
        return self.session.execute(
            select(AdapterCellModel.id).where(
                AdapterCellModel.id == cell_id,
                AdapterCellModel.adapter_boot_id == adapter_boot_id,
                AdapterCellModel.registration_epoch == registration_epoch,
                AdapterCellModel.freeswitch_instance_id == freeswitch_instance_id,
            )
        ).scalar_one_or_none() is not None

    def set_lifecycle_drain(
        self, cell_id, adapter_boot_id, registration_epoch, freeswitch_instance_id
    ):
        result = self.session.execute(
            update(AdapterCellModel)
            .where(
                AdapterCellModel.id == cell_id,
                AdapterCellModel.adapter_boot_id == adapter_boot_id,
                AdapterCellModel.registration_epoch == registration_epoch,
                AdapterCellModel.freeswitch_instance_id == freeswitch_instance_id,
            )
            .values(
                lifecycle_drain_epoch=registration_epoch,
                lifecycle_drain_boot_id=adapter_boot_id,
                updated_at=SqlAlchemyOwnershipRepository(self.session).now(),
            )
            .execution_options(synchronize_session=False)
        )
        self.session.flush()
        return result.rowcount == 1

    def is_accepting(
        self, cell_id, adapter_boot_id, registration_epoch, freeswitch_instance_id
    ):
        return self.session.execute(
            select(AdapterCellModel.id).where(
                AdapterCellModel.id == cell_id,
                AdapterCellModel.adapter_boot_id == adapter_boot_id,
                AdapterCellModel.registration_epoch == registration_epoch,
                AdapterCellModel.freeswitch_instance_id == freeswitch_instance_id,
                AdapterCellModel.admin_status == "enabled",
                AdapterCellModel.lifecycle_drain_epoch.is_(None),
            )
        ).scalar_one_or_none() is not None

    def count_active(self, cell_id):
        return self.session.execute(
            select(func.count(OutboundCallModel.id)).where(
                func.coalesce(OutboundCallModel.cell_id, "cell-default") == cell_id,
                OutboundCallModel.status.in_([
                    status.value for status in ACTIVE_CALL_STATUSES
                ]),
            )
        ).scalar_one()

    def list_old_incarnation_calls(
        self, cell_id, freeswitch_instance_id, previous_instance_id
    ):
        old_incarnation = (
            OutboundCallModel.freeswitch_instance_id.is_not(None)
            & (OutboundCallModel.freeswitch_instance_id != freeswitch_instance_id)
        )
        if (
            previous_instance_id is not None
            and previous_instance_id != freeswitch_instance_id
        ):
            old_incarnation = or_(
                old_incarnation, OutboundCallModel.freeswitch_instance_id.is_(None)
            )
        return self.session.execute(
            select(OutboundCallModel).where(
                func.coalesce(OutboundCallModel.cell_id, "cell-default") == cell_id,
                old_incarnation,
                OutboundCallModel.status.in_([
                    CallStatus.DIALING.value, CallStatus.RINGING.value,
                    CallStatus.ANSWERED.value, CallStatus.TALKING.value,
                    CallStatus.CHECKING.value, CallStatus.UNKNOWN.value,
                ]),
            )
        ).scalars().all()

    def absorb_observed_events(self, call_ids):
        if not call_ids:
            return
        self.session.execute(
            update(CallEventModel)
            .where(
                CallEventModel.call_id.in_(call_ids),
                CallEventModel.source == "freeswitch",
                CallEventModel.process_status == "observed",
            )
            .values(
                process_status="processed",
                process_owner="cell-incarnation-recovery",
                processed_at=SqlAlchemyOwnershipRepository(self.session).now(),
                next_process_at=None,
            )
            .execution_options(synchronize_session=False)
        )
        self.session.flush()
