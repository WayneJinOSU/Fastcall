from sqlalchemy import case, func, select

from fastcall_core.domain.calls import ACTIVE_CALL_STATUSES
from fastcall_core.infrastructure.outbound_orm import CallEventModel, OutboundCallModel
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall.infrastructure.billing_orm import BillingRateModel, CallChargeModel


class SqlAlchemyBillingRepository:
    def __init__(self, session):
        self.session = session

    def tenant_for_update(self, tenant_id, organization_id):
        return self.session.execute(
            select(TenantModel)
            .where(TenantModel.id == tenant_id, TenantModel.organization_id == organization_id)
            .with_for_update()
        ).scalar_one_or_none()

    def tenant(self, tenant_id, organization_id):
        return self.session.execute(
            select(TenantModel).where(
                TenantModel.id == tenant_id,
                TenantModel.organization_id == organization_id,
            )
        ).scalar_one_or_none()

    def list_active_calls_without_charge(self, organization_id, tenant_id):
        return list(self.session.execute(
            select(OutboundCallModel)
            .outerjoin(CallChargeModel, CallChargeModel.call_id == OutboundCallModel.id)
            .where(
                OutboundCallModel.organization_id == organization_id,
                OutboundCallModel.tenant_id == tenant_id,
                OutboundCallModel.status.in_(
                    tuple(status.value for status in ACTIVE_CALL_STATUSES)
                ),
                CallChargeModel.call_id.is_(None),
            )
            .order_by(OutboundCallModel.created_at, OutboundCallModel.id)
        ).scalars())

    def create_charge(self, **values):
        charge = CallChargeModel(**values)
        self.session.add(charge)
        self.session.flush()
        return charge

    def charge(self, call_id, organization_id=None, tenant_id=None):
        conditions = [CallChargeModel.call_id == call_id]
        if organization_id is not None:
            conditions.append(CallChargeModel.organization_id == organization_id)
        if tenant_id is not None:
            conditions.append(CallChargeModel.tenant_id == tenant_id)
        return self.session.execute(
            select(CallChargeModel).where(*conditions).execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def charge_for_update(self, call_id, organization_id=None, tenant_id=None):
        conditions = [CallChargeModel.call_id == call_id]
        if organization_id is not None:
            conditions.append(CallChargeModel.organization_id == organization_id)
        if tenant_id is not None:
            conditions.append(CallChargeModel.tenant_id == tenant_id)
        return self.session.execute(
            select(CallChargeModel).where(*conditions).with_for_update()
        ).scalar_one_or_none()

    def list_pending_call_ids(self, after_id=None, limit=50):
        conditions = [
            CallChargeModel.billing_eligible.is_(True),
            CallChargeModel.status.in_(("in_progress", "fact_pending", "rate_required")),
            OutboundCallModel.status.in_(("succeeded", "failed", "cancelled", "unknown")),
        ]
        if after_id is not None:
            conditions.append(CallChargeModel.call_id > after_id)
        return list(self.session.execute(
            select(CallChargeModel.call_id)
            .join(OutboundCallModel, OutboundCallModel.id == CallChargeModel.call_id)
            .where(*conditions)
            .order_by(CallChargeModel.call_id)
            .limit(limit)
        ).scalars())

    def list_fact_changed_call_ids(self, after_id=None, limit=50):
        conditions = [
            CallChargeModel.billing_eligible.is_(True),
            CallChargeModel.status.in_(("priced", "not_billable")),
            CallChargeModel.source_fact_version != OutboundCallModel.communication_fact_version,
            OutboundCallModel.status.in_(("succeeded", "failed", "cancelled", "unknown")),
        ]
        if after_id is not None:
            conditions.append(CallChargeModel.call_id > after_id)
        return list(self.session.execute(
            select(CallChargeModel.call_id)
            .join(OutboundCallModel, OutboundCallModel.id == CallChargeModel.call_id)
            .where(*conditions)
            .order_by(CallChargeModel.call_id)
            .limit(limit)
        ).scalars())

    def has_processed_answer(self, call_id):
        return self.session.execute(
            select(CallEventModel.id)
            .where(
                CallEventModel.call_id == call_id,
                CallEventModel.source == "freeswitch",
                CallEventModel.event_type == "CHANNEL_ANSWER",
                CallEventModel.process_status == "processed",
            )
            .limit(1)
        ).scalar_one_or_none() is not None

    def create_rate(self, **values):
        rate = BillingRateModel(**values)
        self.session.add(rate)
        self.session.flush()
        return rate

    def rate_for_update(self, rate_id, organization_id, tenant_id):
        return self.session.execute(
            select(BillingRateModel)
            .where(
                BillingRateModel.id == rate_id,
                BillingRateModel.organization_id == organization_id,
                BillingRateModel.tenant_id == tenant_id,
            )
            .with_for_update()
        ).scalar_one_or_none()

    def list_rates(self, organization_id, tenant_id, at=None):
        conditions = [
            BillingRateModel.organization_id == organization_id,
            BillingRateModel.tenant_id == tenant_id,
        ]
        if at is not None:
            conditions.extend([
                BillingRateModel.effective_from <= at,
                (BillingRateModel.effective_to.is_(None) | (BillingRateModel.effective_to > at)),
            ])
        return list(self.session.execute(
            select(BillingRateModel).where(*conditions).order_by(
                BillingRateModel.country_code,
                BillingRateModel.destination_prefix,
                BillingRateModel.number_type,
                BillingRateModel.effective_from,
            )
        ).scalars())

    def list_overlapping_rates(self, organization_id, tenant_id, prefix, number_type, start, end):
        conditions = [
            BillingRateModel.organization_id == organization_id,
            BillingRateModel.tenant_id == tenant_id,
            BillingRateModel.destination_prefix == prefix,
            BillingRateModel.number_type == number_type,
            BillingRateModel.effective_to.is_(None) | (BillingRateModel.effective_to > start),
        ]
        if end is not None:
            conditions.append(BillingRateModel.effective_from < end)
        return list(self.session.execute(
            select(BillingRateModel).where(*conditions)
        ).scalars())

    def list_charges(self, organization_id, tenant_id, period=None, after=None, before=None, limit=50):
        conditions = [
            CallChargeModel.organization_id == organization_id,
            CallChargeModel.tenant_id == tenant_id,
            CallChargeModel.status != "in_progress",
        ]
        if period:
            conditions.append(CallChargeModel.billing_period == period)
        if after:
            conditions.append(CallChargeModel.call_id > after)
        if before:
            conditions.append(CallChargeModel.call_id < before)
        order = CallChargeModel.call_id.desc() if before else CallChargeModel.call_id
        return list(self.session.execute(
            select(CallChargeModel)
            .where(*conditions)
            .order_by(order)
            .limit(limit + 1)
        ).scalars())

    def count_charges(self, organization_id, tenant_id, period=None):
        conditions = [
            CallChargeModel.organization_id == organization_id,
            CallChargeModel.tenant_id == tenant_id,
            CallChargeModel.status != "in_progress",
        ]
        if period:
            conditions.append(CallChargeModel.billing_period == period)
        return self.session.execute(
            select(func.count(CallChargeModel.call_id)).where(*conditions)
        ).scalar_one()
    def summary(self, organization_id, tenant_id, period):
        row = self.session.execute(
            select(
                func.coalesce(func.sum(CallChargeModel.billable_seconds), 0),
                func.coalesce(func.sum(CallChargeModel.amount_minor), 0),
                func.count(CallChargeModel.call_id),
                func.coalesce(func.sum(case(
                    (CallChargeModel.status.in_(("fact_pending", "rate_required", "exception")), 1),
                    else_=0,
                )), 0),
            )
            .where(
                CallChargeModel.organization_id == organization_id,
                CallChargeModel.tenant_id == tenant_id,
                CallChargeModel.billing_period == period,
                CallChargeModel.status != "in_progress",
            )
        ).one()
        return {
            "billable_seconds": int(row[0]),
            "amount_minor": int(row[1]),
            "charge_count": int(row[2]),
            "pending_count": int(row[3]),
        }
