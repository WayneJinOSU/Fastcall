import unittest
from unittest.mock import patch

from fastcall.api.console.auth import ConsoleSession
from fastcall.application.tenancy import seed_default_tenancy
from fastcall_core.application.dto import utcnow
from fastcall_core.infrastructure.routing_orm import SipTrunkModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.test_console import ConsoleApiTests


class ConsoleBillingTests(ConsoleApiTests):
    def setUp(self):
        super().setUp()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_default_tenancy(uow)
        uow.commit()
        uow.close()
    def test_owner_configures_country_rates_and_customer_reads_billing(self):
        csrf = self.login()
        headers = {"X-CSRF-Token": csrf}
        created = self.client.post(
            "/console/api/v1/billing/rates",
            json={
                "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
                "currency": "CNY", "timezone": "Asia/Shanghai", "unit_price_per_minute": "0.300000",
                "effective_from": "2026-01-01T00:00:00Z", "effective_to": None,
            },
            headers=headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertNotIn("tenant_enabled", created.json())
        config = self.client.get("/console/api/v1/billing/tenant")
        self.assertEqual(config.status_code, 200, config.text)
        self.assertIsNotNone(config.json()["billing_started_at"])
        self.assertNotIn("enabled", config.json())
        self.assertNotIn("billing_policy_version", config.json())

        rates = self.client.get("/console/api/v1/billing/rates")
        self.assertEqual(rates.status_code, 200, rates.text)
        self.assertEqual(rates.json()["items"][0]["country_code"], "MX")
        self.assertNotIn("cost", rates.text)
        self.assertNotIn("trunk", rates.text)
        self.assertNotIn("margin", rates.text)

        charges = self.client.get("/console/api/v1/billing/charges?period=2026-01")
        self.assertEqual(charges.status_code, 200, charges.text)
        self.assertEqual(charges.json()["items"], [])
        summary = self.client.get("/console/api/v1/billing/summary?period=2026-01")
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()["currency"], "CNY")

    def test_owner_manages_supplier_rates_and_tenant_roles_cannot_read_them(self):
        now = utcnow()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.add(SipTrunkModel(
            id="trunk-cost", organization_id="org_default", code="cost-trunk",
            display_name="Cost Trunk", provider="12voip", destination_prefix="+",
            admin_status="enabled", max_concurrent_calls=10, calls_per_minute=60,
            state_version=1, created_at=now, updated_at=now,
        ))
        uow.commit()
        uow.close()
        csrf = self.login()
        created = self.client.post(
            "/console/api/v1/billing/supplier-rates",
            headers={"X-CSRF-Token": csrf},
            json={
                "trunk_id": "trunk-cost", "country_code": "US", "number_type": "any",
                "destination_prefix": "+1", "currency": "EUR",
                "unit_cost_per_minute": "0.020000", "connection_fee": "0.039000",
                "minimum_billable_seconds": 60, "billing_increment_seconds": 60,
                "effective_from": "2020-01-01T00:00:00Z", "effective_to": None,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["minimum_billable_seconds"], 60)
        listed = self.client.get("/console/api/v1/billing/supplier-rates")
        self.assertEqual(len(listed.json()["items"]), 1)
        self.assertEqual(self.client.get("/console/api/v1/billing/line-estimates").status_code, 200)
        with patch(
            "fastcall.api.console.auth.console_session",
            return_value=ConsoleSession(actor="tenant-admin", csrf_token="csrf", role="admin"),
        ):
            self.assertEqual(self.client.get("/console/api/v1/billing/supplier-rates").status_code, 403)
            self.assertEqual(self.client.get("/console/api/v1/billing/line-estimates").status_code, 403)
            headers = {"X-CSRF-Token": "csrf"}
            self.assertEqual(self.client.put(
                "/console/api/v1/billing/tenant", headers=headers,
                json={"currency": "CNY", "timezone": "Asia/Shanghai"},
            ).status_code, 405)
            self.assertEqual(self.client.post(
                "/console/api/v1/billing/rates", headers=headers,
                json={
                    "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
                    "currency": "CNY", "timezone": "Asia/Shanghai",
                    "unit_price_per_minute": "0.300000",
                    "effective_from": "2026-01-01T00:00:00Z", "effective_to": None,
                },
            ).status_code, 403)
            self.assertEqual(self.client.get("/console/api/v1/billing/rates").json()["items"], [])
            self.assertIsNone(
                self.client.get("/console/api/v1/billing/tenant").json()["billing_started_at"]
            )


if __name__ == "__main__":
    unittest.main()
