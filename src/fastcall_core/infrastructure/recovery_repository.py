from sqlalchemy import update

from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel


class SqlAlchemyRecoveryProbeRepository:
    def __init__(self, session):
        self.session = session

    def release(self, call_id):
        self.session.execute(
            update(SipTrunkHealthModel)
            .where(SipTrunkHealthModel.recovering_probe_call_id == call_id)
            .values(recovering_probe_call_id=None, probe_lease_until=None)
        )
        self.session.flush()
