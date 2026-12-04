from sqlalchemy import select

from fastcall_core.infrastructure.outbound_orm import (
    OutboundTaskModel,
    WebhookDeliveryModel,
    WebhookEndpointModel,
)
from fastcall.infrastructure.tenant_orm import WebhookCredentialModel


class SqlAlchemyCallbackRepository:
    def __init__(self, session):
        self.session = session

    def list_endpoints(self, tenant_id):
        return self.session.execute(
            select(WebhookEndpointModel).where(
                WebhookEndpointModel.tenant_id == tenant_id,
                WebhookEndpointModel.status == "active",
            ).order_by(WebhookEndpointModel.created_at, WebhookEndpointModel.id)
        ).scalars().all()

    def get_endpoint(self, endpoint_id, tenant_id):
        return self.session.execute(
            select(WebhookEndpointModel).where(
                WebhookEndpointModel.id == endpoint_id,
                WebhookEndpointModel.tenant_id == tenant_id,
                WebhookEndpointModel.status == "active",
            )
        ).scalar_one_or_none()

    def get_endpoint_for_update(self, endpoint_id, tenant_id):
        return self.session.execute(
            select(WebhookEndpointModel).where(
                WebhookEndpointModel.id == endpoint_id,
                WebhookEndpointModel.tenant_id == tenant_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def add_endpoint(self, model):
        self.session.add(model)
        self.session.flush()

    def get_secret(self, tenant_id):
        return self.session.get(WebhookCredentialModel, tenant_id)

    def add_secret(self, model):
        self.session.add(model)
        self.session.flush()

    def cancel_pending_for_endpoint(self, endpoint_id):
        self.session.query(WebhookDeliveryModel).filter(
            WebhookDeliveryModel.endpoint_id == endpoint_id,
            WebhookDeliveryModel.status == "pending",
        ).update({"status": "cancelled"}, synchronize_session=False)
        self.session.flush()

    def issue_counts(self, tenant_id):
        rows = self.session.execute(
            select(WebhookDeliveryModel.status, WebhookDeliveryModel.attempt_count).where(
                WebhookDeliveryModel.tenant_id == tenant_id,
            )
        ).all()
        failed = sum(1 for status, _ in rows if status == "failed")
        retrying = sum(1 for status, attempts in rows if status == "pending" and attempts > 0)
        return failed, retrying

    def list_issues(self, tenant_id, limit=10):
        return self.session.execute(
            select(WebhookDeliveryModel, OutboundTaskModel.name).join(
                OutboundTaskModel, OutboundTaskModel.id == WebhookDeliveryModel.task_id
            ).where(
                WebhookDeliveryModel.tenant_id == tenant_id,
                WebhookDeliveryModel.status.in_(["failed", "pending"]),
                WebhookDeliveryModel.attempt_count > 0,
            ).order_by(WebhookDeliveryModel.created_at.desc()).limit(limit)
        ).all()

    def list_deliveries(self, task_id, tenant_id, status=None, limit=50, offset=0):
        statement = select(WebhookDeliveryModel).where(
            WebhookDeliveryModel.task_id == task_id,
            WebhookDeliveryModel.tenant_id == tenant_id,
        )
        if status:
            statement = statement.where(WebhookDeliveryModel.status == status)
        return self.session.execute(
            statement.order_by(WebhookDeliveryModel.created_at.desc()).limit(limit).offset(offset)
        ).scalars().all()

    def get_test_rate_for_update(self, tenant_id):
        from fastcall.infrastructure.tenant_orm import WebhookTestRateModel
        return self.session.get(WebhookTestRateModel, tenant_id, with_for_update=True)

    def add_test_rate(self, model):
        self.session.add(model)
        self.session.flush()
