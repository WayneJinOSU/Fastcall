from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index,
    Numeric, String, UniqueConstraint,
)

from fastcall_core.infrastructure.orm import Base


class BillingCostEntryModel(Base):
    __tablename__ = "billing_cost_entry"
    __table_args__ = (
        UniqueConstraint("organization_id", "source", "source_ref", name="uq_cost_source"),
        CheckConstraint("scope_type IN ('call','trunk_period')", name="ck_cost_scope"),
        CheckConstraint(
            "(scope_type = 'call' AND call_id IS NOT NULL AND trunk_id IS NULL AND billing_period IS NOT NULL) "
            "OR (scope_type = 'trunk_period' AND call_id IS NULL AND trunk_id IS NOT NULL AND billing_period IS NOT NULL)",
            name="ck_cost_scope_fields",
        ),
        CheckConstraint("component IN ('line','ai')", name="ck_cost_component"),
        CheckConstraint("basis IN ('estimated','reconciled')", name="ck_cost_basis"),
        Index("ix_cost_scope", "organization_id", "tenant_id", "billing_period", "component"),
        Index("ix_cost_trunk_period", "trunk_id", "billing_period", "basis"),
    )

    id = Column(String(40), primary_key=True)
    entry_key = Column(String(255), nullable=False, unique=True)
    organization_id = Column(String(40), nullable=False)
    tenant_id = Column(String(40), nullable=True)
    scope_type = Column(String(16), nullable=False)
    call_id = Column(String(40), ForeignKey("outbound_call.id"), nullable=True)
    trunk_id = Column(String(40), nullable=True)
    billing_period = Column(String(7), nullable=True)
    component = Column(String(16), nullable=False)
    basis = Column(String(16), nullable=False)
    amount = Column(Numeric(18, 6), nullable=False)
    currency = Column(String(3), nullable=False)
    reporting_amount = Column(Numeric(18, 6), nullable=True)
    reporting_currency = Column(String(3), nullable=True)
    fx_rate_id = Column(String(40), nullable=True)
    source = Column(String(64), nullable=False)
    source_ref = Column(String(255), nullable=False)
    source_hash = Column(String(64), nullable=False)
    coverage_start_at = Column(DateTime(6), nullable=True)
    coverage_end_at = Column(DateTime(6), nullable=True)
    is_complete = Column(Boolean(), nullable=True)
    source_call_count = Column(BigInteger, nullable=True)
    coverage_hash = Column(String(64), nullable=True)
    revision = Column(BigInteger, nullable=False, default=1)
    recorded_by = Column(String(128), nullable=False)
    recorded_at = Column(DateTime(6), nullable=False)


class BillingFxRateModel(Base):
    __tablename__ = "billing_fx_rate"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "billing_period", "base_currency", "quote_currency", "version",
            name="uq_billing_fx_version",
        ),
        Index("ix_billing_fx_scope", "organization_id", "billing_period", "base_currency", "quote_currency"),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    billing_period = Column(String(7), nullable=False)
    base_currency = Column(String(3), nullable=False)
    quote_currency = Column(String(3), nullable=False)
    version = Column(BigInteger, nullable=False)
    rate = Column(Numeric(18, 8), nullable=False)
    source = Column(String(128), nullable=False)
    created_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
