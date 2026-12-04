from sqlalchemy import Column, Computed, DateTime, Index, Integer, LargeBinary, String, UniqueConstraint

from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.tenant_orm import TenantModel


class OrganizationModel(Base):
    __tablename__ = "organization"

    id = Column(String(40), primary_key=True)
    code = Column(String(128), nullable=False, unique=True)
    name = Column(String(255), nullable=False)
    status = Column(String(16), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class OrganizationMembershipModel(Base):
    __tablename__ = "organization_membership"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_org_membership_user"),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    user_id = Column(String(40), nullable=False)
    role = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class TenantMembershipModel(Base):
    __tablename__ = "tenant_membership"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_tenant_membership_user"),
        Index("ix_tenant_membership_user", "user_id", "status", "tenant_id"),
    )

    id = Column(String(40), primary_key=True)
    tenant_id = Column(String(40), nullable=False)
    user_id = Column(String(40), nullable=False)
    role = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class ApiCredentialModel(Base):
    __tablename__ = "api_credential"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_api_credential_hash"),
        Index("ix_api_credential_tenant", "tenant_id", "kind", "status"),
        Index("ix_api_credential_lookup", "lookup_prefix"),
    )

    id = Column(String(40), primary_key=True)
    tenant_id = Column(String(40), nullable=False)
    kind = Column(String(32), nullable=False)
    name = Column(String(255), nullable=False)
    token_hash = Column(String(64), nullable=False)
    lookup_prefix = Column(String(32), nullable=False)
    status = Column(String(16), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    expires_at = Column(DateTime(6), nullable=True)
    last_used_at = Column(DateTime(6), nullable=True)
    created_by = Column(String(128), nullable=False)
    token_ciphertext = Column(LargeBinary, nullable=True)
    token_key_version = Column(String(64), nullable=True)
    token_suffix = Column(String(8), nullable=True)
    active_main_tenant_id = Column(String(40), Computed(
        "CASE WHEN kind = 'tenant' AND status = 'active' THEN tenant_id ELSE NULL END"
    ), nullable=True, unique=True)


class WebhookTestRateModel(Base):
    __tablename__ = "webhook_test_rate"

    tenant_id = Column(String(40), primary_key=True)
    window_started_at = Column(DateTime(6), nullable=False)
    window_count = Column(Integer(), nullable=False)
    last_test_at = Column(DateTime(6), nullable=False)


class WebhookCredentialModel(Base):
    __tablename__ = "webhook_credential"

    tenant_id = Column(String(40), primary_key=True)
    secret_ciphertext = Column(LargeBinary, nullable=False)
    key_version = Column(String(64), nullable=False)
    secret_set_at = Column(DateTime(6), nullable=False)
