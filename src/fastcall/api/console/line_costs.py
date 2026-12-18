import datetime

from fastapi import APIRouter, Depends, Query, Request

from fastcall.api.console.auth import console_owner_session, console_owner_write_session
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import LineCostRecalculateRequest, SupplierCostRateRequest
from fastcall.application.line_costs import LineCostEstimateService, SupplierCostRateService
from fastcall_core.domain.errors import RobotConfigError


router = APIRouter(prefix="/console/api/v1/billing")


def _utc(value):
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None) if value else None


@router.get("/supplier-rates")
def list_supplier_rates(
    trunk_id: str | None = None, uow=Depends(get_uow),
    session=Depends(console_owner_session),
):
    return {"items": SupplierCostRateService(uow).list_rates(session.scope, trunk_id)}


@router.post("/supplier-rates", status_code=201)
def create_supplier_rate(
    payload: SupplierCostRateRequest, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    values = payload.model_dump()
    values["effective_from"] = _utc(values["effective_from"])
    values["effective_to"] = _utc(values.get("effective_to"))
    if values["effective_to"] is not None and values["effective_to"] <= values["effective_from"]:
        raise RobotConfigError("SUPPLIER_COST_RATE_INTERVAL_INVALID", "effective_to must be after effective_from")
    return SupplierCostRateService(uow).create_rate(session.scope, values, session.actor)


@router.put("/supplier-rates/{rate_id}/close")
def close_supplier_rate(
    rate_id: str, uow=Depends(get_uow), session=Depends(console_owner_write_session),
):
    return SupplierCostRateService(uow).close_rate(session.scope, rate_id, session.actor)


@router.get("/line-estimates")
def list_line_estimates(
    period: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    uow=Depends(get_uow), session=Depends(console_owner_session),
):
    return LineCostEstimateService(None, None).list_estimates(
        uow, session.scope, period, cursor, limit
    )


@router.post("/line-estimates/{call_id}/recalculate")
def recalculate_line_estimate(
    call_id: str, payload: LineCostRecalculateRequest, request: Request,
    uow=Depends(get_uow), session=Depends(console_owner_write_session),
):
    return LineCostEstimateService(
        request.app.state.uow_factory, request.app.state.secret_codec,
    ).recalculate(
        uow, session.scope, call_id, payload.expected_revision, payload.reason, session.actor,
    )
