import datetime
import unittest
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.application.billing import BillingCoordinator, BillingQueryService, BillingRateService
from fastcall.application.pagination import encode_cursor
from fastcall.domain.billing import amount_minor, select_rate
from fastcall_core.infrastructure.crypto import SecretCodec
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel, OutboundTaskModel, TaskContactModel
from fastcall_core.infrastructure.tenant_orm import TenantModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class BillingTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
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
        self.uow.commit()
        self.coordinator = BillingCoordinator(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), self.codec, clock=lambda: NOW
        )
        self.coordinator.create_context(
            self.uow, self.uow.calls.get("call_1"), self.task, "+525500000001", True, NOW
        )
        self.uow.commit()

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _rate(self, prefix="+52", number_type="mobile", price="0.300000", effective_from=None):
        self.uow.billing.create_rate(
            id=f"rate-{prefix}-{number_type}", organization_id="org_default",
            tenant_id="tenant_default", country_code="MX", number_type=number_type,
            destination_prefix=prefix, currency="CNY", unit_price_per_minute=Decimal(price),
            effective_from=effective_from or NOW - datetime.timedelta(days=1),
            effective_to=None, created_by="test", created_at=NOW, revision=1,
        )
        self.uow.commit()

    def _finalize(self, seconds, *, status="ready", answered=True):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "succeeded"
        call.answered_at = NOW if answered else None
        call.communication_started_at = NOW if answered else None
        call.communication_ended_at = NOW + datetime.timedelta(seconds=seconds) if answered else None
        call.communication_fact_status = status
        call.communication_fact_version = 1
        self.uow.commit()

    def test_country_mobile_rate_prices_actual_seconds(self):
        self._rate()
        self._finalize(61)
        self.assertEqual(self.coordinator.process_pending(), 1)
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.status, "priced")
        self.assertEqual(charge.billable_seconds, 61)
        self.assertEqual(charge.amount_minor, 31)
        self.assertEqual(charge.country_code, "MX")
        self.assertEqual(charge.number_type, "mobile")
        self.assertEqual(charge.billing_period, "2026-01")
        self.assertEqual(charge.source_fact_version, 1)

    def test_query_returns_total_and_previous_cursor(self):
        self._rate()
        self._finalize(60)
        self.coordinator.process_pending()
        contact = self.uow.session.get(TaskContactModel, "contact_1")
        contact.status = "pending"
        contact.active_call_id = None
        self.uow.session.get(OutboundTaskModel, "task_1").status = "running"
        self.uow.commit()
        self.uow.calls.reserve("contact_1", "call_2", "origin_2", NOW, NOW)
        self.coordinator.create_context(
            self.uow, self.uow.calls.get("call_2"), self.task, "+525500000001", True, NOW
        )
        call = self.uow.session.get(OutboundCallModel, "call_2")
        call.status = "succeeded"
        self.uow.commit()
        self.coordinator.process_pending()
        query = BillingQueryService(self.uow)
        first = query.list_charges(DEFAULT_TENANT_SCOPE, "2026-01", limit=1)
        self.assertEqual(first["total"], 2)
        self.assertIsNotNone(first["next_cursor"])
        self.assertIsNone(first["previous_cursor"])
        second = query.list_charges(DEFAULT_TENANT_SCOPE, "2026-01", cursor=first["next_cursor"], limit=1)
        self.assertEqual(second["items"][0]["call_id"], "call_2")
        self.assertIsNotNone(second["previous_cursor"])
        previous = query.list_charges(
            DEFAULT_TENANT_SCOPE, "2026-01", before_cursor=second["previous_cursor"], limit=1
        )
        self.assertEqual(previous["items"][0]["call_id"], "call_1")
        self.assertEqual(previous["total"], 2)
        empty = query.list_charges(
            DEFAULT_TENANT_SCOPE, "2026-01",
            before_cursor=encode_cursor({
                "resource": "call_charges", "scope": "tenant:tenant_default", "period": "2026-01",
            }, ["call_0"]),
            limit=1,
        )
        self.assertEqual(empty["items"], [])
        self.assertIsNotNone(empty["previous_cursor"])

    def test_answered_zero_seconds_is_free(self):
        self._rate()
        self._finalize(0)
        self.coordinator.process_pending()
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.status, "priced")
        self.assertEqual(charge.billable_seconds, 0)
        self.assertEqual(charge.amount_minor, 0)

    def test_unanswered_is_zero_without_rate(self):
        self._finalize(0, answered=False)
        self.assertEqual(self.coordinator.process_pending(), 1)
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.status, "priced")
        self.assertEqual(charge.amount_minor, 0)
        self.assertEqual(charge.reason_code, "UNANSWERED")
        self.assertEqual(charge.currency, "CNY")

    def test_missing_rate_can_be_supplied_later_without_changing_call(self):
        self._finalize(59)
        self.assertEqual(self.coordinator.process_pending(), 0)
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.status, "rate_required")
        self.assertEqual(charge.billing_period, "2026-01")
        self.assertIsNone(charge.amount_minor)
        pending = BillingQueryService(self.uow).summary(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(pending["pending_count"], 1)
        call = self.uow.session.get(OutboundCallModel, "call_1")
        self.assertEqual(call.status, "succeeded")

        self._rate()
        self.assertEqual(self.coordinator.process_pending(), 1)
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.status, "priced")
        self.assertEqual(charge.amount_minor, 30)

    def test_priced_snapshot_is_not_changed_by_new_rate(self):
        self._rate()
        self._finalize(60)
        self.coordinator.process_pending()
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.amount_minor, 30)
        self._rate(prefix="+525", price="0.900000")
        self.coordinator.process_pending()
        self.assertEqual(self.uow.billing.charge("call_1").amount_minor, 30)

    def test_changed_fact_after_pricing_requires_review(self):
        self._rate()
        self._finalize(60)
        self.coordinator.process_pending()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.communication_ended_at = NOW + datetime.timedelta(seconds=90)
        call.communication_fact_version = 2
        self.uow.commit()
        self.coordinator.process_pending()
        charge = self.uow.billing.charge("call_1")
        self.assertEqual(charge.status, "exception")
        self.assertEqual(charge.amount_minor, 30)

    def test_summary_is_tenant_scoped(self):
        self._rate()
        self._finalize(60)
        self.coordinator.process_pending()
        summary = BillingQueryService(self.uow).summary(DEFAULT_TENANT_SCOPE, "2026-01")
        self.assertEqual(summary["billable_seconds"], 60)
        self.assertEqual(summary["amount_minor"], 30)
        self.assertEqual(summary["currency"], "CNY")
        other = DEFAULT_TENANT_SCOPE.__class__("org_default", "other-tenant")
        empty = BillingQueryService(self.uow).summary(other, "2026-01")
        self.assertEqual(empty["charge_count"], 0)

    def test_rate_service_rejects_overlap_and_preserves_enable_time(self):
        service = BillingRateService(self.uow, clock=lambda: NOW)
        payload = {
            "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
            "currency": "CNY", "unit_price_per_minute": Decimal("0.3"),
            "effective_from": NOW - datetime.timedelta(days=1), "effective_to": None,
        }
        service.create_rate(DEFAULT_TENANT_SCOPE, "tenant_default", payload, "owner")
        with self.assertRaisesRegex(Exception, "intervals overlap"):
            service.create_rate(DEFAULT_TENANT_SCOPE, "tenant_default", payload, "owner")
        enabled_at = self.uow.billing.tenant("tenant_default", "org_default").billing_enabled_at
        service.configure_tenant(DEFAULT_TENANT_SCOPE, "tenant_default", True, "CNY", "Asia/Shanghai")
        self.assertEqual(
            self.uow.billing.tenant("tenant_default", "org_default").billing_enabled_at, enabled_at
        )

    def test_first_rate_enables_tenant_without_reenabling_later_changes(self):
        service = BillingRateService(self.uow, clock=lambda: NOW)
        self.uow.session.delete(self.uow.billing.charge("call_1"))
        tenant = self.uow.billing.tenant("tenant_default", "org_default")
        tenant.billing_enabled_at = None
        self.uow.commit()
        payload = {
            "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
            "currency": "CNY", "unit_price_per_minute": Decimal("0.3"),
            "effective_from": NOW - datetime.timedelta(days=1), "effective_to": None,
        }
        created = service.create_rate(DEFAULT_TENANT_SCOPE, "tenant_default", payload, "owner")
        tenant = self.uow.billing.tenant("tenant_default", "org_default")
        self.assertTrue(created["tenant_enabled"])
        self.assertEqual(tenant.billing_enabled_at, NOW)
        self.assertEqual(tenant.billing_policy_version, 2)
        tenant.billing_enabled_at = None
        self.uow.commit()
        created = service.create_rate(DEFAULT_TENANT_SCOPE, "tenant_default", {
            **payload, "number_type": "any",
        }, "owner")
        self.assertFalse(created["tenant_enabled"])
        self.assertIsNone(self.uow.billing.tenant("tenant_default", "org_default").billing_enabled_at)

    def test_charge_history_prevents_rate_from_reenabling_tenant(self):
        service = BillingRateService(self.uow, clock=lambda: NOW)
        tenant = self.uow.billing.tenant("tenant_default", "org_default")
        tenant.billing_enabled_at = None
        self.uow.commit()
        created = service.create_rate(DEFAULT_TENANT_SCOPE, "tenant_default", {
            "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
            "currency": "CNY", "unit_price_per_minute": Decimal("0.3"),
            "effective_from": NOW - datetime.timedelta(days=1), "effective_to": None,
        }, "owner")
        self.assertFalse(created["tenant_enabled"])
        self.assertIsNone(self.uow.billing.tenant("tenant_default", "org_default").billing_enabled_at)

    def test_changed_fact_status_with_same_times_requires_review(self):
        self._rate()
        self._finalize(60)
        self.coordinator.process_pending()
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.communication_fact_status = "exception"
        call.communication_fact_version = 2
        self.uow.commit()
        self.coordinator.process_pending()
        self.assertEqual(self.uow.billing.charge("call_1").status, "exception")

    def test_recalculate_updates_only_target_and_increments_revision(self):
        self._rate()
        self._finalize(60)
        self.coordinator.process_pending()
        original = self.uow.billing.charge("call_1")
        self.assertEqual(original.charge_revision, 1)
        refreshed = self.coordinator.recalculate(self.uow, DEFAULT_TENANT_SCOPE, "call_1")
        self.assertEqual(refreshed.status, "priced")
        self.assertEqual(refreshed.charge_revision, 2)
        self.assertIsNone(refreshed.reporting_amount)
        self.assertIsNone(refreshed.fx_rate_id)

    def test_specific_type_beats_longer_any_prefix(self):
        specific = SimpleNamespace(
            destination_prefix="+86", number_type="mobile", effective_from=NOW, effective_to=None,
        )
        longer_any = SimpleNamespace(
            destination_prefix="+86138", number_type="any", effective_from=NOW, effective_to=None,
        )
        selected = select_rate([specific, longer_any], "+8613800138000", NOW)
        self.assertIs(selected, specific)

    def test_unknown_type_with_conflicting_prefixes_is_rate_required(self):
        any_rate = SimpleNamespace(
            destination_prefix="+52", number_type="any", effective_from=NOW, effective_to=None,
        )
        mobile_rate = SimpleNamespace(
            destination_prefix="+52", number_type="mobile", effective_from=NOW, effective_to=None,
        )
        with self.assertRaisesRegex(Exception, "ambiguous"):
            select_rate([any_rate, mobile_rate], "+525500000001", NOW)

    def test_recalculate_rejects_active_call(self):
        call = self.uow.session.get(OutboundCallModel, "call_1")
        call.status = "dialing"
        self.uow.commit()
        with self.assertRaisesRegex(Exception, "terminal or unknown"):
            self.coordinator.recalculate(self.uow, DEFAULT_TENANT_SCOPE, "call_1")
        charge = self.uow.billing.charge("call_1")
        self.assertNotEqual(charge.status, "priced")

    def test_specific_number_type_beats_any_and_policy_currency_is_locked(self):
        any_rate = SimpleNamespace(
            destination_prefix="+86", number_type="any", effective_from=NOW, effective_to=None,
        )
        mobile_rate = SimpleNamespace(
            destination_prefix="+86", number_type="mobile", effective_from=NOW, effective_to=None,
        )
        landline_rate = SimpleNamespace(
            destination_prefix="+86", number_type="landline", effective_from=NOW, effective_to=None,
        )
        selected = select_rate([any_rate, mobile_rate, landline_rate], "+8613800138000", NOW)
        self.assertIs(selected, mobile_rate)

        service = BillingRateService(self.uow, clock=lambda: NOW)
        payload = {
            "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
            "currency": "CNY", "unit_price_per_minute": Decimal("0.3"),
            "effective_from": NOW - datetime.timedelta(days=1), "effective_to": None,
        }
        service.create_rate(DEFAULT_TENANT_SCOPE, "tenant_default", payload, "owner")
        with self.assertRaisesRegex(Exception, "cannot change"):
            service.configure_tenant(DEFAULT_TENANT_SCOPE, "tenant_default", True, "USD", "Asia/Shanghai")
        with self.assertRaisesRegex(Exception, "Only CNY, USD and EUR"):
            service.configure_tenant(DEFAULT_TENANT_SCOPE, "tenant_default", True, "JPY", "Asia/Shanghai")

    def test_longest_prefix_and_number_type_selection(self):
        base = SimpleNamespace(
            destination_prefix="+52", number_type="any", effective_from=NOW,
            effective_to=None,
        )
        mobile = SimpleNamespace(
            destination_prefix="+525", number_type="mobile", effective_from=NOW,
            effective_to=None,
        )
        selected = select_rate([base, mobile], "+525500000001", NOW)
        self.assertIs(selected, mobile)

    def test_amount_uses_seconds_and_rounds_minor_half_up(self):
        self.assertEqual(amount_minor(Decimal("0.3"), 1, "CNY"), 1)
        self.assertEqual(amount_minor(Decimal("0.3"), 59, "CNY"), 30)
        self.assertEqual(amount_minor(Decimal("0.3"), 60, "CNY"), 30)
        self.assertEqual(amount_minor(Decimal("0.3"), 61, "CNY"), 31)
        self.assertEqual(amount_minor(Decimal("0.02"), 60, "EUR", Decimal("0.039")), 6)


if __name__ == "__main__":
    unittest.main()
