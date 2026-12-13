from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)

from fastcall_core.infrastructure.orm import Base


def trunk_password_aad(trunk_id):
    return f"sip_trunk_secret:{trunk_id}:password"


class AdapterCellModel(Base):
    __tablename__ = "adapter_cell"

    id = Column(String(64), primary_key=True)
    dispatch_url = Column(String(255), nullable=False)
    admin_status = Column(String(16), nullable=False, default="enabled")
    max_concurrent_calls = Column(Integer(), nullable=False)
    adapter_boot_id = Column(String(40), nullable=True)
    registration_epoch = Column(BigInteger(), nullable=False, default=0)
    freeswitch_instance_id = Column(String(64), nullable=True)
    previous_freeswitch_instance_id = Column(String(64), nullable=True)
    lifecycle_drain_epoch = Column(BigInteger(), nullable=True)
    lifecycle_drain_boot_id = Column(String(40), nullable=True)
    last_heartbeat_at = Column(DateTime(6), nullable=True)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class SipTrunkModel(Base):
    __tablename__ = "sip_trunk"
    __table_args__ = (
        Index("ix_sip_trunk_org_status", "organization_id", "admin_status"),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False)
    code = Column(String(128), nullable=False, unique=True)
    display_name = Column(String(255), nullable=False)
    provider = Column(String(128), nullable=False)
    destination_prefix = Column(String(32), nullable=False)
    admin_status = Column(String(16), nullable=False)
    max_concurrent_calls = Column(Integer(), nullable=False)
    calls_per_minute = Column(Integer(), nullable=False)
    host = Column(String(255), nullable=False, default="")
    port = Column(Integer(), nullable=False, default=5060)
    transport = Column(String(8), nullable=False, default="udp")
    outbound_proxy = Column(String(255), nullable=True)
    auth_realm = Column(String(255), nullable=True)
    from_domain = Column(String(255), nullable=True)
    register = Column(Boolean(), nullable=False, default=True)
    sip_username = Column(String(255), nullable=False, default="")
    from_user = Column(String(255), nullable=False, default="")
    caller_id_in_from = Column(Boolean(), nullable=False, default=False)
    outbound_plus_replacement = Column(String(4), nullable=False, default="")
    config_revision = Column(BigInteger(), nullable=False, default=1)
    next_dial_at = Column(DateTime(6), nullable=True)
    last_dispatched_at = Column(DateTime(6), nullable=True)
    state_version = Column(BigInteger(), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class SipTrunkSecretModel(Base):
    __tablename__ = "sip_trunk_secret"

    trunk_id = Column(String(40), ForeignKey("sip_trunk.id"), primary_key=True)
    password_ciphertext = Column(LargeBinary(), nullable=False)
    password_key_version = Column(String(64), nullable=False)
    password_set_at = Column(DateTime(6), nullable=False)


class TenantTrunkGrantModel(Base):
    __tablename__ = "tenant_trunk_grant"
    __table_args__ = (
        UniqueConstraint("trunk_id", "tenant_id", name="uq_grant_trunk_tenant"),
        Index("ix_grant_tenant_status", "tenant_id", "status", "trunk_id"),
    )

    id = Column(String(40), primary_key=True)
    tenant_id = Column(String(40), nullable=False)
    trunk_id = Column(String(40), ForeignKey("sip_trunk.id"), nullable=False)
    status = Column(String(16), nullable=False)
    max_concurrent_calls = Column(Integer(), nullable=False)
    calls_per_minute = Column(Integer(), nullable=False)
    next_dial_at = Column(DateTime(6), nullable=True)
    last_dispatched_at = Column(DateTime(6), nullable=True)
    state_version = Column(BigInteger(), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)
    created_by = Column(String(128), nullable=False)


class SipTrunkHealthModel(Base):
    __tablename__ = "sip_trunk_health"
    __table_args__ = (
        Index("ix_health_trunk", "trunk_id"),
        Index("ix_health_probe_call", "recovering_probe_call_id"),
        Index(
            "ix_health_cell_writer",
            "cell_id", "freeswitch_instance_id", "registration_epoch",
        ),
    )

    cell_id = Column(
        String(64), ForeignKey("adapter_cell.id"), primary_key=True, default="cell-default"
    )
    trunk_id = Column(String(40), ForeignKey("sip_trunk.id"), primary_key=True)
    freeswitch_instance_id = Column(String(64), nullable=True)
    registration_epoch = Column(BigInteger(), nullable=False, default=0)
    inventory_present = Column(Boolean(), nullable=False)
    health_state = Column(String(16), nullable=False)
    registration_state = Column(String(32), nullable=False)
    observed_at = Column(DateTime(6), nullable=True)
    last_success_at = Column(DateTime(6), nullable=True)
    last_failure_at = Column(DateTime(6), nullable=True)
    consecutive_failures = Column(Integer(), nullable=False)
    consecutive_successes = Column(Integer(), nullable=False)
    last_error_code = Column(String(64), nullable=True)
    unhealthy_reason = Column(String(32), nullable=False)
    recent_window_started_at = Column(DateTime(6), nullable=True)
    recent_technical_failure_count = Column(Integer(), nullable=False)
    recent_distinct_failure_call_count = Column(Integer(), nullable=False)
    recovering_probe_call_id = Column(String(40), nullable=True)
    probe_lease_until = Column(DateTime(6), nullable=True)
    apply_state = Column(String(16), nullable=False, default="pending")
    applied_config_revision = Column(BigInteger(), nullable=True)
    health_observed_config_revision = Column(BigInteger(), nullable=True)
    apply_error = Column(String(64), nullable=True)
    apply_failed_at = Column(DateTime(6), nullable=True)
