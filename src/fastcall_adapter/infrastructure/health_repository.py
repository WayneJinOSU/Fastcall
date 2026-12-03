from sqlalchemy import select

from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel, SipTrunkModel


class SqlAlchemyTrunkHealthRepository:
    def __init__(self, session):
        self.session = session

    def list_trunks(self):
        return self.session.execute(
            select(SipTrunkModel.id, SipTrunkModel.code).order_by(SipTrunkModel.code)
        ).all()

    def get_for_update(self, trunk_id):
        return self.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.trunk_id == trunk_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def add(self, model):
        self.session.add(model)
        self.session.flush()
