import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall_adapter.api.app import create_app
from fastcall_adapter.application.cell_lifecycle import CellLifecycleService
from fastcall_adapter.application.call_checks import CallCheckUseCase
from fastcall_adapter.application.cells import CellRegistrationError, CellRegistrationService
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall_adapter.settings import Settings
from fastcall_core.infrastructure.crypto import PhoneHmac, SecretCodec
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.routing_orm import AdapterCellModel


class CellLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.gateway = AsyncMock()
        self.gateway.instance_id.return_value = "fs-a"

    def tearDown(self):
        self.engine.dispose()

    def service(self, boot_id):
        registration = CellRegistrationService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()),
            self.gateway, "cell-a", "http://cell-a:8767", 50, boot_id,
        )
        return registration, CellLifecycleService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), registration
        )

    def cell(self):
        with self.sessions() as session:
            return session.get(AdapterCellModel, "cell-a")

    async def test_lifecycle_drain_is_fenced_and_cleared_by_new_registration(self):
        first, lifecycle = self.service("boot-a")
        await first.initialize()
        result = await lifecycle.drain()
        self.assertFalse(result["accepting"])
        self.assertEqual(result["active_calls"], 0)
        self.assertEqual(self.cell().admin_status, "enabled")
        self.assertEqual(self.cell().lifecycle_drain_epoch, 1)

        second, _ = self.service("boot-b")
        await second.initialize()
        self.assertEqual(self.cell().registration_epoch, 2)
        self.assertIsNone(self.cell().lifecycle_drain_epoch)
        self.assertEqual(self.cell().admin_status, "enabled")
        with self.assertRaises(CellRegistrationError):
            await lifecycle.drain()
        self.assertEqual(self.cell().registration_epoch, 2)

    async def test_new_registration_preserves_manual_draining(self):
        first, _ = self.service("boot-a")
        await first.initialize()
        with self.sessions() as session:
            session.get(AdapterCellModel, "cell-a").admin_status = "draining"
            session.commit()
        second, lifecycle = self.service("boot-b")
        await second.initialize()
        self.assertEqual(self.cell().admin_status, "draining")
        self.assertFalse(lifecycle.accepting())

    async def test_lifecycle_http_api_and_readiness_use_adapter_auth(self):
        registration, lifecycle = self.service("boot-a")
        await registration.initialize()
        app = create_app(
            settings=Settings(
                "test", "mysql+pymysql://unused:unused@localhost/unused",
                admin_token="admin", adapter_token="adapter", agent_token="agent",
                media_token="media",
            ),
            uow_factory=lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()),
            validate_startup=False, cell_lifecycle=lifecycle,
            secret_codec=SecretCodec({"v1": b"k" * 32}, "v1"),
            phone_hmac=PhoneHmac({"v1": b"h" * 32}, "v1"),
        )
        with TestClient(app) as client:
            self.assertEqual(
                client.post("/internal/v1/cell/drain").status_code, 401
            )
            response = client.post(
                "/internal/v1/cell/drain",
                headers={"Authorization": "Bearer adapter"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["accepting"])
            status = client.get(
                "/internal/v1/cell/status",
                headers={"Authorization": "Bearer adapter"},
            )
            self.assertEqual(status.json()["active_calls"], 0)
            self.assertEqual(client.get("/state/ready").status_code, 503)
            self.assertEqual(client.get("/state/up").status_code, 200)

    async def test_review_rejects_stale_registration_before_channel_access(self):
        registration, _ = self.service("boot-a")
        await registration.initialize()
        registration.assert_current = AsyncMock(
            side_effect=CellRegistrationError("stale")
        )
        uow = SqlAlchemyAdapterUnitOfWork(self.sessions())
        gateway = AsyncMock()
        try:
            with self.assertRaises(CellRegistrationError):
                await CallCheckUseCase(
                    uow, gateway, cell_id="cell-a", freeswitch_instance_id="fs-a",
                    cell_registration=registration,
                ).review("call-unknown", {}, "reviewer")
        finally:
            uow.close()
        gateway.channel_exists.assert_not_called()
        gateway.kill_channel.assert_not_called()