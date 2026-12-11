import datetime

from fastapi import APIRouter, Depends, Request

from fastcall_adapter.api.dependencies import (
    adapter_auth,
    agent_auth,
    get_secret_codec,
    get_uow,
)
from fastcall_adapter.api.schemas import AgentSessionEventRequest, CallAnalysisRequest
from fastcall_core.application.call_analysis import SaveCallAnalysisUseCase
from fastcall_core.application.call_events import AgentSessionUseCase


router = APIRouter(prefix="/internal/v1", tags=["outbound-session"])


def _use_case(uow, codec):
    return AgentSessionUseCase(uow, codec)


@router.post("/calls/{call_id}/session-claim")
async def claim_session(
    call_id: str, request: Request, uow=Depends(get_uow),
    codec=Depends(get_secret_codec), _=Depends(adapter_auth),
):
    lifecycle = request.app.state.cell_lifecycle
    if lifecycle is not None:
        await lifecycle.registration.assert_current()
    return _use_case(uow, codec).claim(call_id)


@router.post("/calls/{call_id}/session-events/{action}")
async def session_event(
    call_id: str,
    action: str,
    payload: AgentSessionEventRequest,
    request: Request,
    uow=Depends(get_uow),
    _=Depends(agent_auth),
):
    occurred_at = payload.occurred_at.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    lifecycle = request.app.state.cell_lifecycle
    if lifecycle is not None:
        await lifecycle.registration.assert_current()
    if action == "failed":
        return await request.app.state.media_runtime.fail_session(
            call_id, payload.claim_generation, payload.agent_version, occurred_at,
            payload.event_id, payload.detail,
        )
    return _use_case(uow, None).handle(
        call_id,
        action,
        payload.claim_generation,
        payload.agent_version,
        occurred_at,
        payload.event_id,
        payload.detail,
    )


@router.post("/calls/{call_id}/analysis")
def save_analysis(
    call_id: str, request: CallAnalysisRequest,
    uow=Depends(get_uow), _=Depends(agent_auth),
):
    return SaveCallAnalysisUseCase(uow).execute(
        call_id, request.business_result, request.analysis,
        claim_generation=request.claim_generation,
        analysis_id=request.analysis_id, version=request.version,
        has_valid_dialogue=request.has_valid_dialogue,
    )
