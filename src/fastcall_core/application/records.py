import datetime
from dataclasses import dataclass

from fastcall_core.domain.tenancy import DEFAULT_ORGANIZATION_ID, DEFAULT_TENANT_ID


@dataclass
class RobotAppRecord:
    id: str
    app_code: str
    name: str
    enabled: bool
    draft_json: dict
    draft_revision: int
    created_at: datetime.datetime
    updated_at: datetime.datetime
    organization_id: str = DEFAULT_ORGANIZATION_ID
    tenant_id: str = DEFAULT_TENANT_ID
    max_concurrent_calls: int | None = None
    calls_per_minute: int | None = None
    next_dial_at: datetime.datetime | None = None
    quota_version: int = 1


@dataclass
class RobotVersionRecord:
    id: str
    app_id: str
    version_no: int
    source_draft_revision: int
    content_json: dict
    config_hash: str
    schema_version: str
    runtime_engine: str
    runtime_adapter: str
    runtime_catalog_version: str
    validation_report_json: dict
    validated_at: datetime.datetime
    created_by: str
    created_at: datetime.datetime


@dataclass
class RobotReleaseRecord:
    id: str
    app_id: str
    robot_app_version_id: str
    updated_by: str
    updated_at: datetime.datetime


@dataclass
class AuditEntry:
    id: str
    actor: str
    action: str
    object_type: str
    object_id: str
    app_version_id: str | None
    config_hash: str | None
    detail_json: dict
    created_at: datetime.datetime
