from dataclasses import dataclass


DEFAULT_ORGANIZATION_ID = "org_default"
DEFAULT_TENANT_ID = "tenant_default"


@dataclass(frozen=True)
class TenantScope:
    organization_id: str
    tenant_id: str


DEFAULT_TENANT_SCOPE = TenantScope(DEFAULT_ORGANIZATION_ID, DEFAULT_TENANT_ID)
