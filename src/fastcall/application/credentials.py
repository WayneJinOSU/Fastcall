import hashlib

from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import TenantScope


def hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def authenticate_credential(uow, token, kind, clock=utcnow):
    credential = uow.credentials.get_api_by_hash(hash_token(token), "tenant")
    now = clock()
    if (
        credential is None
        or credential.status != "active"
        or (credential.expires_at is not None and credential.expires_at <= now)
    ):
        raise RobotConfigError("UNAUTHORIZED", "Invalid token")
    tenant = uow.tenants.get_tenant(credential.tenant_id)
    if tenant is None or tenant.status != "active":
        raise RobotConfigError("UNAUTHORIZED", "Invalid token")
    organization = uow.tenants.get_organization(tenant.organization_id)
    if organization is None or organization.status != "active":
        raise RobotConfigError("UNAUTHORIZED", "Invalid token")
    return TenantScope(tenant.organization_id, tenant.id)
