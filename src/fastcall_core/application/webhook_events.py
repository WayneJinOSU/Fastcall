import datetime

from sqlalchemy import select

from fastcall_core.application.dto import new_id
from fastcall_core.application.outbound_ports import WebhookDeliveryRecord
from fastcall_core.infrastructure.outbound_orm import WebhookEndpointModel


ANALYSIS_WAIT_SEC = 60


def active_endpoints(session, tenant_id):
    return session.execute(
        select(WebhookEndpointModel).where(
            WebhookEndpointModel.tenant_id == tenant_id,
            WebhookEndpointModel.status == "active",
        ).order_by(WebhookEndpointModel.created_at, WebhookEndpointModel.id)
    ).scalars().all()


def enqueue_event(
    uow, task, *, event_type, event_id, aggregate_type, aggregate_id,
    aggregate_revision, payload, now, contact_id=None, call_id=None,
    wait_for_analysis=False,
):
    endpoints = active_endpoints(uow.session, task.tenant_id)
    waiting = bool(wait_for_analysis and endpoints)
    for endpoint in endpoints:
        body = {**payload, "event_type": event_type}
        uow.webhook_deliveries.enqueue(WebhookDeliveryRecord(
            id=new_id("wh"),
            organization_id=task.organization_id, tenant_id=task.tenant_id,
            event_id=event_id,
            aggregate_type=aggregate_type, aggregate_id=aggregate_id,
            aggregate_revision=aggregate_revision,
            task_id=task.id, contact_id=contact_id, call_id=call_id,
            event_type=event_type,
            endpoint_id=endpoint.id, endpoint_url=endpoint.url,
            payload_json=body, status="pending",
            delivery_owner=None, delivery_lease_until=None,
            attempt_count=0,
            next_delivery_at=(
                now + datetime.timedelta(seconds=ANALYSIS_WAIT_SEC) if waiting else now
            ),
            last_http_status=None, last_error=None, delivered_at=None,
            created_at=now,
            waiting_analysis=waiting,
            analysis_wait_until=(
                now + datetime.timedelta(seconds=ANALYSIS_WAIT_SEC) if waiting else None
            ),
            analysis_ready_at=None,
            analysis_status="not_applicable",
        ))
