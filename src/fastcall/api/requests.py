import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreateAppRequest(RequestModel):
    app_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    name: str = Field(min_length=1, max_length=255)
    config: dict | None = None


class DuplicateAppRequest(RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)


class AppQuotaRequest(RequestModel):
    max_concurrent_calls: int | None = Field(ge=1, le=10000)
    calls_per_minute: int | None = Field(ge=1, le=10000)
    expected_quota_version: int = Field(ge=1)


class GlobalDialQuotaRequest(RequestModel):
    max_concurrent_calls: int = Field(ge=1, le=10000)
    calls_per_minute: int = Field(ge=1, le=10000)
    expected_quota_version: int = Field(ge=0)


class CreateTenantRequest(RequestModel):
    name: str = Field(min_length=1, max_length=255)


class TenantBillingRequest(RequestModel):
    enabled: bool
    currency: str = Field(default="CNY", pattern=r"^(CNY|USD|EUR)$")
    timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=64)


class BillingFxRequest(RequestModel):
    billing_period: str = Field(pattern=r"^\d{4}-\d{2}$")
    base_currency: str = Field(pattern=r"^(CNY|USD|EUR)$")
    quote_currency: str = Field(pattern=r"^(CNY|USD|EUR)$")
    rate: Decimal = Field(gt=0)
    source: str = Field(min_length=1, max_length=128)


class BillingCostRequest(RequestModel):
    scope_type: str = Field(pattern=r"^(call|trunk_period)$")
    call_id: str | None = None
    trunk_id: str | None = None
    billing_period: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    component: str = Field(pattern=r"^(line|ai)$")
    basis: str = Field(pattern=r"^(estimated|reconciled)$")
    amount: Decimal = Field(ge=0)
    currency: str = Field(pattern=r"^(CNY|USD|EUR)$")
    source: str = Field(min_length=1, max_length=64)
    source_ref: str = Field(min_length=1, max_length=255)
    coverage_start_at: datetime.datetime | None = None
    coverage_end_at: datetime.datetime | None = None
    is_complete: bool | None = None
    source_call_count: int | None = Field(default=None, ge=0)
    coverage_hash: str | None = Field(default=None, max_length=64)

    @field_validator("coverage_start_at", "coverage_end_at")
    @classmethod
    def require_offset(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("coverage time must include an offset")
        return value


class BillingAiSyncRequest(RequestModel):
    start_at: datetime.datetime
    end_at: datetime.datetime

    @field_validator("start_at", "end_at")
    @classmethod
    def require_offset(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("time must include an offset")
        return value


class BillingMarginRequest(RequestModel):
    reporting_currency: str = Field(default="CNY", pattern=r"^(CNY|USD|EUR)$")
    recalculate: bool = False


class BillingRateRequest(RequestModel):
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    number_type: str = Field(pattern=r"^(any|landline|mobile)$")
    destination_prefix: str = Field(pattern=r"^\+[0-9]{1,31}$")
    currency: str = Field(pattern=r"^(CNY|USD|EUR)$")
    unit_price_per_minute: Decimal = Field(ge=0)
    connection_fee: Decimal = Field(default=0, ge=0)
    effective_from: datetime.datetime
    effective_to: datetime.datetime | None = None

    @field_validator("effective_from", "effective_to")
    @classmethod
    def require_offset(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("effective time must include an offset")
        return value


class SupplierCostRateRequest(RequestModel):
    trunk_id: str = Field(min_length=1, max_length=40)
    country_code: str = Field(pattern=r"^[A-Z]{2}$")
    number_type: str = Field(pattern=r"^(any|landline|mobile)$")
    destination_prefix: str = Field(pattern=r"^\+[0-9]{1,31}$")
    currency: str = Field(pattern=r"^(CNY|USD|EUR)$")
    unit_cost_per_minute: Decimal = Field(ge=0)
    connection_fee: Decimal = Field(default=0, ge=0)
    minimum_billable_seconds: int = Field(default=0, ge=0)
    billing_increment_seconds: int = Field(default=1, gt=0)
    effective_from: datetime.datetime
    effective_to: datetime.datetime | None = None

    @field_validator("effective_from", "effective_to")
    @classmethod
    def require_offset(cls, value):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("effective time must include an offset")
        return value


class LineCostRecalculateRequest(RequestModel):
    expected_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)


class TenantStatusRequest(RequestModel):
    status: str


class DraftRequest(RequestModel):
    draft_revision: int = Field(ge=1)
    config: dict


class EnabledRequest(RequestModel):
    enabled: bool


class RevisionRequest(RequestModel):
    draft_revision: int = Field(ge=1)


class PublishRequest(RevisionRequest):
    config_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class RollbackRequest(RequestModel):
    robot_app_version_id: str = Field(min_length=1, max_length=40)


class ResolveRequest(RequestModel):
    robot_code: str = Field(min_length=1, max_length=128)
    tenant_id: str | None = Field(default=None, max_length=40)


class VoiceTestSessionRequest(RequestModel):
    draft_revision: int = Field(ge=1)
    variables: dict = Field(default_factory=dict)


class CallAnalysisRequest(RequestModel):
    business_result: str | None = Field(default=None, max_length=255)
    analysis: dict = Field(default_factory=dict)


class AgentSessionEventRequest(RequestModel):
    event_id: str = Field(min_length=1, max_length=255)
    claim_generation: int = Field(ge=1)
    agent_version: str = Field(min_length=1, max_length=128)
    occurred_at: datetime.datetime
    detail: dict = Field(default_factory=dict)

    @field_validator("occurred_at")
    @classmethod
    def require_offset(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include an offset")
        return value
