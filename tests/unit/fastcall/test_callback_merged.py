import asyncio
import datetime
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.application.callback_admin import CallbackAdminUseCase, webhook_secret_aad
from fastcall.application.webhooks import WebhookWorker
from fastcall_core.application.call_analysis import SaveCallAnalysisUseCase
from fastcall_core.application.webhook_events import enqueue_event
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.crypto import SecretCodec
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import (
    CallAnalysisModel,
    OutboundCallModel,
    WebhookDeliveryModel,
    WebhookEndpointModel,
)
from fastcall.infrastructure.tenant_orm import WebhookCredentialModel
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.test_outbound_repositories import NOW, contact_record, task_record


class FakeSender:
    def __init__(self, status=204):
        self.status = status
        self.calls = []

    async def send(self, url, payload, event_id, secret, event_type=None):
        self.calls.append({
            "url": url, "payload": payload, "event_id": event_id,
            "secret": secret, "event_type": event_type,
        })
        return self.status


class CallbackMergedTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.uow.tasks.add(task_record())
        self.uow.contacts.add(contact_record())
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://crm.example/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.callbacks.add_secret(WebhookCredentialModel(
            tenant_id="tenant_default",
            secret_ciphertext=self.codec.encrypt(
                "secret", aad=webhook_secret_aad("tenant_default")
            ),
            key_version="v1", secret_set_at=NOW,
        ))
        self.uow.commit()

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def _answer_call(self):
        self.uow.session.get(OutboundCallModel, "call_1").answered_at = NOW
        self.uow.commit()

    def _enqueue(self, wait):
        task = self.uow.tasks.get("task_1")
        enqueue_event(
            self.uow, task, event_type="contact.completed",
            event_id="contact.completed:contact_1:1",
            aggregate_type="contact", aggregate_id="contact_1", aggregate_revision=1,
            contact_id="contact_1", call_id="call_1",
            payload={"status": "succeeded"}, now=NOW, wait_for_analysis=wait,
        )
        self.uow.commit()

    def _worker(self, sender, now):
        return WebhookWorker(
            lambda: SqlAlchemyUnitOfWork(self.sessions()), sender, self.codec,
            clock=lambda: now, owner="worker-1",
        )

    def test_answered_call_waits_then_times_out_without_analysis(self):
        self._answer_call()
        self._enqueue(wait=True)
        delivery = self.uow.session.get(WebhookDeliveryModel, self.uow.session.query(WebhookDeliveryModel).first().id)
        self.assertTrue(delivery.waiting_analysis)
        sender = FakeSender()
        early = asyncio.run(self._worker(sender, NOW).run_once())
        self.assertEqual(early, [])
        late = NOW + datetime.timedelta(seconds=61)
        result = asyncio.run(self._worker(sender, late).run_once())
        self.assertEqual(result[0][1], "delivered")
        payload = sender.calls[0]["payload"]
        self.assertNotIn("analysis", payload)
        self.assertEqual(payload["event_type"], "contact.completed")
        self.assertEqual(sender.calls[0]["event_type"], "contact.completed")
        self.assertEqual(sender.calls[0]["secret"], "secret")
        self.uow.session.refresh(delivery)
        self.assertEqual(delivery.analysis_status, "timed_out")

    def test_analysis_arrival_wakes_and_merges_into_single_payload(self):
        self._answer_call()
        self._enqueue(wait=True)
        call = self.uow.calls.get("call_1")
        SaveCallAnalysisUseCase(self.uow, clock=lambda: NOW).execute(
            "call_1", "PROMISE_TO_PAY", {"summary": "客户承诺周五还款"},
            claim_generation=call.claim_generation, analysis_id="a1",
        )
        analysis = self.uow.session.query(CallAnalysisModel).one()
        self.assertLessEqual(len(analysis.id), 40)
        delivery = self.uow.session.query(WebhookDeliveryModel).first()
        self.assertEqual(delivery.next_delivery_at, NOW)
        self.assertIsNotNone(delivery.analysis_ready_at)
        sender = FakeSender()
        asyncio.run(self._worker(sender, NOW).run_once())
        payload = sender.calls[0]["payload"]
        self.assertEqual(payload["analysis"]["business_result"], "PROMISE_TO_PAY")
        self.assertEqual(payload["analysis"]["summary"], "客户承诺周五还款")
        self.uow.session.refresh(delivery)
        self.assertEqual(delivery.analysis_status, "ready")

    def test_unanswered_call_sends_immediately(self):
        self._enqueue(wait=False)
        sender = FakeSender()
        result = asyncio.run(self._worker(sender, NOW).run_once())
        self.assertEqual(result[0][1], "delivered")
        self.assertNotIn("analysis", sender.calls[0]["payload"])

    def test_stale_analysis_generation_is_rejected(self):
        call = self.uow.calls.get("call_1")
        with self.assertRaises(RobotConfigError) as error:
            SaveCallAnalysisUseCase(self.uow).execute(
                "call_1", "X", {}, claim_generation=call.claim_generation + 1,
                analysis_id="a1",
            )
        self.assertEqual(error.exception.code, "STALE_AGENT_SESSION")

    def test_secret_and_endpoint_lifecycle(self):
        use_case = CallbackAdminUseCase(self.uow, self._scope(), secret_codec=self.codec)
        with self.assertRaises(RobotConfigError):
            use_case.add_endpoint("http://insecure.example/cb", "tester")
        secret = use_case.generate_or_rotate_secret("tester")
        self.assertTrue(secret["secret"])
        overview = use_case.overview()
        self.assertTrue(overview["secret"]["configured"])
        delivery = self.uow.session.query(WebhookDeliveryModel).first()
        self.assertIsNone(delivery)
        self._enqueue(wait=False)
        endpoint_id = overview["endpoints"][0]["endpoint_id"]
        use_case.delete_endpoint(endpoint_id, "tester")
        delivery = self.uow.session.query(WebhookDeliveryModel).first()
        self.assertEqual(delivery.status, "cancelled")

    def test_callback_test_rate_limit_and_secret_use(self):
        use_case = CallbackAdminUseCase(self.uow, self._scope(), secret_codec=self.codec)
        generated = use_case.generate_or_rotate_secret("tester")["secret"]
        sender = FakeSender()
        result = asyncio.run(use_case.test_endpoint("ep_1", sender, "tester"))
        self.assertEqual(result["http_status"], 204)
        self.assertEqual(sender.calls[0]["secret"], generated)
        self.assertEqual(sender.calls[0]["payload"]["event_type"], "webhook.test")
        with self.assertRaises(RobotConfigError) as error:
            asyncio.run(use_case.test_endpoint("ep_1", sender, "tester"))
        self.assertEqual(error.exception.code, "CALLBACK_TEST_RATE_LIMITED")

    @staticmethod
    def _scope():
        from fastcall_core.domain.tenancy import TenantScope
        return TenantScope("org_default", "tenant_default")


if __name__ == "__main__":
    unittest.main()
