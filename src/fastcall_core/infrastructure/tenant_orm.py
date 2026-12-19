from sqlalchemy import Column, DateTime, Index, String, UniqueConstraint

from fastcall_core.infrastructure.orm import Base


class TenantModel(Base):
    __tablename__ = "tenant"
    __table_args__ = (
        UniqueConstraint("organization_id", "code", name="uq_tenant_org_code"),
        Index("ix_tenant_org_status", "organization_id", "status"),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    code = Column(String(128), nullable=False)
    name = Column(String(255), nullable=False)
    status = Column(String(16), nullable=False)
    billing_started_at = Column(DateTime(6), nullable=True)
    billing_currency = Column(String(3), nullable=True)
    billing_timezone = Column(String(64), nullable=True)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)
