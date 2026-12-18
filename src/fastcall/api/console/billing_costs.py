from fastapi import APIRouter, Depends, Query, Request

from fastcall.api.console.auth import console_owner_session, console_owner_write_session
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import (
    BillingAiSyncRequest, BillingCostRequest, BillingFxRequest, BillingMarginRequest,
)
from fastcall.application.billing_costs import BillingCostService, cost_view
from fastcall_core.domain.errors import RobotConfigError


router = APIRouter(prefix="/console/api/v1/billing")


def _utc(value):
    import datetime
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None) if value else None


@router.post("/costs", status_code=201)
def create_billing_cost(
    payload: BillingCostRequest, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    values = payload.model_dump()
    if values["scope_type"] == "call" and not values.get("call_id"):
        raise RobotConfigError("BILLING_COST_SCOPE_INVALID", "call_id is required for Call cost")
    if values["scope_type"] == "trunk_period" and not values.get("trunk_id"):
        raise RobotConfigError("BILLING_COST_SCOPE_INVALID", "trunk_id is required for Trunk cost")
    values["coverage_start_at"] = _utc(values.get("coverage_start_at"))
    values["coverage_end_at"] = _utc(values.get("coverage_end_at"))
    return BillingCostService(uow).upsert_cost(session.scope, values, session.actor)


@router.get("/costs")
def list_billing_costs(
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    uow=Depends(get_uow), session=Depends(console_owner_session),
):
    entries = uow.billing_costs.list_period_entries(
        session.organization_id, session.tenant_id, period
    )
    return {"items": [cost_view(entry) for entry in entries]}


@router.post("/costs/sync-ai")
async def sync_ai_costs(
    payload: BillingAiSyncRequest, request: Request, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    if payload.end_at <= payload.start_at:
        raise RobotConfigError("BILLING_TIME_RANGE_INVALID", "end_at must be after start_at")
    return await BillingCostService(
        uow, request.app.state.agent_report_client
    ).sync_ai(session.scope, _utc(payload.start_at), _utc(payload.end_at))


@router.put("/fx")
def create_billing_fx(
    payload: BillingFxRequest, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    return BillingCostService(uow).create_fx(session.scope, payload.model_dump(), session.actor)


@router.get("/margin")
def billing_margin(
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    reporting_currency: str = Query(default="CNY", pattern=r"^(CNY|USD|EUR)$"),
    uow=Depends(get_uow), session=Depends(console_owner_session),
):
    return BillingCostService(uow).margin(session.scope, period, reporting_currency)


@router.post("/margin/recalculate")
def recalculate_billing_margin(
    payload: BillingMarginRequest, period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    uow=Depends(get_uow), session=Depends(console_owner_write_session),
):
    return BillingCostService(uow).margin(
        session.scope, period, payload.reporting_currency, recalculate=True
    )
