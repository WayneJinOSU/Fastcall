from fastapi import APIRouter, Depends, Request

from fastcall_adapter.api.dependencies import adapter_auth
from fastcall_core.domain.errors import RobotConfigError


router = APIRouter(prefix="/internal/v1", tags=["cell-lifecycle"])


def _lifecycle(request):
    lifecycle = request.app.state.cell_lifecycle
    if lifecycle is None:
        raise RobotConfigError("CELL_LIFECYCLE_UNAVAILABLE", "Cell lifecycle is not configured")
    return lifecycle


@router.post("/cell/drain")
async def drain(request: Request, _=Depends(adapter_auth)):
    return await _lifecycle(request).drain()


@router.get("/cell/status")
async def status(request: Request, _=Depends(adapter_auth)):
    return _lifecycle(request).status()
