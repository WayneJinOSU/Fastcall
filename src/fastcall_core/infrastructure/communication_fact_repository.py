from sqlalchemy import or_, select, update

from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel


CHANNEL_FACT_EVENTS = (
    "CHANNEL_CREATE", "CHANNEL_PROGRESS", "CHANNEL_PROGRESS_MEDIA",
    "CHANNEL_ANSWER", "CHANNEL_HANGUP_COMPLETE", "CHANNEL_DESTROY",
)


class SqlAlchemyCommunicationFactRepository:
    def __init__(self, session):
        self.session = session

    def get_event(self, source, event_id):
        return self.session.execute(
            select(CallEventModel).where(
                CallEventModel.source == source,
                CallEventModel.event_id == event_id,
            )
        ).scalar_one_or_none()

    def list_channel_events(self, call_id, current_event_id=None):
        conditions = [
            CallEventModel.source == "freeswitch",
            CallEventModel.call_id == call_id,
            CallEventModel.event_type.in_(CHANNEL_FACT_EVENTS),
        ]
        if current_event_id is not None:
            conditions.append(or_(
                CallEventModel.process_status == "processed",
                CallEventModel.id == current_event_id,
            ))
        else:
            conditions.append(CallEventModel.process_status == "processed")
        return list(self.session.execute(
            select(CallEventModel).where(*conditions).order_by(
                CallEventModel.occurred_at, CallEventModel.id
            )
        ).scalars())

    def list_recovery_call_ids(self, after_id=None, limit=50):
        reliable_event = select(CallEventModel.id).where(
            CallEventModel.call_id == OutboundCallModel.id,
            CallEventModel.source == "freeswitch",
            CallEventModel.process_status == "processed",
            CallEventModel.event_type.in_(CHANNEL_FACT_EVENTS),
        ).exists()
        conditions = [
            OutboundCallModel.status.in_(("succeeded", "failed", "cancelled", "unknown")),
            (
                OutboundCallModel.communication_fact_status.is_(None)
                | OutboundCallModel.communication_fact_status != "exception"
            ),
            reliable_event,
        ]
        if after_id is not None:
            conditions.append(OutboundCallModel.id > after_id)
        return list(self.session.execute(
            select(OutboundCallModel.id)
            .where(*conditions)
            .order_by(OutboundCallModel.id)
            .limit(limit)
        ).scalars())

    def update_projection(self, call_id, expected_version, values):
        result = self.session.execute(
            update(OutboundCallModel)
            .where(
                OutboundCallModel.id == call_id,
                OutboundCallModel.communication_fact_version == expected_version,
            )
            .values(
                **values,
                communication_fact_version=expected_version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        self.session.expire_all()
        if result.rowcount != 1:
            raise RobotConfigError(
                "STATE_VERSION_CONFLICT", "Communication facts changed; reload before retrying"
            )
