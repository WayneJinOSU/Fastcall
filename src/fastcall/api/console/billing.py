import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request

from fastcall.api.console.auth import (
    console_owner_write_session, console_session,
)
from fastcall.api.dependencies import get_uow
from fastcall.api.requests import BillingRateRequest, TenantBillingRequest
from fastcall.application.billing import (
    BillingCoordinator, BillingQueryService, BillingRateService, charge_view,
)
from fastcall_core.domain.errors import RobotConfigError


router = APIRouter(prefix="/console/api/v1/billing")


def _utc(value):
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None) if value else None


@router.get("/tenant")
def get_tenant_billing(uow=Depends(get_uow), session=Depends(console_session)):
    tenant = uow.billing.tenant(session.tenant_id, session.organization_id)
    if tenant is None:
        raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
    return {
        "tenant_id": tenant.id,
        "enabled": tenant.billing_enabled_at is not None,
        "currency": tenant.billing_currency,
        "timezone": tenant.billing_timezone,
        "billing_policy_version": tenant.billing_policy_version,
    }


@router.put("/tenant")
def configure_tenant_billing(
    payload: TenantBillingRequest, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    try:
        ZoneInfo(payload.timezone)
    except Exception as error:
        raise RobotConfigError("BILLING_TIMEZONE_INVALID", "Billing timezone is invalid") from error
    return BillingRateService(uow).configure_tenant(
        session.scope, session.tenant_id, payload.enabled, payload.currency, payload.timezone
    )


@router.get("/rates")
def list_billing_rates(uow=Depends(get_uow), session=Depends(console_session)):
    return {"items": BillingRateService(uow).list_rates(session.scope, session.tenant_id)}


@router.post("/rates", status_code=201)
def create_billing_rate(
    payload: BillingRateRequest, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    values = payload.model_dump()
    values["effective_from"] = _utc(values["effective_from"])
    values["effective_to"] = _utc(values.get("effective_to"))
    if values["effective_to"] is not None and values["effective_to"] <= values["effective_from"]:
        raise RobotConfigError(
            "BILLING_RATE_INTERVAL_INVALID", "effective_to must be after effective_from"
        )
    return BillingRateService(uow).create_rate(
        session.scope, session.tenant_id, values, session.actor
    )


@router.put("/rates/{rate_id}/close")
def close_billing_rate(
    rate_id: str, uow=Depends(get_uow), session=Depends(console_owner_write_session)
):
    return BillingRateService(uow).close_rate(session.scope, session.tenant_id, rate_id)


@router.get("/charges")
def list_billing_charges(
    period: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    cursor: str | None = None,
    before_cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    uow=Depends(get_uow), session=Depends(console_session),
):
    return BillingQueryService(uow).list_charges(session.scope, period, cursor, before_cursor, limit)


@router.get("/summary")
def billing_summary(
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    uow=Depends(get_uow), session=Depends(console_session),
):
    return BillingQueryService(uow).summary(session.scope, period)


@router.post("/charges/{call_id}/recalculate")
def recalculate_billing_charge(
    call_id: str, request: Request, uow=Depends(get_uow),
    session=Depends(console_owner_write_session),
):
    coordinator = BillingCoordinator(request.app.state.uow_factory, request.app.state.secret_codec)
    refreshed = coordinator.recalculate(uow, session.scope, call_id)
    return charge_view(refreshed)
