import datetime
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall_adapter.application.trunk_health import TrunkHealthService
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.routing_orm import SipTrunkModel


NOW = datetime.datetime(2026, 1, 1, 10, 0, 0)


class FakeGateway:
    def __init__(self):
        self.overall_error = None

    async def check_telephony_capability(self):
        if self.overall_error:
            raise self.overall_error

    async def probe_gateway(self, code, register=True):
        if code == "missing-error":
            raise RuntimeError("gateway failed")
        return {"registration_state": "reged" if register else "not_applicable"}


class SipInventoryTests(unittest.TestCase):
    def test_explicit_empty_inventory_is_rejected(self):
        from fastcall_adapter.infrastructure.sip_inventory import load_inventory
        with patch.dict(os.environ, {"FASTCALL_SIP_INVENTORY_JSON": "[]"}, clear=False):
            with self.assertRaisesRegex(RuntimeError, "non-empty list"):
                load_inventory()


class TrunkHealthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        with self.sessions() as session:
            for code in ("healthy", "missing", "missing-error"):
                session.add(SipTrunkModel(
                    id=f"trunk-{code}", organization_id="org-1", code=code,
                    display_name=code, provider="test", destination_prefix="1",
                    admin_status="enabled", max_concurrent_calls=10, calls_per_minute=60,
                    next_dial_at=None, last_dispatched_at=None, state_version=1,
                    created_at=NOW, updated_at=NOW,
                ))
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    async def test_gateway_failures_are_independent_and_overall_failure_does_not_update(self):
        gateway = FakeGateway()
        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            {"healthy": {"register": True}, "missing-error": {"register": True}},
            clock=lambda: NOW,
        )
        for _ in range(3):
            await service.run_once()
        with self.sessions() as session:
            from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel
            healthy = session.get(SipTrunkHealthModel, "trunk-healthy")
            missing = session.get(SipTrunkHealthModel, "trunk-missing")
            failed = session.get(SipTrunkHealthModel, "trunk-missing-error")
            self.assertEqual(healthy.health_state, "healthy")
            self.assertEqual(missing.health_state, "unhealthy")
            self.assertEqual(missing.last_error_code, "INVENTORY_MISSING")
            self.assertEqual(failed.health_state, "unhealthy")
            observed_at = healthy.observed_at
        gateway.overall_error = RuntimeError("ESL down")
        with self.assertRaises(RuntimeError):
            await service.run_once()
        with self.sessions() as session:
            self.assertEqual(session.get(SipTrunkHealthModel, "trunk-healthy").observed_at, observed_at)
    def test_two_distinct_calls_open_circuit_without_losing_dial_reason(self):
        from fastcall_adapter.application.trunk_health import record_dial_technical_failure
        from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel
        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), FakeGateway(),
            {"healthy": {"register": True}}, clock=lambda: NOW,
        )
        asyncio.run(service.run_once())
        for call_id in ("call-1", "call-2"):
            uow = SqlAlchemyAdapterUnitOfWork(self.sessions())
            record_dial_technical_failure(
                uow, SimpleNamespace(id=call_id, trunk_id="trunk-healthy"),
                "SERVICE_UNAVAILABLE", NOW,
            )
            uow.commit()
            uow.close()
        with self.sessions() as session:
            health = session.get(SipTrunkHealthModel, "trunk-healthy")
            self.assertEqual(health.health_state, "unhealthy")
            self.assertEqual(health.unhealthy_reason, "dial_technical")
            self.assertEqual(health.recent_distinct_failure_call_count, 2)

        gateway = FakeGateway()
        async def fail_probe(code, register=True):
            raise RuntimeError("gateway failed")
        gateway.probe_gateway = fail_probe
        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            {"healthy": {"register": True}}, clock=lambda: NOW,
        )
        for _ in range(3):
            asyncio.run(service.run_once())
        with self.sessions() as session:
            self.assertEqual(
                session.get(SipTrunkHealthModel, "trunk-healthy").unhealthy_reason,
                "dial_technical",
            )


if __name__ == "__main__":
    unittest.main()
