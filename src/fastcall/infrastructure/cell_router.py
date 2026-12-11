from fastcall_core.domain.calls import DEFAULT_CELL_ID
from fastcall_core.domain.cells import is_valid_cell_dispatch_url
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.routing_orm import AdapterCellModel


class CellAdapterRouter:
    def __init__(self, uow_factory, default_url):
        self.uow_factory = uow_factory
        self.default_url = default_url.rstrip("/")

    def url_for_call(self, call_id):
        uow = self.uow_factory()
        try:
            call = uow.calls.get(call_id)
            if call is None:
                raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Outbound call not found")
            cell_id = call.cell_id or DEFAULT_CELL_ID
            cell = uow.session.get(AdapterCellModel, cell_id)
            if cell is not None and is_valid_cell_dispatch_url(cell.dispatch_url):
                return cell.dispatch_url.rstrip("/")
            if call.cell_id is not None:
                raise RobotConfigError(
                    "CALL_CELL_DISPATCH_UNRESOLVED", "Call Cell dispatch is unavailable"
                )
            return self.default_url
        finally:
            uow.close()
