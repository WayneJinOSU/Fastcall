import asyncio
import datetime
import ipaddress
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from fastcall.application.event_worker import EventWorker
from fastcall.application.callback_admin import webhook_secret_aad
from fastcall_core.infrastructure.crypto import SecretCodec
from fastcall_core.infrastructure.outbound_orm import WebhookEndpointModel
from fastcall.infrastructure.tenant_orm import WebhookCredentialModel
from fastcall.application.webhooks import WebhookWorker
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.outbound_orm import (
    CallAnalysisModel,
    CallEventModel,
    WebhookDeliveryModel,
)
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.infrastructure.webhook_repository import SqlAlchemyWebhookWorkerRepository
from fastcall.infrastructure.webhooks.security import (
    CallbackPolicy,
    PinnedNetworkBackend,
    SecureWebhookSender,
)
from tests.unit.fastcall.test_outbound_repositories import NOW, task_record


class CallbackSecurityTests(unittest.TestCase):
    def test_private_addresses_require_allowlist_and_metadata_is_always_rejected(self):
        async def scenario():
            private = CallbackPolicy(resolver=lambda host, port: _async_value(["10.0.0.8"]))
            with self.assertRaises(RobotConfigError):
                await private.resolve("https://crm.example/callback")
            allowed = CallbackPolicy(
                allowed_cidrs=["10.0.0.0/8"],
                resolver=lambda host, port: _async_value(["10.0.0.8"]),
            )
            self.assertEqual(
                await allowed.resolve("https://crm.example/callback"),
                ("crm.example", ipaddress.ip_address("10.0.0.8")),
            )
            for address in ("169.254.169.254", "::ffff:169.254.169.254", "127.0.0.1"):
                policy = CallbackPolicy(
                    allowed_hostnames=["crm.example"],
                    resolver=lambda host, port, address=address: _async_value([address]),
                )
                with self.assertRaises(RobotConfigError):
                    await policy.resolve("https://crm.example/callback")

        asyncio.run(scenario())

    def test_network_backend_connects_to_validated_ip(self):
        async def scenario():
            backend = PinnedNetworkBackend("203.0.113.8")
            with patch("httpcore._backends.auto.AutoBackend.connect_tcp", return_value="stream") as connect:
                result = await backend.connect_tcp("crm.example", 443)
                self.assertEqual(result, "stream")
                self.assertEqual(connect.call_args.args[0], "203.0.113.8")

    def test_sender_closes_httpcore_pool(self):
        async def scenario():
            policy = CallbackPolicy(
                allowed_hostnames=["crm.example"],
                resolver=lambda host, port: _async_value(["203.0.113.8"]),
            )
            with patch(
                "fastcall.infrastructure.webhooks.security.AsyncConnectionPool"
            ) as pool_type:
                pool = pool_type.return_value
                pool.request = AsyncMock(return_value=type("Response", (), {"status": 204})())
                pool.aclose = AsyncMock()
                status = await SecureWebhookSender(policy).send(
                    "https://crm.example/callback", {"status": "completed"}, "task:1", "secret"
                )
                self.assertEqual(status, 204)
                headers = pool.request.call_args.kwargs["headers"]
                self.assertEqual(headers["Idempotency-Key"], "task:1")
                pool.aclose.assert_awaited_once()

        asyncio.run(scenario())


async def _async_value(value):
    return value


class FakeSender:
    def __init__(self, statuses):
        self.statuses = iter(statuses)
        self.calls = []

    async def send(self, url, payload, event_id, secret, event_type=None):
        self.calls.append((url, payload, event_id, secret))
        return next(self.statuses)


class WebhookWorkerTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        task = task_record()
        self.uow.tasks.add(task)
        self.uow.session.add(WebhookEndpointModel(
            id="ep_1", tenant_id="tenant_default", url="https://crm.example/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.callbacks.add_secret(WebhookCredentialModel(
            tenant_id="tenant_default",
            secret_ciphertext=self.codec.encrypt("secret", aad=webhook_secret_aad("tenant_default")),
            key_version="v1", secret_set_at=NOW,
        ))
        self.uow.session.add(WebhookDeliveryModel(
            id="delivery_1", event_id="task:1", aggregate_type="task", aggregate_id="task_1",
            aggregate_revision=1, task_id="task_1", contact_id=None, call_id=None,
            event_type="task.completed", endpoint_id="ep_1", endpoint_url="https://crm.example/callback",
            payload_json={"status": "completed"}, status="pending", delivery_owner=None,
            delivery_lease_until=None, attempt_count=0, next_delivery_at=NOW,
            last_http_status=None, last_error=None, delivered_at=None, created_at=NOW,
        ))
        self.uow.commit()

    def tearDown(self):
        self.uow.close()
        self.engine.dispose()

    def test_retry_uses_stable_event_and_expired_lease_is_recovered(self):
        async def scenario():
            sender = FakeSender([500, 204])
            now = [NOW]
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), sender, self.codec,
                clock=lambda: now[0], owner="worker-1",
            )
            first = await worker.run_once()
            self.assertEqual(first, [("delivery_1", "pending")])
            now[0] = NOW + datetime.timedelta(seconds=10)
            second = await worker.run_once()
            self.assertEqual(second, [("delivery_1", "delivered")])
            self.assertEqual(len(sender.calls), 2)
            self.assertEqual(sender.calls[0][1:], sender.calls[1][1:])
            delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
            self.assertEqual(delivery.status, "delivered")
            self.assertEqual(delivery.attempt_count, 2)

        asyncio.run(scenario())

    def test_pending_result_changed_is_not_delivered_until_enabled(self):
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
        delivery.event_type = "contact.result_changed"
        self.uow.commit()

        async def scenario():
            sender = FakeSender([204])
            disabled = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), sender, self.codec,
                clock=lambda: NOW, owner="disabled", result_changed_enabled=lambda: False,
            )
            self.assertEqual(await disabled.run_once(), [])
            self.assertEqual(sender.calls, [])
            self.assertEqual(delivery.status, "pending")
            self.assertEqual(delivery.attempt_count, 0)

            enabled = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), sender, self.codec,
                clock=lambda: NOW, owner="enabled", result_changed_enabled=lambda: True,
            )
            self.assertEqual(await enabled.run_once(), [("delivery_1", "delivered")])
            self.assertEqual(len(sender.calls), 1)

        asyncio.run(scenario())

    def test_expired_webhook_lease_is_reclaimed(self):
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
        delivery.status = "delivering"
        delivery.delivery_owner = "crashed"
        delivery.delivery_lease_until = NOW - datetime.timedelta(seconds=1)
        delivery.attempt_count = 1
        self.uow.commit()

        async def scenario():
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), FakeSender([204]),
                self.codec, clock=lambda: NOW, owner="replacement",
            )
            self.assertEqual(await worker.run_once(), [("delivery_1", "delivered")])

        asyncio.run(scenario())
        self.uow.session.refresh(delivery)
        self.assertEqual(delivery.attempt_count, 2)

    def test_analysis_payload_is_committed_before_send_and_stable_after_crash(self):
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
        delivery.waiting_analysis = True
        delivery.call_id = "call_1"
        delivery.status = "delivering"
        delivery.delivery_owner = "legacy-worker"
        delivery.delivery_lease_until = NOW - datetime.timedelta(seconds=1)
        delivery.attempt_count = 1
        self.uow.session.add(CallAnalysisModel(
            id="analysis_1", call_id="call_1", business_result="PROMISED",
            analysis_json={"summary": "first"}, analysis_id="analysis:call_1:1",
            version=1, claim_generation=1, created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()

        test_case = self

        class CrashOnceSender:
            def __init__(self):
                self.calls = []

            async def send(sender_self, url, payload, event_id, secret, event_type=None):
                sender_self.calls.append(payload)
                check = SqlAlchemyUnitOfWork(test_case.sessions())
                try:
                    frozen = check.session.get(WebhookDeliveryModel, "delivery_1")
                    test_case.assertFalse(frozen.waiting_analysis)
                    test_case.assertEqual(frozen.payload_json["analysis"]["summary"], "first")
                finally:
                    check.close()
                if len(sender_self.calls) == 1:
                    raise RuntimeError("crash after receiver accepted request")
                return 204

        async def scenario():
            sender = CrashOnceSender()
            now = [NOW]
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), sender, self.codec,
                clock=lambda: now[0], owner="worker-1",
            )
            self.assertEqual(await worker.run_once(), [("delivery_1", "pending")])
            analysis = self.uow.session.get(CallAnalysisModel, "analysis_1")
            analysis.analysis_json = {"summary": "changed-after-crash"}
            self.uow.commit()
            now[0] = NOW + datetime.timedelta(seconds=10)
            self.assertEqual(await worker.run_once(), [("delivery_1", "delivered")])
            self.assertEqual(sender.calls[0], sender.calls[1])

        asyncio.run(scenario())

    def test_attempt_owners_are_unique_per_send(self):
        owners = []
        test_case = self

        class OwnerSender:
            async def send(self, url, payload, event_id, secret, event_type=None):
                check = SqlAlchemyUnitOfWork(test_case.sessions())
                try:
                    owner = check.session.get(
                        WebhookDeliveryModel, "delivery_1"
                    ).delivery_owner
                finally:
                    check.close()
                owners.append(owner)
                return 500 if len(owners) == 1 else 204

        async def scenario():
            now = [NOW]
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), OwnerSender(), self.codec,
                clock=lambda: now[0], owner="worker-1",
            )
            await worker.run_once()
            now[0] = NOW + datetime.timedelta(seconds=10)
            await worker.run_once()

        asyncio.run(scenario())
        self.assertEqual(len(owners), 2)
        self.assertNotEqual(owners[0], owners[1])
        self.assertTrue(all(owner.startswith("worker-1:") for owner in owners))

    def test_default_attempt_owner_fits_database_column(self):
        owners = []

        class OwnerSender:
            async def send(self, url, payload, event_id, secret, event_type=None):
                check = SqlAlchemyUnitOfWork(test_case.sessions())
                try:
                    owners.append(check.session.get(
                        WebhookDeliveryModel, "delivery_1"
                    ).delivery_owner)
                finally:
                    check.close()
                return 204

        test_case = self

        async def scenario():
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), OwnerSender(), self.codec,
                clock=lambda: NOW,
            )
            self.assertEqual(await worker.run_once(), [("delivery_1", "delivered")])

        asyncio.run(scenario())
        self.assertEqual(len(owners), 1)
        self.assertLessEqual(len(owners[0]), 64)
        self.assertEqual(len(owners[0]), 64)

    def test_claim_preparation_error_is_retried_without_queue_starvation(self):
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
        delivery.task_id = "missing-task"

        async def scenario():
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), FakeSender([]), self.codec,
                clock=lambda: NOW, owner="worker-1", max_attempts=1,
            )
            self.assertEqual(await worker.run_once(), [("delivery_1", "failed")])
            self.assertEqual(await worker.run_once(), [])

        asyncio.run(scenario())
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
        self.uow.session.refresh(delivery)
        self.assertEqual(delivery.status, "failed")
        self.assertEqual(delivery.attempt_count, 1)

    def test_commit_error_rolls_back_before_using_a_new_retry_session(self):
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")

        async def scenario():
            worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), FakeSender([]), self.codec,
                clock=lambda: NOW, owner="worker-1",
            )
            with patch(
                "fastcall.infrastructure.unit_of_work.SqlAlchemyUnitOfWork.commit",
                side_effect=OperationalError("commit", {}, "database unavailable"),
            ), patch(
                "fastcall.infrastructure.webhook_repository.SqlAlchemyWebhookWorkerRepository.claim_due",
                side_effect=[[delivery], []],
            ):
                self.assertEqual(await worker.run_once(), [("delivery_1", "lease_lost")])

        asyncio.run(scenario())
        delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
        self.uow.session.refresh(delivery)
        self.assertEqual(delivery.status, "pending")
        self.assertEqual(delivery.attempt_count, 0)

    def test_superseded_attempt_cannot_overwrite_new_delivery_result(self):
        async def scenario():
            started = asyncio.Event()
            resume = asyncio.Event()
            now = [NOW]

            class PausingSender:
                async def send(self, url, payload, event_id, secret, event_type=None):
                    started.set()
                    await resume.wait()
                    return 204

            first_worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), PausingSender(), self.codec,
                clock=lambda: now[0], owner="worker-a",
            )
            first_run = asyncio.create_task(first_worker.run_once())
            await started.wait()
            now[0] = NOW + datetime.timedelta(seconds=61)
            second_worker = WebhookWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), FakeSender([204]), self.codec,
                clock=lambda: now[0], owner="worker-b",
            )
            self.assertEqual(await second_worker.run_once(), [("delivery_1", "delivered")])
            resume.set()
            self.assertEqual(await first_run, [("delivery_1", "lease_lost")])
            delivery = self.uow.session.get(WebhookDeliveryModel, "delivery_1")
            self.assertEqual(delivery.status, "delivered")
            self.assertEqual(delivery.attempt_count, 2)
            self.assertIsNone(delivery.delivery_owner)

        asyncio.run(scenario())

    def test_mysql_claim_uses_skip_locked(self):
        session = MagicMock()
        session.get_bind.return_value.dialect.name = "mysql"
        SqlAlchemyWebhookWorkerRepository(session).claim_due(NOW, "worker")
        statement = session.execute.call_args.args[0]
        self.assertTrue(statement._for_update_arg.skip_locked)

    def test_dns_resolution_has_a_timeout(self):
        async def scenario():
            policy = MagicMock()
            policy.resolve = AsyncMock()
            with patch(
                "fastcall.infrastructure.webhooks.security.asyncio.wait_for",
                side_effect=TimeoutError,
            ) as wait_for:
                with self.assertRaises(TimeoutError):
                    await SecureWebhookSender(policy).send(
                        "https://crm.example/callback", {}, "task:1", "secret"
                    )
            wait_for.assert_awaited_once()
            wait_for.await_args.args[0].close()
            self.assertEqual(wait_for.await_args.kwargs, {"timeout": 5})

        asyncio.run(scenario())

    def test_expired_event_lease_is_reclaimed(self):
        self.uow.session.add(CallEventModel(
            id="event_row_1", source="freeswitch", event_id="event-1",
            event_type="CHANNEL_ANSWER", task_id="task_1", contact_id="contact_1",
            call_id="call_1", occurred_at=NOW, received_at=NOW, payload_json={},
            payload_hash="a" * 64, process_status="processing", process_owner="crashed",
            process_lease_until=NOW - datetime.timedelta(seconds=1), process_attempts=1,
            next_process_at=None, processed_at=None, last_error=None,
        ))
        self.uow.commit()

        async def handler(uow, event):
            return None

        async def scenario():
            worker = EventWorker(
                lambda: SqlAlchemyUnitOfWork(self.sessions()), handler,
                clock=lambda: NOW, owner="replacement",
            )
            self.assertEqual(await worker.run_once(), [("event_row_1", "processed")])

        asyncio.run(scenario())
        self.assertEqual(
            self.uow.session.get(CallEventModel, "event_row_1").process_status, "processed"
        )


if __name__ == "__main__":
    unittest.main()
