import datetime
import re
import secrets
import time
import uuid
from urllib.parse import urlsplit

from fastcall_core.application.dto import isoformat, new_id, utcnow
from fastcall_core.application.records import AuditEntry
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.outbound_orm import WebhookEndpointModel
from fastcall.infrastructure.tenant_orm import (
    WebhookCredentialModel,
    WebhookTestRateModel,
)


TEST_COOLDOWN_SEC = 5
TEST_WINDOW_SEC = 600
TEST_WINDOW_LIMIT = 5


def webhook_secret_aad(tenant_id):
    return f"tenant:{tenant_id}:webhook-secret"


def validate_endpoint_url(url):
    value = (url or "").strip()
    if len(value) > 2048 or re.search(r"[\s\\<>\x00-\x1f]", value):
        raise RobotConfigError("INVALID_CALLBACK_URL", "Callback URL is invalid")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https" or not parsed.hostname
        or parsed.username or parsed.password or parsed.fragment
    ):
        raise RobotConfigError(
            "INVALID_CALLBACK_URL", "Callback URL must be HTTPS without userinfo or fragment"
        )
    return value


class CallbackAdminUseCase:
    def __init__(self, uow, scope, clock=utcnow, secret_codec=None):
        self.uow = uow
        self.scope = scope
        self.clock = clock
        self.secret_codec = secret_codec

    def overview(self):
        secret = self.uow.callbacks.get_secret(self.scope.tenant_id)
        failed, retrying = self.uow.callbacks.issue_counts(self.scope.tenant_id)
        return {
            "endpoints": [self._endpoint_view(item) for item in self._endpoints()],
            "secret": {
                "configured": secret is not None,
                "key_version": secret.key_version if secret else None,
                "secret_set_at": isoformat(secret.secret_set_at) if secret else None,
            },
            "issues": {"failed": failed, "retrying": retrying},
        }

    def _endpoints(self):
        return self.uow.callbacks.list_endpoints(self.scope.tenant_id)

    def add_endpoint(self, url, actor):
        value = validate_endpoint_url(url)
        now = self.clock()
        endpoint = WebhookEndpointModel(
            id=new_id("whep"), tenant_id=self.scope.tenant_id, url=value,
            status="active", created_at=now, updated_at=now,
        )
        self.uow.callbacks.add_endpoint(endpoint)
        self._audit(actor, "callback_endpoint.create", endpoint.id, {"url": value})
        self.uow.commit()
        return self._endpoint_view(endpoint)

    def delete_endpoint(self, endpoint_id, actor):
        endpoint = self.uow.callbacks.get_endpoint_for_update(endpoint_id, self.scope.tenant_id)
        if endpoint is None or endpoint.status != "active":
            raise RobotConfigError("CALLBACK_ENDPOINT_NOT_FOUND", "Callback endpoint not found")
        endpoint.status = "deleted"
        endpoint.updated_at = self.clock()
        self.uow.callbacks.cancel_pending_for_endpoint(endpoint.id)
        self._audit(actor, "callback_endpoint.delete", endpoint.id, {})
        self.uow.commit()
        return {"endpoint_id": endpoint.id, "status": "deleted"}

    def generate_or_rotate_secret(self, actor):
        if self.secret_codec is None:
            raise RuntimeError("SecretCodec is required for webhook secrets")
        plaintext = secrets.token_urlsafe(32)
        now = self.clock()
        existing = self.uow.callbacks.get_secret(self.scope.tenant_id)
        ciphertext = self.secret_codec.encrypt(
            plaintext, aad=webhook_secret_aad(self.scope.tenant_id)
        )
        if existing is None:
            self.uow.callbacks.add_secret(WebhookCredentialModel(
                tenant_id=self.scope.tenant_id, secret_ciphertext=ciphertext,
                key_version=self.secret_codec.active_version, secret_set_at=now,
            ))
            action = "callback_secret.create"
        else:
            existing.secret_ciphertext = ciphertext
            existing.key_version = self.secret_codec.active_version
            existing.secret_set_at = now
            action = "callback_secret.rotate"
        self._audit(actor, action, self.scope.tenant_id, {})
        self.uow.commit()
        return {"secret": plaintext, "key_version": self.secret_codec.active_version}

    def issues(self):
        failed, retrying = self.uow.callbacks.issue_counts(self.scope.tenant_id)
        items = []
        for delivery, task_name in self.uow.callbacks.list_issues(self.scope.tenant_id):
            items.append({
                "delivery_id": delivery.id, "event_type": delivery.event_type,
                "task_id": delivery.task_id, "task_name": task_name,
                "endpoint_url": delivery.endpoint_url,
                "status": delivery.status, "attempt_count": delivery.attempt_count,
                "last_http_status": delivery.last_http_status,
                "last_error": delivery.last_error,
            })
        return {"failed": failed, "retrying": retrying, "items": items}

    def list_deliveries(self, task_id, status=None, limit=50, offset=0):
        return [
            {
                "delivery_id": item.id, "event_type": item.event_type,
                "event_id": item.event_id, "endpoint_url": item.endpoint_url,
                "status": item.status, "attempt_count": item.attempt_count,
                "last_http_status": item.last_http_status, "last_error": item.last_error,
                "analysis_status": item.analysis_status,
                "next_delivery_at": isoformat(item.next_delivery_at) if item.next_delivery_at else None,
                "delivered_at": isoformat(item.delivered_at) if item.delivered_at else None,
            }
            for item in self.uow.callbacks.list_deliveries(
                task_id, self.scope.tenant_id, status=status, limit=limit, offset=offset
            )
        ]

    async def test_endpoint(self, endpoint_id, sender, actor):
        endpoint = self.uow.callbacks.get_endpoint(endpoint_id, self.scope.tenant_id)
        if endpoint is None:
            raise RobotConfigError("CALLBACK_ENDPOINT_NOT_FOUND", "Callback endpoint not found")
        secret = self._require_secret()
        now = self.clock()
        self._acquire_test_slot(now)
        event_id = f"test_{uuid.uuid4().hex}"
        payload = {
            "event_type": "webhook.test", "event_id": event_id, "test": True,
            "sample_event_type": "contact.completed",
            "occurred_at": isoformat(now), "task_id": "test_task",
            "contact_id": "test_contact", "call_id": "test_call",
        }
        started = time.monotonic()
        error = None
        status = None
        try:
            status = await sender.send(
                endpoint.url, payload, event_id, secret, event_type="webhook.test"
            )
            if not 200 <= status < 300:
                error = f"HTTP_{status}"
        except Exception as exc:
            error = getattr(exc, "code", None) or type(exc).__name__
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self._audit(actor, "callback_endpoint.test", endpoint.id, {
            "event_id": event_id, "http_status": status, "error": error,
        })
        self.uow.commit()
        return {
            "test_event_id": event_id, "http_status": status,
            "elapsed_ms": elapsed_ms, "error": error,
        }

    def _require_secret(self):
        if self.secret_codec is None:
            raise RuntimeError("SecretCodec is required for webhook secrets")
        record = self.uow.callbacks.get_secret(self.scope.tenant_id)
        if record is None:
            raise RobotConfigError(
                "CALLBACK_SECRET_REQUIRED", "Generate a webhook secret before testing"
            )
        return self.secret_codec.decrypt(
            record.secret_ciphertext, record.key_version,
            aad=webhook_secret_aad(self.scope.tenant_id),
        )

    def _acquire_test_slot(self, now):
        rate = self.uow.callbacks.get_test_rate_for_update(self.scope.tenant_id)
        if rate is None:
            self.uow.callbacks.add_test_rate(WebhookTestRateModel(
                tenant_id=self.scope.tenant_id, window_started_at=now,
                window_count=1, last_test_at=now,
            ))
            self.uow.session.flush()
            return
        if (now - rate.last_test_at).total_seconds() < TEST_COOLDOWN_SEC:
            raise RobotConfigError("CALLBACK_TEST_RATE_LIMITED", "Test callback is cooling down")
        if (now - rate.window_started_at).total_seconds() >= TEST_WINDOW_SEC:
            rate.window_started_at = now
            rate.window_count = 0
        if rate.window_count >= TEST_WINDOW_LIMIT:
            raise RobotConfigError(
                "CALLBACK_TEST_RATE_LIMITED", "Test callback rate limit reached"
            )
        rate.window_count += 1
        rate.last_test_at = now
        self.uow.session.flush()

    @staticmethod
    def _endpoint_view(endpoint):
        return {
            "endpoint_id": endpoint.id, "url": endpoint.url,
            "created_at": isoformat(endpoint.created_at),
        }

    def _audit(self, actor, action, object_id, detail):
        self.uow.audits.append(AuditEntry(
            id=new_id("audit"), actor=actor, action=action,
            object_type="webhook_callback", object_id=object_id,
            app_version_id=None, config_hash=None, detail_json=detail,
            created_at=self.clock(),
        ))
