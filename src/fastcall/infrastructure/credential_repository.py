from sqlalchemy import select

from fastcall.infrastructure.tenant_orm import ApiCredentialModel, WebhookCredentialModel


class SqlAlchemyCredentialRepository:
    def __init__(self, session):
        self.session = session

    def get_api_by_hash(self, token_hash, kind):
        return self.session.execute(
            select(ApiCredentialModel).where(
                ApiCredentialModel.token_hash == token_hash,
                ApiCredentialModel.kind == kind,
            )
        ).scalar_one_or_none()

    def get_active_main(self, tenant_id):
        return self.session.execute(
            select(ApiCredentialModel).where(
                ApiCredentialModel.tenant_id == tenant_id,
                ApiCredentialModel.kind == "tenant",
                ApiCredentialModel.status == "active",
            )
        ).scalar_one_or_none()

    def get_api(self, credential_id, tenant_id):
        return self.session.execute(
            select(ApiCredentialModel).where(
                ApiCredentialModel.id == credential_id,
                ApiCredentialModel.tenant_id == tenant_id,
            )
        ).scalar_one_or_none()

    def get_api_for_update(self, credential_id, tenant_id):
        return self.session.execute(
            select(ApiCredentialModel).where(
                ApiCredentialModel.id == credential_id,
                ApiCredentialModel.tenant_id == tenant_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def list_api(self, tenant_id):
        return self.session.execute(
            select(ApiCredentialModel).where(
                ApiCredentialModel.tenant_id == tenant_id,
            ).order_by(ApiCredentialModel.created_at, ApiCredentialModel.id)
        ).scalars().all()

    def add_api(self, model):
        self.session.add(model)
        self.session.flush()

    def get_webhook_by_ref(self, secret_ref):
        return self.session.execute(
            select(WebhookCredentialModel).where(
                WebhookCredentialModel.secret_ref == secret_ref,
            )
        ).scalar_one_or_none()

    def add_webhook(self, model):
        self.session.add(model)
        self.session.flush()

    def list_webhook(self, tenant_id):
        return self.session.execute(
            select(WebhookCredentialModel).where(
                WebhookCredentialModel.tenant_id == tenant_id,
            ).order_by(WebhookCredentialModel.created_at, WebhookCredentialModel.id)
        ).scalars().all()
