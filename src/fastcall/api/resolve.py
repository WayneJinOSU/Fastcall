from fastapi import APIRouter, Depends

from fastcall.api.dependencies import get_uow, resolve_auth
from fastcall.api.requests import ResolveRequest
from fastcall.application.resolve import ResolveUseCase
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import DEFAULT_TENANT_ID


router = APIRouter()


@router.post("/internal/v1/runtime/resolve", dependencies=[Depends(resolve_auth)])
def resolve(payload: ResolveRequest, uow=Depends(get_uow)):
    tenant_id = payload.tenant_id or DEFAULT_TENANT_ID
    if tenant_id != DEFAULT_TENANT_ID:
        raise RobotConfigError("RESOLVE_FAILED", "Unable to resolve robot runtime configuration")
    return ResolveUseCase(uow).execute(payload.robot_code, tenant_id)
