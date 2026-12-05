from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base

from fastcall_core.domain.tenancy import DEFAULT_ORGANIZATION_ID, DEFAULT_TENANT_ID


Base = declarative_base()


class RobotAppModel(Base):
    __tablename__ = "robot_app"
    __table_args__ = (
        UniqueConstraint("tenant_id", "app_code", name="uq_robot_app_tenant_code"),
        CheckConstraint(
            "(max_concurrent_calls IS NULL AND calls_per_minute IS NULL) OR "
            "(max_concurrent_calls IS NOT NULL AND calls_per_minute IS NOT NULL "
            "AND max_concurrent_calls BETWEEN 1 AND 10000 "
            "AND calls_per_minute BETWEEN 1 AND 10000)",
            name="ck_robot_app_quota",
        ),
    )

    id = Column(String(40), primary_key=True)
    organization_id = Column(String(40), nullable=False, server_default=DEFAULT_ORGANIZATION_ID)
    tenant_id = Column(String(40), nullable=False, server_default=DEFAULT_TENANT_ID)
    app_code = Column(String(128), nullable=False)
    name = Column(String(255), nullable=False)
    enabled = Column(Boolean(), nullable=False)
    draft_json = Column(JSON(), nullable=False)
    draft_revision = Column(BigInteger(), nullable=False)
    max_concurrent_calls = Column(Integer(), nullable=True)
    calls_per_minute = Column(Integer(), nullable=True)
    next_dial_at = Column(DateTime(6), nullable=True)
    quota_version = Column(BigInteger(), nullable=False, default=1, server_default="1")
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class RobotAppVersionModel(Base):
    __tablename__ = "robot_app_version"
    __table_args__ = (
        UniqueConstraint("app_id", "version_no", name="uq_robot_version_no"),
        UniqueConstraint("app_id", "config_hash", name="uq_robot_version_hash"),
        Index("ix_robot_version_draft", "app_id", "source_draft_revision"),
        Index("ix_robot_version_config_hash", "config_hash"),
    )

    id = Column(String(40), primary_key=True)
    app_id = Column(String(40), ForeignKey("robot_app.id"), nullable=False)
    version_no = Column(BigInteger(), nullable=False)
    source_draft_revision = Column(BigInteger(), nullable=False)
    content_json = Column(JSON(), nullable=False)
    config_hash = Column(String(71), nullable=False)
    schema_version = Column(String(32), nullable=False)
    runtime_engine = Column(String(32), nullable=False)
    runtime_adapter = Column(String(64), nullable=False)
    runtime_catalog_version = Column(String(32), nullable=False)
    validation_report_json = Column(JSON(), nullable=False)
    validated_at = Column(DateTime(6), nullable=False)
    created_by = Column(String(128), nullable=False)
    created_at = Column(DateTime(6), nullable=False)


class RobotReleaseModel(Base):
    __tablename__ = "robot_release"

    id = Column(String(40), primary_key=True)
    app_id = Column(String(40), ForeignKey("robot_app.id"), nullable=False, unique=True)
    robot_app_version_id = Column(
        String(40), ForeignKey("robot_app_version.id"), nullable=False
    )
    updated_by = Column(String(128), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)


class RobotConfigAuditLogModel(Base):
    __tablename__ = "robot_config_audit_log"

    id = Column(String(40), primary_key=True)
    actor = Column(String(128), nullable=False)
    action = Column(String(64), nullable=False)
    object_type = Column(String(64), nullable=False)
    object_id = Column(String(40), nullable=False)
    app_version_id = Column(String(40), nullable=True)
    config_hash = Column(String(71), nullable=True)
    detail_json = Column(JSON(), nullable=False)
    created_at = Column(DateTime(6), nullable=False)


class ConsoleUserModel(Base):
    __tablename__ = "console_user"

    id = Column(String(40), primary_key=True)
    email = Column(String(255), nullable=False, unique=True)
    password_hash = Column(String(255), nullable=False)
    display_name = Column(String(255), nullable=False)
    role = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False)
    auth_version = Column(BigInteger(), nullable=False)
    created_at = Column(DateTime(6), nullable=False)
    updated_at = Column(DateTime(6), nullable=False)
