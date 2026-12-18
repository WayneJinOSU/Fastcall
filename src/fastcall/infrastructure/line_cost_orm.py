from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Numeric, String,
    UniqueConstraint,
)

from fastcall_core.infrastructure.orm import Base


class SupplierCostRateVersionModel(Base):
    __tablename__ = "supplier_cost_rate_version"
    __table_args__ = (
        UniqueConstraint(
            "trunk_id", "destination_prefix", "number_type", "effective_from",
            name="uq_supplier_cost_rate_version",
        ),
        CheckConstraint("billing_increment_seconds > 0", name="ck_supplier_cost_increment"),
        CheckConstraint("minimum_billable_seconds >= 0", name="ck_supplier_cost_minimum"),
        CheckConstraint(
            "minimum_billable_seconds % billing_increment_seconds = 0",
            name="ck_supplier_cost_minimum_grid",
        ),
        CheckConstraint("unit_cost_per_minute >= 0", name="ck_supplier_cost_unit_nonnegative"),
        CheckConstraint("connection_fee >= 0", name="ck_supplier_cost_connection_nonnegative"),
        Index("ix_supplier_cost_rate_scope", "organization_id", "trunk_id", "effective_from"),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    trunk_id = Column(String(40), ForeignKey("sip_trunk.id"), nullable=False)
    country_code = Column(String(2), nullable=False)
    number_type = Column(String(16), nullable=False)
    destination_prefix = Column(String(32), nullable=False)
    currency = Column(String(3), nullable=False)
    unit_cost_per_minute = Column(Numeric(18, 6), nullable=False)
    connection_fee = Column(Numeric(18, 6), nullable=False, default=0)
    minimum_billable_seconds = Column(BigInteger, nullable=False, default=0)
    billing_increment_seconds = Column(BigInteger, nullable=False, default=1)
    effective_from = Column(DateTime(6), nullable=False)
    effective_to = Column(DateTime(6), nullable=True)
    created_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    revision = Column(BigInteger, nullable=False, default=1)


class CallLineCostEstimateModel(Base):
    __tablename__ = "call_line_cost_estimate"
    __table_args__ = (
        CheckConstraint(
            "status IN ('not_applicable','fact_pending','rate_required','estimated','stale','exception')",
            name="ck_line_cost_estimate_status",
        ),
        Index("ix_line_cost_estimate_period", "organization_id", "tenant_id", "billing_period", "call_id"),
        Index("ix_line_cost_estimate_retry", "status", "next_attempt_at", "call_id"),
    )

    call_id = Column(String(40), ForeignKey("outbound_call.id"), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    tenant_id = Column(String(40), nullable=False)
    billing_period = Column(String(7), nullable=True)
    trunk_id = Column(String(40), nullable=True)
    status = Column(String(16), nullable=False)
    reason_code = Column(String(64), nullable=True)
    retry_count = Column(BigInteger, nullable=False, default=0)
    next_attempt_at = Column(DateTime(6), nullable=True)
    state_version = Column(BigInteger, nullable=False, default=1)
    source_fact_version = Column(BigInteger, nullable=False, default=0)
    fact_hash = Column(String(64), nullable=True)
    input_hash = Column(String(64), nullable=True)
    rate_version_id = Column(String(40), nullable=True)
    rate_revision = Column(BigInteger, nullable=True)
    rate_effective_from = Column(DateTime(6), nullable=True)
    rate_effective_to = Column(DateTime(6), nullable=True)
    country_code = Column(String(2), nullable=True)
    number_type = Column(String(16), nullable=True)
    matched_prefix = Column(String(32), nullable=True)
    duration_microseconds = Column(BigInteger, nullable=True)
    actual_seconds = Column(BigInteger, nullable=True)
    charged_seconds = Column(BigInteger, nullable=True)
    unit_cost_per_minute = Column(Numeric(18, 6), nullable=True)
    connection_fee = Column(Numeric(18, 6), nullable=True)
    minimum_billable_seconds = Column(BigInteger, nullable=True)
    billing_increment_seconds = Column(BigInteger, nullable=True)
    currency = Column(String(3), nullable=True)
    unrounded_amount = Column(Numeric(18, 12), nullable=True)
    amount = Column(Numeric(18, 6), nullable=True)
    formula_version = Column(String(32), nullable=True)
    matcher_version = Column(String(32), nullable=True)
    reporting_amount = Column(Numeric(18, 6), nullable=True)
    reporting_currency = Column(String(3), nullable=True)
    fx_rate_id = Column(String(40), nullable=True)
    revision = Column(BigInteger, nullable=False, default=0)
    calculation_source = Column(String(16), nullable=True)
    calculated_at = Column(DateTime(6), nullable=True)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class LineCostEstimationStateModel(Base):
    __tablename__ = "line_cost_estimation_state"

    id = Column(BigInteger, primary_key=True, autoincrement=False)
    enabled_at = Column(DateTime(6), nullable=False)
