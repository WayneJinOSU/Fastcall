from fastcall_core.infrastructure.outbound_unit_of_work import SqlAlchemyOutboundUnitOfWork
from fastcall_adapter.infrastructure.hangup_repository import SqlAlchemyHangupRepository
from fastcall_adapter.infrastructure.health_repository import SqlAlchemyTrunkHealthRepository
from fastcall_adapter.infrastructure.dispatch_repository import SqlAlchemyDispatchRepository
from fastcall_adapter.infrastructure.telephony_repository import SqlAlchemyTelephonyRepository
from fastcall_adapter.infrastructure.ownership_repository import SqlAlchemyOwnershipRepository
from fastcall_adapter.infrastructure.cell_repository import SqlAlchemyCellRepository


class SqlAlchemyAdapterUnitOfWork(SqlAlchemyOutboundUnitOfWork):
    def __init__(self, session, result_changed_enabled=None):
        super().__init__(session, result_changed_enabled)
        self.dispatch = SqlAlchemyDispatchRepository(session)
        self.telephony = SqlAlchemyTelephonyRepository(session)
        self.hangup = SqlAlchemyHangupRepository(session)
        self.health = SqlAlchemyTrunkHealthRepository(session)
        self.ownership = SqlAlchemyOwnershipRepository(session)
        self.cells = SqlAlchemyCellRepository(session)
