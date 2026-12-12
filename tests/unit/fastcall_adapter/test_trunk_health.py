import datetime
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall_adapter.application.cells import CellRegistrationError
from fastcall_adapter.application.trunk_health import TrunkHealthService
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.routing_orm import SipTrunkModel


NOW = datetime.datetime(2026, 1, 1, 10, 0, 0)


class FakeGateway:
    def __init__(self):
        self.overall_error = None
        self.probes = []

    async def check_telephony_capability(self):
        if self.overall_error:
            raise self.overall_error

    async def probe_gateway(self, code, register=True):
        self.probes.append(code)
        if code == "missing-error":
            raise RuntimeError("gateway failed")
        return {"registration_state": "reged" if register else "not_applicable"}


class TrunkHealthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        with self.sessions() as session:
            for code in ("healthy", "missing-error"):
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
            clock=lambda: NOW,
        )
        for _ in range(3):
            await service.run_once()
        with self.sessions() as session:
            from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel
            healthy = session.get(SipTrunkHealthModel, ("cell-default", "trunk-healthy"))
            failed = session.get(SipTrunkHealthModel, ("cell-default", "trunk-missing-error"))
            self.assertEqual(healthy.health_state, "healthy")
            self.assertEqual(failed.health_state, "unhealthy")
            observed_at = healthy.observed_at
        gateway.overall_error = RuntimeError("ESL down")
        with self.assertRaises(RuntimeError):
            await service.run_once()
        with self.sessions() as session:
            self.assertEqual(session.get(SipTrunkHealthModel, ("cell-default", "trunk-healthy")).observed_at, observed_at)
    async def test_lost_registration_stops_before_the_next_gateway_probe(self):
        gateway = FakeGateway()
        registration = SimpleNamespace(
            cell_id="cell-default", freeswitch_instance_id="fs-a", registration_epoch=1,
            assert_current=AsyncMock(side_effect=[
                None, None, None, CellRegistrationError("stale"),
            ]),
        )
        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            clock=lambda: NOW, cell_registration=registration,
        )
        with self.assertRaises(CellRegistrationError):
            await service.run_once()
        self.assertEqual(gateway.probes, ["healthy"])

    def test_progress_media_recovers_probe_and_releases_lease(self):
        from fastcall_adapter.application.trunk_health import record_recovery_evidence
        from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel

        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), FakeGateway(),
            clock=lambda: NOW,
        )
        asyncio.run(service.run_once())
        with self.sessions() as session:
            health = session.get(SipTrunkHealthModel, ("cell-default", "trunk-healthy"))
            health.health_state = "recovering"
            health.unhealthy_reason = "dial_technical"
            health.recovering_probe_call_id = "probe-1"
            health.probe_lease_until = NOW + datetime.timedelta(seconds=60)
            health.consecutive_failures = 2
            health.recent_window_started_at = NOW
            health.recent_technical_failure_count = 3
            health.recent_distinct_failure_call_count = 2
            session.commit()
        uow = SqlAlchemyAdapterUnitOfWork(self.sessions())
        call = SimpleNamespace(
            id="probe-1", trunk_id="trunk-healthy",
            cell_id="cell-default", freeswitch_instance_id=None,
        )
        record_recovery_evidence(uow, call, "CHANNEL_PROGRESS_MEDIA", None, NOW)
        uow.commit()
        uow.close()
        with self.sessions() as session:
            health = session.get(SipTrunkHealthModel, ("cell-default", "trunk-healthy"))
            self.assertEqual(health.health_state, "healthy")
            self.assertEqual(health.unhealthy_reason, "none")
            self.assertEqual(health.consecutive_failures, 0)
            self.assertEqual(health.recent_technical_failure_count, 0)
            self.assertEqual(health.recent_distinct_failure_call_count, 0)
            self.assertIsNone(health.recent_window_started_at)
            self.assertIsNone(health.recovering_probe_call_id)
            self.assertIsNone(health.probe_lease_until)

    def test_two_distinct_calls_open_circuit_without_losing_dial_reason(self):
        from fastcall_adapter.application.trunk_health import record_dial_technical_failure
        from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel
        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), FakeGateway(),
            clock=lambda: NOW,
        )
        asyncio.run(service.run_once())
        for call_id in ("call-1", "call-2"):
            uow = SqlAlchemyAdapterUnitOfWork(self.sessions())
            record_dial_technical_failure(
                uow, SimpleNamespace(
                    id=call_id, trunk_id="trunk-healthy",
                    cell_id="cell-default", freeswitch_instance_id=None,
                ),
                "SERVICE_UNAVAILABLE", NOW,
            )
            uow.commit()
            uow.close()
        with self.sessions() as session:
            health = session.get(SipTrunkHealthModel, ("cell-default", "trunk-healthy"))
            self.assertEqual(health.health_state, "unhealthy")
            self.assertEqual(health.unhealthy_reason, "dial_technical")
            self.assertEqual(health.recent_distinct_failure_call_count, 2)

        gateway = FakeGateway()
        async def fail_probe(code, register=True):
            raise RuntimeError("gateway failed")
        gateway.probe_gateway = fail_probe
        service = TrunkHealthService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), gateway,
            clock=lambda: NOW,
        )
        for _ in range(3):
            asyncio.run(service.run_once())
        with self.sessions() as session:
            self.assertEqual(
                session.get(SipTrunkHealthModel, ("cell-default", "trunk-healthy")).unhealthy_reason,
                "dial_technical",
            )


if __name__ == "__main__":
    unittest.main()
