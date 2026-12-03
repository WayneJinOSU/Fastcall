from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.tenancy import DEFAULT_ORGANIZATION_ID, DEFAULT_TENANT_ID
from fastcall.infrastructure.tenant_orm import (
    OrganizationMembershipModel,
    OrganizationModel,
    TenantMembershipModel,
    TenantModel,
)


def seed_default_tenancy(
    uow, clock=utcnow, synchronize_legacy_roles=False, bootstrap_owner_id=None
):
    now = clock()
    organization = uow.tenants.get_organization(DEFAULT_ORGANIZATION_ID)
    if organization is None:
        organization = OrganizationModel(
            id=DEFAULT_ORGANIZATION_ID,
            code="default",
            name="Default Organization",
            status="active",
            created_at=now,
            updated_at=now,
        )
        uow.tenants.add_organization(organization)
    tenant = uow.tenants.get_tenant(DEFAULT_TENANT_ID)
    if tenant is None:
        tenant = TenantModel(
            id=DEFAULT_TENANT_ID,
            organization_id=DEFAULT_ORGANIZATION_ID,
            code="default",
            name="Default Tenant",
            status="active",
            created_at=now,
            updated_at=now,
        )
        uow.tenants.add_tenant(tenant)
    for user in uow.console_users.list():
        organization_membership = uow.tenants.get_organization_membership(
            organization.id, user.id
        )
        tenant_membership = uow.tenants.get_tenant_membership(tenant.id, user.id)
        if not synchronize_legacy_roles:
            if (
                user.id == bootstrap_owner_id
                and user.role == "owner"
                and organization_membership is None
            ):
                uow.tenants.add_organization_membership(OrganizationMembershipModel(
                    id=new_id("orgmem"), organization_id=organization.id, user_id=user.id,
                    role="owner", status=user.status, created_at=now, updated_at=now,
                ))
            continue
        if user.role == "owner":
            if organization_membership is None:
                organization_membership = OrganizationMembershipModel(
                    id=new_id("orgmem"), organization_id=organization.id, user_id=user.id,
                    role="owner", status=user.status, created_at=now, updated_at=now,
                )
                uow.tenants.add_organization_membership(organization_membership)
            if organization_membership.status != user.status:
                organization_membership.status = user.status
                organization_membership.updated_at = now
            if tenant_membership is not None and tenant_membership.status != "disabled":
                tenant_membership.status = "disabled"
                tenant_membership.updated_at = now
        elif user.role in {"admin", "operator", "viewer"}:
            if tenant_membership is None:
                tenant_membership = TenantMembershipModel(
                    id=new_id("tmem"), tenant_id=tenant.id, user_id=user.id,
                    role=user.role, status=user.status, created_at=now, updated_at=now,
                )
                uow.tenants.add_tenant_membership(tenant_membership)
            if tenant_membership.role != user.role or tenant_membership.status != user.status:
                tenant_membership.role = user.role
                tenant_membership.status = user.status
                tenant_membership.updated_at = now
            if organization_membership is not None and organization_membership.status != "disabled":
                organization_membership.status = "disabled"
                organization_membership.updated_at = now
    uow.commit()
    return organization, tenant
