from sqlalchemy import func, or_, select, update

from fastcall_core.domain.calls import CallStatus
from fastcall_core.infrastructure.routing_orm import AdapterCellModel
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel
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
        self.session.flush()
        return model.registration_epoch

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
