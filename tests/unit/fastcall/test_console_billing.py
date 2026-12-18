import unittest

from fastcall.application.tenancy import seed_default_tenancy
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
        configured = self.client.put(
            "/console/api/v1/billing/tenant",
            json={"enabled": True, "currency": "CNY", "timezone": "Asia/Shanghai"},
            headers=headers,
        )
        self.assertEqual(configured.status_code, 200, configured.text)
        created = self.client.post(
            "/console/api/v1/billing/rates",
            json={
                "country_code": "MX", "number_type": "mobile", "destination_prefix": "+52",
                "currency": "CNY", "unit_price_per_minute": "0.300000",
                "effective_from": "2026-01-01T00:00:00Z", "effective_to": None,
            },
            headers=headers,
        )
        self.assertEqual(created.status_code, 201, created.text)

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


if __name__ == "__main__":
    unittest.main()
