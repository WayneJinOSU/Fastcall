from fastapi import APIRouter, Depends, Request

from fastcall_adapter.application.hangup import HangupCallUseCase
from fastcall_adapter.api.dependencies import adapter_auth, get_uow


router = APIRouter(prefix="/internal/v1", tags=["outbound-hangup"])


@router.post("/calls/{call_id}/hangup")
async def hangup(call_id: str, request: Request, uow=Depends(get_uow), _=Depends(adapter_auth)):
    lifecycle = request.app.state.cell_lifecycle
    return await HangupCallUseCase(
        uow, request.app.state.freeswitch_gateway,
        request.app.state.cell_id, request.app.state.freeswitch_instance_id,
        cell_registration=lifecycle.registration if lifecycle is not None else None,
    ).execute(call_id)
