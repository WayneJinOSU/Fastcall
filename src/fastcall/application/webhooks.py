import asyncio
import logging
import os
import uuid

from sqlalchemy import select

from fastcall.application.callback_admin import webhook_secret_aad
from fastcall_core.application.dto import utcnow
from fastcall_core.infrastructure.outbound_orm import (
    CallAnalysisModel,
    WebhookDeliveryModel,
    WebhookEndpointModel,
)


logger = logging.getLogger(__name__)


def result_changed_events_enabled():
    value = os.getenv("FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def analysis_projection(model):
    data = model.analysis_json or {}
    projection = {}
    for key in ("tags", "summary", "analyzed_at"):
        value = data.get(key)
        if value is not None:
            projection[key] = value
    if model.business_result:
        projection["business_result"] = model.business_result
    return projection


class WebhookWorker:
    def __init__(
        self, uow_factory, sender, secret_codec, *, max_attempts=10,
        poll_interval_sec=1, clock=utcnow, owner=None, result_changed_enabled=None,
        require_tenant_credentials=False,
    ):
        self.uow_factory = uow_factory
        self.sender = sender
        self.secret_codec = secret_codec
        self.max_attempts = max_attempts
        self.poll_interval_sec = poll_interval_sec
        self.clock = clock
        self.owner = owner or uuid.uuid4().hex
        self.result_changed_enabled = result_changed_enabled or result_changed_events_enabled
        self.require_tenant_credentials = require_tenant_credentials

    async def run_once(self):
        uow = self.uow_factory()
        try:
            deliveries = uow.webhook_worker.claim_due(
                self.clock(), self.owner,
                include_result_changed=self.result_changed_enabled(),
            )
            uow.commit()
        finally:
            uow.close()
        results = []
        for delivery in deliveries:
            outcome_uow = self.uow_factory()
            try:
                delivery = outcome_uow.session.get(WebhookDeliveryModel, delivery.id)
                task = outcome_uow.tasks.get(delivery.task_id)
                if (
                    task is None
                    or task.organization_id != delivery.organization_id
                    or task.tenant_id != delivery.tenant_id
                ):
                    raise RuntimeError("Webhook delivery ownership mismatch")
                endpoint = outcome_uow.session.get(WebhookEndpointModel, delivery.endpoint_id)
                if endpoint is None or endpoint.status != "active":
                    delivery.status = "cancelled"
                    delivery.delivery_owner = None
                    delivery.delivery_lease_until = None
                    outcome_uow.commit()
                    results.append((delivery.id, "cancelled"))
                    continue
                if delivery.waiting_analysis and delivery.attempt_count == 1:
                    self._freeze_payload(outcome_uow, delivery)
                secret = self._secret(outcome_uow, delivery.tenant_id)
                status = await self.sender.send(
                    delivery.endpoint_url, delivery.payload_json, delivery.event_id,
                    secret, event_type=delivery.event_type,
                )
                if 200 <= status < 300:
                    outcome_uow.webhook_worker.mark_delivered(
                        delivery.id, self.owner, status, self.clock()
                    )
                    outcome = "delivered"
                else:
                    outcome = outcome_uow.webhook_worker.mark_retry(
                        delivery.id, self.owner, f"HTTP {status}", self.clock(),
                        max_attempts=self.max_attempts, http_status=status,
                    )
                outcome_uow.commit()
                if outcome == "failed":
                    logger.error(
                        "Webhook delivery failed permanently id=%s attempts=%s",
                        delivery.id, delivery.attempt_count,
                    )
                results.append((delivery.id, outcome))
            except Exception as error:
                outcome_uow.rollback()
                outcome_uow.webhook_worker.mark_retry(
                    delivery.id, self.owner, type(error).__name__, self.clock(),
                    max_attempts=self.max_attempts,
                )
                outcome_uow.commit()
                results.append((delivery.id, "retrying"))
            finally:
                outcome_uow.close()
        return results

    def _secret(self, uow, tenant_id):
        record = uow.callbacks.get_secret(tenant_id)
        if record is None:
            raise RuntimeError("Webhook secret is unavailable")
        return self.secret_codec.decrypt(
            record.secret_ciphertext, record.key_version,
            aad=webhook_secret_aad(tenant_id),
        )

    @staticmethod
    def _freeze_payload(uow, delivery):
        analysis = None
        if delivery.call_id:
            analysis = uow.session.execute(
                select(CallAnalysisModel).where(
                    CallAnalysisModel.call_id == delivery.call_id
                )
            ).scalar_one_or_none()
        if analysis is not None:
            delivery.payload_json = {
                **delivery.payload_json, "analysis": analysis_projection(analysis)
            }
            delivery.analysis_status = "ready"
            if delivery.analysis_ready_at is None:
                delivery.analysis_ready_at = utcnow()
        else:
            delivery.analysis_status = "timed_out"
        delivery.waiting_analysis = False
        uow.session.flush()

    async def run(self, stop_event=None):
        stop_event = stop_event or asyncio.Event()
        while not stop_event.is_set():
            await self.run_once()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.poll_interval_sec)
            except asyncio.TimeoutError:
                pass
