from sqlalchemy import func, or_, select, text, update

from fastcall_core.domain.calls import ACTIVE_CALL_STATUSES, DEFAULT_CELL_ID
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel


class SqlAlchemyOwnershipRepository:
    def __init__(self, session):
        self.session = session

    def now(self):
        if self.session.bind.dialect.name == "mysql":
            return func.utc_timestamp(6)
        return func.current_timestamp()

    def future_time(self, seconds):
        seconds = int(seconds)
        if self.session.bind.dialect.name == "mysql":
            return func.date_add(self.now(), text(f"INTERVAL {seconds} SECOND"))
        return func.datetime(self.now(), f"+{seconds} seconds")

    def _scope(self, statement, cell_id, freeswitch_instance_id):
        statement = statement.where(
            func.coalesce(OutboundCallModel.cell_id, DEFAULT_CELL_ID) == cell_id
        )
        if freeswitch_instance_id is not None:
            statement = statement.where(or_(
                OutboundCallModel.freeswitch_instance_id == freeswitch_instance_id,
                OutboundCallModel.freeswitch_instance_id.is_(None),
            ))
        return statement

    def is_owner(
        self, call_id, adapter_boot_id, owner_epoch,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
    ):
        statement = select(OutboundCallModel.id).where(
            OutboundCallModel.id == call_id,
            OutboundCallModel.adapter_boot_id == adapter_boot_id,
            OutboundCallModel.adapter_owner_epoch == owner_epoch,
            OutboundCallModel.adapter_owner_lease_until > self.now(),
        )
        statement = self._scope(statement, cell_id, freeswitch_instance_id)
        return self.session.execute(statement).scalar_one_or_none() is not None

    def adopt_legacy_calls(
        self, adapter_boot_id, lease_seconds=30,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
    ):
        statement = select(OutboundCallModel).where(
            OutboundCallModel.adapter_owner_epoch == 0,
            OutboundCallModel.dial_requested_at.is_not(None),
            OutboundCallModel.status.in_([
                status.value for status in ACTIVE_CALL_STATUSES
            ]),
        )
        models = self.session.execute(
            self._scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        adopted = []
        for model in models:
            statement = self._scope(
                update(OutboundCallModel).where(
                    OutboundCallModel.id == model.id,
                    OutboundCallModel.adapter_owner_epoch == 0,
                ),
                cell_id, freeswitch_instance_id,
            )
            result = self.session.execute(
                statement.values(
                    cell_id=cell_id,
                    freeswitch_instance_id=freeswitch_instance_id,
                    adapter_boot_id=adapter_boot_id,
                    adapter_owner_epoch=1,
                    adapter_owner_lease_until=self.future_time(lease_seconds),
                ).execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                adopted.append(model.id)
        self.session.flush()
        return adopted

    def takeover_expired_calls(
        self, adapter_boot_id, lease_seconds=30,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
    ):
        statement = select(OutboundCallModel).where(
            OutboundCallModel.adapter_owner_epoch > 0,
            OutboundCallModel.dial_requested_at.is_not(None),
            OutboundCallModel.status.in_([
                status.value for status in ACTIVE_CALL_STATUSES
            ]),
            or_(
                OutboundCallModel.adapter_owner_lease_until.is_(None),
                OutboundCallModel.adapter_owner_lease_until <= self.now(),
            ),
        )
        models = self.session.execute(
            self._scope(statement, cell_id, freeswitch_instance_id)
        ).scalars().all()
        adopted = []
        for model in models:
            statement = self._scope(
                update(OutboundCallModel).where(
                    OutboundCallModel.id == model.id,
                    OutboundCallModel.adapter_owner_epoch == model.adapter_owner_epoch,
                    or_(
                        OutboundCallModel.adapter_owner_lease_until.is_(None),
                        OutboundCallModel.adapter_owner_lease_until <= self.now(),
                    ),
                ),
                cell_id, freeswitch_instance_id,
            )
            result = self.session.execute(
                statement.values(
                    cell_id=cell_id,
                    freeswitch_instance_id=freeswitch_instance_id,
                    adapter_boot_id=adapter_boot_id,
                    adapter_owner_epoch=model.adapter_owner_epoch + 1,
                    adapter_owner_lease_until=self.future_time(lease_seconds),
                ).execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                adopted.append(model.id)
        self.session.flush()
        return adopted

    def renew_leases(
        self, adapter_boot_id, lease_seconds=30,
        cell_id=DEFAULT_CELL_ID, freeswitch_instance_id=None,
    ):
        statement = self._scope(
            update(OutboundCallModel).where(
                OutboundCallModel.adapter_boot_id == adapter_boot_id,
                OutboundCallModel.adapter_owner_lease_until > self.now(),
                OutboundCallModel.status.in_([
                    status.value for status in ACTIVE_CALL_STATUSES
                ]),
            ),
            cell_id, freeswitch_instance_id,
        )
        result = self.session.execute(
            statement.values(
                adapter_owner_lease_until=self.future_time(lease_seconds)
            ).execution_options(synchronize_session=False)
        )
        self.session.flush()
        return result.rowcount
