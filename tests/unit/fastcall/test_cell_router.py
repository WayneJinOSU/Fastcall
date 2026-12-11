import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fastcall.infrastructure.cell_router import CellAdapterRouter
from fastcall.infrastructure.dispatch_client import AdapterDispatchClient
from fastcall.infrastructure.hangup_client import AdapterHangupClient
from fastcall.infrastructure.review_client import AdapterReviewClient
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel
from fastcall_core.infrastructure.routing_orm import AdapterCellModel
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class FakeResponse:
    status_code = 200

    def json(self):
        return {"ok": True}


class FakeClient:
    urls = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, url, **kwargs):
        self.urls.append(url)
        return FakeResponse()


class CellRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_hangup_and_review_use_cell_route(self):
        router = SimpleNamespace(
            url_for_call=Mock(return_value="http://cell-a:8767")
        )
        FakeClient.urls = []
        with patch(
            "fastcall.infrastructure.dispatch_client.httpx.AsyncClient", FakeClient
        ), patch(
            "fastcall.infrastructure.hangup_client.httpx.AsyncClient", FakeClient
        ), patch(
            "fastcall.infrastructure.review_client.httpx.AsyncClient", FakeClient
        ):
            await AdapterDispatchClient("http://default", "token", router).dispatch("call_1")
            await AdapterHangupClient("http://default", "token", router).hangup("call_1")
            response = await AdapterReviewClient(
                "http://default", "admin", router
            ).review("call_1", {"resolution": "failed"}, "actor")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FakeClient.urls, [
            "http://cell-a:8767/internal/v1/calls/call_1/dispatch",
            "http://cell-a:8767/internal/v1/calls/call_1/hangup",
            "http://cell-a:8767/adminapi/v1/calls/call_1/review",
        ])

    async def test_bound_call_missing_cell_fails_closed(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        try:
            uow = SqlAlchemyUnitOfWork(sessions())
            uow.tasks.add(task_record())
            uow.contacts.add(contact_record())
            uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
            uow.session.get(OutboundCallModel, "call_1").cell_id = "cell-missing"
            uow.commit()
            router = CellAdapterRouter(
                lambda: SqlAlchemyUnitOfWork(sessions()), "http://shared:8767"
            )
            with self.assertRaises(Exception) as caught:
                router.url_for_call("call_1")
            self.assertEqual(
                caught.exception.code, "CALL_CELL_DISPATCH_UNRESOLVED"
            )
            uow.close()
        finally:
            engine.dispose()

    async def test_null_legacy_call_resolves_default_cell(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        try:
            uow = SqlAlchemyUnitOfWork(sessions())
            uow.tasks.add(task_record())
            uow.contacts.add(contact_record())
            uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
            uow.session.add(AdapterCellModel(
                id="cell-default", dispatch_url="http://cell-default:8767",
                admin_status="enabled", max_concurrent_calls=50,
                adapter_boot_id="boot", registration_epoch=1,
                freeswitch_instance_id="fs-default", last_heartbeat_at=NOW,
                created_at=NOW, updated_at=NOW,
            ))
            uow.commit()
            router = CellAdapterRouter(
                lambda: SqlAlchemyUnitOfWork(sessions()), "http://fallback:8767"
            )
            self.assertEqual(router.url_for_call("call_1"), "http://cell-default:8767")
            uow.close()
        finally:
            engine.dispose()
