from sqlalchemy import func, select

from fastcall_core.infrastructure.outbound_orm import OutboundCallModel
from fastcall_core.infrastructure.routing_orm import SipTrunkModel, TenantTrunkGrantModel
from fastcall.infrastructure.billing_cost_orm import BillingCostEntryModel, BillingFxRateModel
from fastcall.infrastructure.billing_orm import CallChargeModel


class SqlAlchemyBillingCostRepository:
    def __init__(self, session):
        self.session = session

    def create_entry(self, **values):
        entry = BillingCostEntryModel(**values)
        self.session.add(entry)
        self.session.flush()
        return entry

    def entry_for_update(self, entry_key):
        return self.session.execute(
            select(BillingCostEntryModel)
            .where(BillingCostEntryModel.entry_key == entry_key)
            .with_for_update()
        ).scalar_one_or_none()

    def entry_by_source(self, organization_id, source, source_ref):
        return self.session.execute(
            select(BillingCostEntryModel).where(
                BillingCostEntryModel.organization_id == organization_id,
                BillingCostEntryModel.source == source,
                BillingCostEntryModel.source_ref == source_ref,
            )
        ).scalar_one_or_none()

    def list_period_entries(self, organization_id, tenant_id, period):
        return list(self.session.execute(
            select(BillingCostEntryModel).where(
                BillingCostEntryModel.organization_id == organization_id,
                BillingCostEntryModel.billing_period == period,
                (BillingCostEntryModel.tenant_id == tenant_id)
                | BillingCostEntryModel.tenant_id.is_(None),
            )
        ).scalars())

    def list_period_charges(self, organization_id, tenant_id, period):
        return list(self.session.execute(
            select(CallChargeModel).where(
                CallChargeModel.organization_id == organization_id,
                CallChargeModel.tenant_id == tenant_id,
                CallChargeModel.billing_period == period,
                CallChargeModel.billing_eligible.is_(True),
            )
        ).scalars())

    def list_charges_for_sync(self, organization_id, tenant_id, start_at, end_at):
        return list(self.session.execute(
            select(CallChargeModel).where(
                CallChargeModel.organization_id == organization_id,
                CallChargeModel.tenant_id == tenant_id,
                CallChargeModel.billing_eligible.is_(True),
                CallChargeModel.communication_started_at.is_not(None),
                CallChargeModel.communication_started_at >= start_at,
                CallChargeModel.communication_started_at < end_at,
            )
        ).scalars())

    def trunk_for_update(self, trunk_id, organization_id):
        return self.session.execute(
            select(SipTrunkModel)
            .where(SipTrunkModel.id == trunk_id, SipTrunkModel.organization_id == organization_id)
            .with_for_update()
        ).scalar_one_or_none()

    def trunk_tenant_ids(self, trunk_id, organization_id):
        return set(self.session.execute(
            select(TenantTrunkGrantModel.tenant_id)
            .join(SipTrunkModel, SipTrunkModel.id == TenantTrunkGrantModel.trunk_id)
            .where(
                TenantTrunkGrantModel.trunk_id == trunk_id,
                TenantTrunkGrantModel.status == "enabled",
                SipTrunkModel.organization_id == organization_id,
            )
        ).scalars())

    def list_complete_trunk_overlaps(self, trunk_id, start_at, end_at, exclude_id=None):
        conditions = [
            BillingCostEntryModel.trunk_id == trunk_id,
            BillingCostEntryModel.is_complete.is_(True),
            BillingCostEntryModel.coverage_start_at < end_at,
            BillingCostEntryModel.coverage_end_at > start_at,
        ]
        if exclude_id:
            conditions.append(BillingCostEntryModel.id != exclude_id)
        return list(self.session.execute(
            select(BillingCostEntryModel).where(*conditions)
        ).scalars())

    def count_trunk_calls(self, trunk_id, organization_id, tenant_id, start_at, end_at):
        return self.session.execute(
            select(func.count(CallChargeModel.call_id))
            .join(OutboundCallModel, OutboundCallModel.id == CallChargeModel.call_id)
            .where(
                OutboundCallModel.trunk_id == trunk_id,
                OutboundCallModel.organization_id == organization_id,
                OutboundCallModel.tenant_id == tenant_id,
                OutboundCallModel.communication_started_at >= start_at,
                OutboundCallModel.communication_started_at < end_at,
                CallChargeModel.billing_eligible.is_(True),
            )
        ).scalar_one()

    def trunk_tenant_count(self, trunk_id):
        return self.session.execute(
            select(func.count(TenantTrunkGrantModel.id)).where(
                TenantTrunkGrantModel.trunk_id == trunk_id,
                TenantTrunkGrantModel.status == "enabled",
            )
        ).scalar_one()

    def create_fx(self, **values):
        rate = BillingFxRateModel(**values)
        self.session.add(rate)
        self.session.flush()
        return rate

    def latest_fx(self, organization_id, period, base, quote):
        return self.session.execute(
            select(BillingFxRateModel)
            .where(
                BillingFxRateModel.organization_id == organization_id,
                BillingFxRateModel.billing_period == period,
                BillingFxRateModel.base_currency == base,
                BillingFxRateModel.quote_currency == quote,
            )
            .order_by(BillingFxRateModel.version.desc())
            .limit(1)
        ).scalar_one_or_none()

    def list_charges_missing_reporting(self, organization_id, tenant_id, period):
        return list(self.session.execute(
            select(CallChargeModel).where(
                CallChargeModel.organization_id == organization_id,
                CallChargeModel.tenant_id == tenant_id,
                CallChargeModel.billing_period == period,
                CallChargeModel.status == "priced",
                CallChargeModel.reporting_amount.is_(None),
            )
        ).scalars())
