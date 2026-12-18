from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index,
    LargeBinary, Numeric, String, UniqueConstraint,
)

from fastcall_core.infrastructure.orm import Base


class BillingRateModel(Base):
    __tablename__ = "billing_rate"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "destination_prefix", "number_type", "effective_from",
            name="uq_billing_rate_version",
        ),
        Index("ix_billing_rate_scope", "organization_id", "tenant_id", "effective_from"),
        Index("ix_billing_rate_match", "tenant_id", "number_type", "destination_prefix"),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    tenant_id = Column(String(40), ForeignKey("tenant.id"), nullable=False)
    country_code = Column(String(2), nullable=False)
    number_type = Column(String(16), nullable=False)
    destination_prefix = Column(String(32), nullable=False)
    currency = Column(String(3), nullable=False)
    unit_price_per_minute = Column(Numeric(18, 6), nullable=False)
    connection_fee = Column(Numeric(18, 6), nullable=False, default=0)
    effective_from = Column(DateTime(6), nullable=False)
    effective_to = Column(DateTime(6), nullable=True)
    created_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    revision = Column(BigInteger, nullable=False, default=1)


class CallChargeModel(Base):
    __tablename__ = "call_charge"
    __table_args__ = (
        CheckConstraint(
            "status IN ('in_progress','fact_pending','rate_required','priced','exception','not_billable')",
            name="ck_call_charge_status",
        ),
        Index("ix_call_charge_scope", "organization_id", "tenant_id", "billing_period", "call_id"),
        Index("ix_call_charge_status", "status", "call_id"),
        Index("ix_call_charge_created", "created_at", "call_id"),
    )

    call_id = Column(String(40), ForeignKey("outbound_call.id"), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    tenant_id = Column(String(40), nullable=False)
    billing_period = Column(String(7), nullable=True)
    billing_eligible = Column(Boolean(), nullable=False, default=True)
    billing_policy_version = Column(BigInteger, nullable=False, default=0)
    eligibility_source = Column(String(32), nullable=False)
    destination_ciphertext = Column(LargeBinary(), nullable=False)
    destination_key_version = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False)
    reason_code = Column(String(64), nullable=True)
    communication_started_at = Column(DateTime(6), nullable=True)
    communication_ended_at = Column(DateTime(6), nullable=True)
    communication_channel_uuid = Column(String(64), nullable=True)
    billable_seconds = Column(BigInteger, nullable=True)
    source_fact_version = Column(BigInteger, nullable=False, default=0)
    rate_id = Column(String(40), nullable=True)
    country_code = Column(String(2), nullable=True)
    number_type = Column(String(16), nullable=True)
    matched_prefix = Column(String(32), nullable=True)
    unit_price_per_minute = Column(Numeric(18, 6), nullable=True)
    connection_fee = Column(Numeric(18, 6), nullable=True)
    currency = Column(String(3), nullable=True)
    rounding_mode = Column(String(32), nullable=True)
    amount_minor = Column(BigInteger, nullable=True)
    reporting_amount = Column(Numeric(18, 6), nullable=True)
    reporting_currency = Column(String(3), nullable=True)
    fx_rate_id = Column(String(40), nullable=True)
    charge_revision = Column(BigInteger, nullable=False, default=1)
    calculated_at = Column(DateTime(6), nullable=True)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)
