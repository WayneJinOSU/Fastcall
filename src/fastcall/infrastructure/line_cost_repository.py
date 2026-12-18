from sqlalchemy import func, select

from fastcall_core.infrastructure.outbound_orm import OutboundCallModel
from fastcall_core.infrastructure.routing_orm import SipTrunkModel
from fastcall.infrastructure.billing_orm import CallChargeModel
from fastcall.infrastructure.line_cost_orm import (
    CallLineCostEstimateModel, LineCostEstimationStateModel, SupplierCostRateVersionModel,
)


FINAL_CALL_STATUSES = ("succeeded", "failed", "cancelled", "unknown")


class SqlAlchemyLineCostRepository:
    def __init__(self, session):
        self.session = session

    def trunk_for_update(self, trunk_id, organization_id):
        return self.session.execute(
            select(SipTrunkModel).where(
                SipTrunkModel.id == trunk_id,
                SipTrunkModel.organization_id == organization_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def create_rate(self, **values):
        rate = SupplierCostRateVersionModel(**values)
        self.session.add(rate)
        self.session.flush()
        return rate

    def rate(self, rate_id, organization_id):
        return self.session.execute(
            select(SupplierCostRateVersionModel).where(
                SupplierCostRateVersionModel.id == rate_id,
                SupplierCostRateVersionModel.organization_id == organization_id,
            )
        ).scalar_one_or_none()

    def rate_for_update(self, rate_id, organization_id):
        return self.session.execute(
            select(SupplierCostRateVersionModel).where(
                SupplierCostRateVersionModel.id == rate_id,
                SupplierCostRateVersionModel.organization_id == organization_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def list_rates(self, organization_id, trunk_id=None, at=None):
        conditions = [SupplierCostRateVersionModel.organization_id == organization_id]
        if trunk_id:
            conditions.append(SupplierCostRateVersionModel.trunk_id == trunk_id)
        if at is not None:
            conditions.extend([
                SupplierCostRateVersionModel.effective_from <= at,
                (SupplierCostRateVersionModel.effective_to.is_(None))
                | (SupplierCostRateVersionModel.effective_to > at),
            ])
        return list(self.session.execute(
            select(SupplierCostRateVersionModel).where(*conditions).order_by(
                SupplierCostRateVersionModel.trunk_id,
                SupplierCostRateVersionModel.destination_prefix,
                SupplierCostRateVersionModel.number_type,
                SupplierCostRateVersionModel.effective_from,
            )
        ).scalars())

    def list_overlapping_rates(self, organization_id, trunk_id, prefix, number_type, start, end):
        return list(self.session.execute(
            select(SupplierCostRateVersionModel).where(
                SupplierCostRateVersionModel.organization_id == organization_id,
                SupplierCostRateVersionModel.trunk_id == trunk_id,
                SupplierCostRateVersionModel.destination_prefix == prefix,
                SupplierCostRateVersionModel.number_type == number_type,
                SupplierCostRateVersionModel.effective_to.is_(None)
                | (SupplierCostRateVersionModel.effective_to > start),
                SupplierCostRateVersionModel.effective_from < end if end else True,
            )
        ).scalars())

    def create_estimate(self, **values):
        estimate = CallLineCostEstimateModel(**values)
        self.session.add(estimate)
        self.session.flush()
        return estimate

    def estimate(self, call_id, organization_id=None, tenant_id=None):
        conditions = [CallLineCostEstimateModel.call_id == call_id]
        if organization_id is not None:
            conditions.append(CallLineCostEstimateModel.organization_id == organization_id)
        if tenant_id is not None:
            conditions.append(CallLineCostEstimateModel.tenant_id == tenant_id)
        return self.session.execute(
            select(CallLineCostEstimateModel).where(*conditions).execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def estimate_for_update(self, call_id):
        return self.session.execute(
            select(CallLineCostEstimateModel).where(
                CallLineCostEstimateModel.call_id == call_id
            ).with_for_update()
        ).scalar_one_or_none()

    def list_estimates(self, organization_id, tenant_id, period=None, after=None, limit=50):
        conditions = [
            CallLineCostEstimateModel.organization_id == organization_id,
            CallLineCostEstimateModel.tenant_id == tenant_id,
        ]
        if period:
            conditions.append(CallLineCostEstimateModel.billing_period == period)
        if after:
            conditions.append(CallLineCostEstimateModel.call_id > after)
        return list(self.session.execute(
            select(CallLineCostEstimateModel).where(*conditions)
            .order_by(CallLineCostEstimateModel.call_id).limit(limit + 1)
        ).scalars())

    def count_estimates(self, organization_id, tenant_id, period=None):
        conditions = [
            CallLineCostEstimateModel.organization_id == organization_id,
            CallLineCostEstimateModel.tenant_id == tenant_id,
        ]
        if period:
            conditions.append(CallLineCostEstimateModel.billing_period == period)
        return self.session.execute(
            select(func.count(CallLineCostEstimateModel.call_id)).where(*conditions)
        ).scalar_one()

    def estimation_enabled_at(self, now):
        state = self.session.get(LineCostEstimationStateModel, 1)
        if state is None:
            state = LineCostEstimationStateModel(id=1, enabled_at=now)
            self.session.add(state)
            self.session.flush()
        return state.enabled_at

    def list_estimates_for_calls(self, organization_id, tenant_id, call_ids):
        if not call_ids:
            return []
        return list(self.session.execute(
            select(CallLineCostEstimateModel).where(
                CallLineCostEstimateModel.organization_id == organization_id,
                CallLineCostEstimateModel.tenant_id == tenant_id,
                CallLineCostEstimateModel.call_id.in_(call_ids),
            )
        ).scalars())

    def list_pending_call_ids(self, now, enabled_at, after_id=None, limit=50):
        changed = (
            CallLineCostEstimateModel.source_fact_version
            != OutboundCallModel.communication_fact_version
        )
        period_changed = (
            func.coalesce(CallLineCostEstimateModel.billing_period, "")
            != func.coalesce(CallChargeModel.billing_period, "")
        )
        retryable = (
            CallLineCostEstimateModel.status.in_(("fact_pending", "rate_required"))
            & (CallLineCostEstimateModel.next_attempt_at.is_not(None))
            & (CallLineCostEstimateModel.next_attempt_at <= now)
        )
        conditions = [
            CallChargeModel.billing_eligible.is_(True),
            CallChargeModel.eligibility_source == "dial_reservation",
            OutboundCallModel.status.in_(FINAL_CALL_STATUSES),
            CallChargeModel.organization_id == OutboundCallModel.organization_id,
            CallChargeModel.tenant_id == OutboundCallModel.tenant_id,
            (
                (
                    CallLineCostEstimateModel.call_id.is_(None)
                    & (CallChargeModel.created_at >= enabled_at)
                )
                | ((CallLineCostEstimateModel.status.not_in(("stale", "exception"))) & (changed | retryable | period_changed))
            ),
        ]
        if after_id:
            conditions.append(CallChargeModel.call_id > after_id)
        return list(self.session.execute(
            select(CallChargeModel.call_id)
            .join(OutboundCallModel, OutboundCallModel.id == CallChargeModel.call_id)
            .outerjoin(
                CallLineCostEstimateModel,
                CallLineCostEstimateModel.call_id == CallChargeModel.call_id,
            )
            .where(*conditions).order_by(CallChargeModel.call_id).limit(limit)
        ).scalars())
