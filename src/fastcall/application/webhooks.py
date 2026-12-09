import asyncio
import logging
import os
import uuid

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from fastcall.application.callback_admin import webhook_secret_aad
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError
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
        results = []
        for _ in range(20):
            attempt_owner = f"{self.owner[:31]}:{uuid.uuid4().hex}"
            delivery_id = None
            uow = self.uow_factory()
            try:
                deliveries = uow.webhook_worker.claim_due(
                    self.clock(), attempt_owner,
                    include_result_changed=self.result_changed_enabled(),
                )
                if not deliveries:
                    uow.rollback()
                    break
                delivery = deliveries[0]
                delivery_id = delivery.id
                task = uow.tasks.get(delivery.task_id)
                if (
                    task is None
                    or task.organization_id != delivery.organization_id
                    or task.tenant_id != delivery.tenant_id
                ):
                    raise RuntimeError("Webhook delivery ownership mismatch")
                endpoint = uow.session.get(WebhookEndpointModel, delivery.endpoint_id)
                if endpoint is None or endpoint.status != "active":
                    delivery.status = "cancelled"
                    delivery.delivery_owner = None
                    delivery.delivery_lease_until = None
                    uow.commit()
                    results.append((delivery.id, "cancelled"))
                    continue
                if delivery.waiting_analysis:
                    self._freeze_payload(uow, delivery)
                uow.commit()
                endpoint_url = delivery.endpoint_url
                payload_json = delivery.payload_json
                event_id = delivery.event_id
                event_type = delivery.event_type
                tenant_id = delivery.tenant_id
                attempt_count = delivery.attempt_count
            except SQLAlchemyError as error:
                uow.rollback()
                if delivery_id is None:
                    raise
                outcome = self._retry_delivery(
                    delivery_id, attempt_owner, type(error).__name__
                )
                results.append((delivery_id, outcome))
                continue
            except Exception as error:
                if delivery_id is None:
                    uow.rollback()
                    raise
                outcome = self._retry_claimed_delivery(
                    uow, delivery_id, attempt_owner, type(error).__name__
                )
                results.append((delivery_id, outcome))
                continue
            finally:
                uow.close()

            outcome_uow = self.uow_factory()
            try:
                secret = self._secret(outcome_uow, tenant_id)
                status = await self.sender.send(
                    endpoint_url, payload_json, event_id,
                    secret, event_type=event_type,
                )
                if 200 <= status < 300:
                    outcome_uow.webhook_worker.mark_delivered(
                        delivery_id, attempt_owner, status, self.clock()
                    )
                    outcome = "delivered"
                else:
                    outcome = outcome_uow.webhook_worker.mark_retry(
                        delivery_id, attempt_owner, f"HTTP {status}", self.clock(),
                        max_attempts=self.max_attempts, http_status=status,
                    )
                outcome_uow.commit()
            except Exception as error:
                outcome_uow.rollback()
                outcome = self._retry_delivery(
                    delivery_id, attempt_owner, type(error).__name__
                )
            finally:
                outcome_uow.close()
            if outcome == "failed":
                logger.error(
                    "Webhook delivery failed permanently id=%s attempts=%s",
                    delivery_id, attempt_count,
                )
            results.append((delivery_id, outcome))
        return results

    def _retry_claimed_delivery(self, uow, delivery_id, attempt_owner, error):
        try:
            outcome = uow.webhook_worker.mark_retry(
                delivery_id, attempt_owner, error, self.clock(),
                max_attempts=self.max_attempts,
            )
            uow.commit()
            return outcome
        except RobotConfigError as error:
            uow.rollback()
            if error.code == "WEBHOOK_LEASE_LOST":
                logger.info(
                    "Webhook delivery attempt superseded id=%s owner=%s",
                    delivery_id, attempt_owner,
                )
                return "lease_lost"
            raise

    def _retry_delivery(self, delivery_id, attempt_owner, error):
        uow = self.uow_factory()
        try:
            return self._retry_claimed_delivery(
                uow, delivery_id, attempt_owner, error
            )
        finally:
            uow.close()

    def _secret(self, uow, tenant_id):
        record = uow.callbacks.get_secret(tenant_id)
        if record is None:
            raise RuntimeError("Webhook secret is unavailable")
        return self.secret_codec.decrypt(
            record.secret_ciphertext, record.key_version,
            aad=webhook_secret_aad(tenant_id),
        )

    def _freeze_payload(self, uow, delivery):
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
                delivery.analysis_ready_at = self.clock()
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
