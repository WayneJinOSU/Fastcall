from sqlalchemy import select

from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel, SipTrunkModel


class SqlAlchemyTrunkHealthRepository:
    def __init__(self, session):
        self.session = session

    def list_trunks(self):
        return self.session.execute(
            select(SipTrunkModel).order_by(SipTrunkModel.code)
        ).scalars().all()

    def get_for_update(self, trunk_id, cell_id="cell-default"):
        return self.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.cell_id == cell_id,
                SipTrunkHealthModel.trunk_id == trunk_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def add(self, model):
        self.session.add(model)
        self.session.flush()
