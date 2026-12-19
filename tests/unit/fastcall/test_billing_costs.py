import asyncio
import datetime
import unittest
from decimal import Decimal

from fastcall.application.billing import BillingCoordinator
from fastcall.application.billing_costs import BillingCostService
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE
from fastcall_core.infrastructure.crypto import SecretCodec
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel
from fastcall_core.infrastructure.routing_orm import SipTrunkModel, TenantTrunkGrantModel
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from tests.unit.fastcall.test_billing import NOW
from tests.unit.fastcall.test_outbound_repositories import contact_record, task_record


class FakeAgentClient:
    def __init__(self, items):
        self.items = items
        self.calls = []

    async def list_records(self, filters, scope):
        self.calls.append((filters, scope))
        return {"items": self.items, "next_cursor": None}


class BillingCostTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.uow.session.add(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", billing_enabled_at=NOW,
            billing_policy_version=1, billing_currency="CNY", billing_timezone="Asia/Shanghai",
            created_at=NOW, updated_at=NOW,
        ))
        self.task = task_record()
        self.uow.tasks.add(self.task)
        self.uow.contacts.add(contact_record())
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        self.uow.billing.create_rate(
            id="rate-1", organization_id="org_default", tenant_id="tenant_default",
            country_code="MX", number_type="mobile", destination_prefix="+52",
            currency="CNY", unit_price_per_minute=Decimal("0.3"),
            effective_from=NOW, effective_to=None, created_by="test", created_at=NOW, revision=1,
        )
        self.uow.commit()
        codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.coordinator = BillingCoordinator(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), codec, clock=lambda: NOW
        )
        self.coordinator.create_context(
            self.uow, self.uow.calls.get("call_1"), self.task, "+525500000001", True, NOW
        )
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "succeeded"
        call.answered_at = NOW
        call.dial_requested_at = NOW
        call.communication_started_at = NOW
        call.communication_ended_at = NOW + datetime.timedelta(seconds=60)
        call.communication_fact_status = "ready"
        call.communication_fact_version = 1
        self.uow.commit()
        self.coordinator.process_pending()
        self.service = BillingCostService(self.uow, clock=lambda: NOW)

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _cost(self, component="line", basis="reconciled", amount="0.05", currency="CNY", source_ref="invoice-1"):
        return self.service.upsert_cost(DEFAULT_TENANT_SCOPE, {
            "scope_type": "call", "call_id": "call_1", "component": component,
            "basis": basis, "amount": Decimal(amount), "currency": currency,
            "source": "manual", "source_ref": source_ref,
        }, "owner")

    def test_margin_combines_line_and_ai_without_exposing_to_customer(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["customer_amount"]), Decimal("0.30"))
        self.assertEqual(Decimal(result["line_cost"]), Decimal("0.05"))
        self.assertEqual(Decimal(result["ai_cost"]), Decimal("0.02"))
        self.assertEqual(Decimal(result["margin"]), Decimal("0.23"))
        self.assertEqual(result["cost_status"], "estimated")

    def test_missing_cost_is_excluded_and_margin_uses_valid_records(self):
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["margin"]), Decimal("0.30"))
        self.assertEqual(result["cost_status"], "incomplete")
        self.assertIn("line:call_1", result["missing_components"])
        self.assertIn("ai:call_1", result["missing_components"])

    def test_usd_ai_cost_uses_versioned_fx_snapshot(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", currency="USD", source_ref="agent-usd")
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["margin"]), Decimal("0.25"))
        self.assertIn("fx_ai:call_1", result["missing_components"])
        fx = self.service.create_fx(DEFAULT_TENANT_SCOPE, {
            "billing_period": "2026-01", "base_currency": "USD", "quote_currency": "CNY",
            "rate": Decimal("7.0"), "source": "manual-test",
        }, "owner")
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["ai_cost"]), Decimal("0.14"))
        self.assertEqual(Decimal(result["margin"]), Decimal("0.11"))
        entries = self.uow.billing_costs.list_period_entries("org_default", "tenant_default", "2026-01")
        ai = next(entry for entry in entries if entry.component == "ai")
        self.assertEqual(ai.fx_rate_id, fx["fx_rate_id"])

    def test_shared_trunk_actual_cost_is_unallocated(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        self.service.upsert_cost(DEFAULT_TENANT_SCOPE, {
            "scope_type": "trunk_period", "trunk_id": "shared-trunk", "billing_period": "2026-01",
            "component": "line", "basis": "reconciled", "amount": Decimal("1.0"),
            "currency": "CNY", "source": "manual", "source_ref": "shared-invoice",
            "is_complete": False,
        }, "owner")
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["margin"]), Decimal("0.23"))
        self.assertIn("shared_line_allocation", result["missing_components"])

    def test_complete_dedicated_trunk_replaces_line_estimate(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.trunk_id = "route-1"
        self.uow.session.add(SipTrunkModel(
            id="route-1", organization_id="org_default", code="route-a",
            display_name="Route A", provider="test", destination_prefix="1",
            admin_status="enabled", max_concurrent_calls=1, calls_per_minute=60,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(TenantTrunkGrantModel(
            id="grant-1", tenant_id="tenant_default", trunk_id="route-1", status="enabled",
            max_concurrent_calls=1, calls_per_minute=60, next_dial_at=None,
            last_dispatched_at=None, state_version=1, created_at=NOW, updated_at=NOW,
            created_by="test",
        ))
        self.uow.commit()
        self._cost(amount="0.05", basis="estimated")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        self.service.upsert_cost(DEFAULT_TENANT_SCOPE, {
            "scope_type": "trunk_period", "trunk_id": "route-1", "billing_period": "2026-01",
            "component": "line", "basis": "reconciled", "amount": Decimal("0.08"),
            "currency": "CNY", "source": "manual", "source_ref": "dedicated-invoice",
            "coverage_start_at": datetime.datetime(2025, 12, 31, 16), "coverage_end_at": datetime.datetime(2026, 1, 31, 16),
            "is_complete": True, "source_call_count": 1,
        }, "owner")
        charge = self.uow.billing.charge("call_1")
        charge.status = "exception"
        self.uow.commit()
        invalid = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertIsNone(invalid["margin"])
        self.assertIn("line_period_coverage", invalid["missing_components"])
        charge.status = "priced"
        self.uow.commit()
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["line_cost"]), Decimal("0.08"))
        self.assertEqual(Decimal(result["margin"]), Decimal("0.20"))
        self.assertEqual(result["missing_components"], [])

    def test_ai_sync_aggregates_records_without_per_call_requests(self):
        client = FakeAgentClient([
            {"record_id": 1, "call_uuid": "call_1", "total_cost": 0.01},
            {"record_id": 1, "call_uuid": "call_1", "total_cost": 0.01},
            {"record_id": 2, "call_uuid": "call_1", "total_cost": 0.02},
        ])
        service = BillingCostService(self.uow, client, clock=lambda: NOW)
        result = asyncio.run(service.sync_ai(
            DEFAULT_TENANT_SCOPE, NOW - datetime.timedelta(seconds=1), NOW + datetime.timedelta(seconds=61)
        ))
        self.assertEqual(result["synced_call_count"], 1)
        self.assertEqual(len(client.calls), 1)
        entries = self.uow.billing_costs.list_period_entries("org_default", "tenant_default", "2026-01")
        ai = next(entry for entry in entries if entry.component == "ai")
        self.assertEqual(ai.amount, Decimal("0.03"))
        self.assertEqual(ai.basis, "estimated")

    def test_pending_charge_makes_margin_incomplete(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        charge = self.uow.billing.charge("call_1")
        charge.status = "rate_required"
        self.uow.commit()
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertIsNone(result["margin"])
        self.assertIn("charge:call_1", result["missing_components"])

    def test_priced_charge_without_amount_or_currency_is_excluded(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        charge = self.uow.billing.charge("call_1")
        charge.amount_minor = None
        charge.currency = None
        self.uow.commit()
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertIsNone(result["margin"])
        self.assertIn("charge:call_1", result["missing_components"])

    def test_zero_priced_charge_without_currency_counts_as_zero(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        charge = self.uow.billing.charge("call_1")
        charge.amount_minor = 0
        charge.currency = None
        self.uow.commit()
        result = self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["margin"]), Decimal("-0.07"))
        self.assertNotIn("charge:call_1", result["missing_components"])

    def test_incomplete_ai_records_do_not_replace_previous_snapshot(self):
        client = FakeAgentClient([
            {"record_id": 1, "call_uuid": "call_1", "total_cost": 0.01},
            {"record_id": 2, "call_uuid": "call_1", "total_cost": 0.02},
        ])
        service = BillingCostService(self.uow, client, clock=lambda: NOW)
        asyncio.run(service.sync_ai(
            DEFAULT_TENANT_SCOPE, NOW - datetime.timedelta(seconds=1), NOW + datetime.timedelta(seconds=61)
        ))
        partial = FakeAgentClient([
            {"record_id": 1, "call_uuid": "call_1", "total_cost": 0.01},
            {"record_id": 2, "call_uuid": "call_1", "total_cost": None},
        ])
        result = asyncio.run(BillingCostService(self.uow, partial).sync_ai(
            DEFAULT_TENANT_SCOPE, NOW - datetime.timedelta(seconds=1), NOW + datetime.timedelta(seconds=61)
        ))
        self.assertEqual(result["incomplete_call_ids"], ["call_1"])
        entries = self.uow.billing_costs.list_period_entries("org_default", "tenant_default", "2026-01")
        ai = next(entry for entry in entries if entry.component == "ai")
        self.assertEqual(ai.amount, Decimal("0.03"))

    def test_short_trunk_coverage_is_rejected(self):
        self.uow.session.add(SipTrunkModel(
            id="route-1", organization_id="org_default", code="route-a",
            display_name="Route A", provider="test", destination_prefix="1",
            admin_status="enabled", max_concurrent_calls=1, calls_per_minute=60,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(TenantTrunkGrantModel(
            id="grant-1", tenant_id="tenant_default", trunk_id="route-1", status="enabled",
            max_concurrent_calls=1, calls_per_minute=60, next_dial_at=None,
            last_dispatched_at=None, state_version=1, created_at=NOW, updated_at=NOW,
            created_by="test",
        ))
        self.uow.commit()
        with self.assertRaisesRegex(Exception, "Complete coverage"):
            self.service.upsert_cost(DEFAULT_TENANT_SCOPE, {
                "scope_type": "trunk_period", "trunk_id": "route-1", "billing_period": "2026-01",
                "component": "line", "basis": "reconciled", "amount": Decimal("0.08"),
                "currency": "CNY", "source": "manual", "source_ref": "short-invoice",
                "coverage_start_at": datetime.datetime(2026, 1, 1),
                "coverage_end_at": datetime.datetime(2026, 1, 2),
                "is_complete": True, "source_call_count": 1,
            }, "owner")

    def test_cost_update_clears_materialized_fx(self):
        self._cost(amount="0.05")
        self._cost(component="ai", basis="estimated", amount="0.02", source_ref="agent-1")
        self.service.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self._cost(amount="0.06", source_ref="invoice-2")
        entries = self.uow.billing_costs.list_period_entries("org_default", "tenant_default", "2026-01")
        line = next(entry for entry in entries if entry.component == "line")
        self.assertIsNone(line.reporting_amount)
        self.assertIsNone(line.fx_rate_id)

    def test_same_manual_source_with_different_amount_is_conflict(self):
        self._cost(amount="0.05")
        with self.assertRaisesRegex(Exception, "different amount"):
            self._cost(amount="0.06")


if __name__ == "__main__":
    unittest.main()
