import datetime
import unittest
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.application.billing_costs import BillingCostService
from fastcall.application.line_costs import LineCostEstimateService, SupplierCostRateService
from fastcall.domain.line_costs import calculate_line_cost
from fastcall_core.infrastructure.crypto import SecretCodec
from fastcall_core.infrastructure.orm import Base, RobotConfigAuditLogModel
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.routing_orm import SipTrunkModel
from fastcall.infrastructure.line_cost_orm import SupplierCostRateVersionModel
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class LineCostTests(unittest.TestCase):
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
            billing_policy_version=1, billing_currency="EUR", billing_timezone="Asia/Shanghai",
            created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.add(SipTrunkModel(
            id="trunk-1", organization_id="org_default", code="12voip", display_name="12voip",
            provider="12voip", destination_prefix="+", admin_status="enabled",
            max_concurrent_calls=10, calls_per_minute=60, state_version=1,
            created_at=NOW, updated_at=NOW,
        ))
        self.task = task_record()
        self.uow.tasks.add(self.task)
        self.uow.contacts.add(contact_record())
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.trunk_id = "trunk-1"
        from fastcall.application.billing import BillingCoordinator
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        BillingCoordinator(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), self.codec, clock=lambda: NOW,
        ).create_context(self.uow, call, self.task, "+525500000001", True, NOW)
        self.uow.commit()
        self.service = LineCostEstimateService(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), self.codec, clock=lambda: NOW,
        )

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _rate(self, prefix="+52", number_type="mobile", cost="0.020000", minimum=60, increment=60):
        return SupplierCostRateService(self.uow, clock=lambda: NOW).create_rate(DEFAULT_TENANT_SCOPE, {
            "trunk_id": "trunk-1", "country_code": "MX", "number_type": number_type,
            "destination_prefix": prefix, "currency": "EUR", "unit_cost_per_minute": Decimal(cost),
            "connection_fee": Decimal("0.039000"), "minimum_billable_seconds": minimum,
            "billing_increment_seconds": increment,
            "effective_from": NOW - datetime.timedelta(days=1), "effective_to": None,
        }, "owner")

    def _finalize(self, seconds, answered=True):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "succeeded"
        call.ringing_at = NOW
        call.answered_at = NOW if answered else None
        call.communication_started_at = NOW if answered else None
        call.communication_ended_at = NOW + datetime.timedelta(seconds=seconds) if answered else None
        call.communication_fact_status = "ready"
        call.communication_fact_version = 1
        charge = self.uow.billing.charge("call_1")
        charge.status = "priced"
        if not answered:
            charge.reason_code = "UNANSWERED"
        self.uow.commit()

    def test_grid_minimum_rounds_seconds_and_charges_connection_once(self):
        rate = SimpleNamespace(
            unit_cost_per_minute=Decimal("0.020000"), connection_fee=Decimal("0.039000"),
            minimum_billable_seconds=60, billing_increment_seconds=60,
        )
        for seconds, charged in ((0, 60), (1, 60), (59, 60), (60, 60), (61, 120)):
            with self.subTest(seconds=seconds):
                result = calculate_line_cost(rate, seconds * 1_000_000)
                self.assertEqual(result["charged_seconds"], charged)
                self.assertEqual(result["amount"], Decimal("0.059") if charged == 60 else Decimal("0.079"))

    def test_estimates_and_persists_complete_supplier_rule_snapshot(self):
        rate = self._rate()
        self._finalize(61)
        self.assertEqual(self.service.process_pending(), 1)
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.status, "estimated")
        self.assertEqual(estimate.actual_seconds, 61)
        self.assertEqual(estimate.charged_seconds, 120)
        self.assertEqual(estimate.amount, Decimal("0.079000"))
        self.assertEqual(estimate.rate_version_id, rate["rate_version_id"])
        self.assertLessEqual(len(rate["rate_version_id"]), 40)
        self.assertEqual(estimate.minimum_billable_seconds, 60)
        self.assertEqual(estimate.billing_increment_seconds, 60)
        self.assertEqual(estimate.revision, 1)

    def test_missing_rate_recovers_without_changing_existing_estimates(self):
        self._finalize(60)
        self.service.process_pending()
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.status, "rate_required")
        self.assertIsNotNone(estimate.next_attempt_at)
        rate = self._rate()
        self.service.clock = lambda: NOW + datetime.timedelta(minutes=5)
        self.service.process_pending()
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.amount, Decimal("0.059000"))
        rate = self._rate(prefix="+525", cost="0.100000", minimum=60, increment=60)
        self.service.process_pending()
        self.assertEqual(self.uow.line_costs.estimate("call_1").amount, Decimal("0.059000"))
        result = self.service.recalculate(
            self.uow, DEFAULT_TENANT_SCOPE, "call_1", 1, "supplier price correction", "owner",
        )
        self.assertEqual(result["revision"], 2)
        self.assertEqual(result["amount"], "0.139000")
        audit = self.uow.session.query(RobotConfigAuditLogModel).filter_by(
            action="line_cost_estimate.recalculate"
        ).one()
        self.assertEqual(audit.detail_json["old"]["amount"], "0.059000")
        self.assertEqual(audit.detail_json["new"]["amount"], "0.139000")
        self.assertEqual(audit.detail_json["reason"], "supplier price correction")
        self.assertEqual(result["rate_version_id"], rate["rate_version_id"])

    def test_zero_second_answer_and_unanswered_are_different(self):
        self._rate()
        self._finalize(0)
        self.service.process_pending()
        self.assertEqual(self.uow.line_costs.estimate("call_1").amount, Decimal("0.059000"))
        charge = self.uow.billing.charge("call_1")
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.communication_started_at = None
        call.communication_ended_at = None
        call.answered_at = None
        call.unanswered_confirmed_at = NOW
        charge.reason_code = "UNANSWERED"
        call.communication_fact_version = 2
        estimate = self.uow.line_costs.estimate("call_1")
        estimate.status = "fact_pending"
        self.uow.commit()
        self.service.process_pending()
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.amount, Decimal("0"))
        self.assertIsNone(estimate.currency)

    def test_history_requires_explicit_owner_backfill(self):
        self._finalize(60)
        charge = self.uow.billing.charge("call_1")
        charge.created_at = NOW - datetime.timedelta(days=1)
        self.uow.commit()
        self.assertEqual(self.service.process_pending(), 0)
        self.assertIsNone(self.uow.line_costs.estimate("call_1"))
        result = self.service.recalculate(
            self.uow, DEFAULT_TENANT_SCOPE, "call_1", 0, "approved historical backfill", "owner",
        )
        self.assertEqual(result["status"], "rate_required")
        self._rate()
        self.service.clock = lambda: NOW + datetime.timedelta(minutes=5)
        self.service.process_pending()
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.amount, Decimal("0.059000"))
        self.assertEqual(estimate.revision, 1)

    def test_no_channel_fact_is_not_applicable(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "failed"
        self.uow.commit()
        self.service.process_pending()
        self.assertEqual(self.uow.line_costs.estimate("call_1").status, "not_applicable")

    def test_new_estimate_uses_period_fx_and_recalculates_reporting_snapshot(self):
        self._rate()
        self._finalize(60)
        charge = self.uow.billing.charge("call_1")
        charge.amount_minor = 0
        charge.currency = "EUR"
        self.uow.commit()
        self.service.process_pending()
        costs = BillingCostService(self.uow)
        costs.create_fx(DEFAULT_TENANT_SCOPE, {
            "billing_period": "2026-01", "base_currency": "EUR", "quote_currency": "CNY",
            "rate": Decimal("7"), "source": "test",
        }, "owner")
        result = costs.margin(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(Decimal(result["line_cost"]), Decimal("0.413000"))
        self.assertEqual(Decimal(result["margin"]), Decimal("-0.413000"))
        costs.create_fx(DEFAULT_TENANT_SCOPE, {
            "billing_period": "2026-01", "base_currency": "EUR", "quote_currency": "CNY",
            "rate": Decimal("8"), "source": "test-new",
        }, "owner")
        result = costs.margin(DEFAULT_TENANT_SCOPE, "2026-01", recalculate=True)
        self.assertEqual(Decimal(result["line_cost"]), Decimal("0.472000"))
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.reporting_currency, "CNY")
        self.assertEqual(estimate.reporting_amount, Decimal("0.472000"))

    def test_fact_change_marks_stale_without_reusing_frozen_amount(self):
        self._rate()
        self._finalize(60)
        self.service.process_pending()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.communication_ended_at = NOW + datetime.timedelta(seconds=90)
        call.communication_fact_version = 2
        self.uow.commit()
        self.service.process_pending()
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.status, "stale")
        self.assertEqual(estimate.amount, Decimal("0.059000"))
        self.assertEqual(estimate.revision, 1)
        self.uow.session.query(SupplierCostRateVersionModel).delete()
        with self.assertRaises(RobotConfigError) as raised:
            self.service.recalculate(
                self.uow, DEFAULT_TENANT_SCOPE, "call_1", 1, "retry without a rate", "owner",
            )
        self.assertEqual(raised.exception.code, "LINE_COST_RECALCULATION_INCOMPLETE")
        estimate = self.uow.line_costs.estimate("call_1")
        self.assertEqual(estimate.status, "stale")
        self.assertEqual(estimate.revision, 1)
        self.assertEqual(estimate.amount, Decimal("0.059000"))


if __name__ == "__main__":
    unittest.main()
