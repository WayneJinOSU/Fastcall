from sqlalchemy import func, or_, select

from fastcall.infrastructure.search import case_sensitive_contains
from fastcall_core.infrastructure.orm import ConsoleUserModel
from fastcall.infrastructure.tenant_orm import (
    OrganizationMembershipModel,
    OrganizationModel,
    TenantMembershipModel,
    TenantModel,
)


class SqlAlchemyTenantRepository:
    def __init__(self, session):
        self.session = session

    def get_organization(self, organization_id):
        return self.session.get(OrganizationModel, organization_id)

    def get_organization_for_update(self, organization_id):
        return self.session.execute(
            select(OrganizationModel).where(
                OrganizationModel.id == organization_id
            ).with_for_update()
        ).scalar_one_or_none()

    def get_tenant(self, tenant_id):
        return self.session.get(TenantModel, tenant_id)

    def list_tenants_by_ids(self, tenant_ids):
        if not tenant_ids:
            return []
        return self.session.execute(
            select(TenantModel).where(TenantModel.id.in_(tenant_ids))
        ).scalars().all()

    def get_tenant_for_update(self, tenant_id):
        return self.session.execute(
            select(TenantModel).where(TenantModel.id == tenant_id).with_for_update()
        ).scalar_one_or_none()

    def get_tenant_by_code(self, organization_id, code):
        return self.session.execute(
            select(TenantModel).where(
                TenantModel.organization_id == organization_id,
                TenantModel.code == code,
            )
        ).scalar_one_or_none()

    def add_organization(self, model):
        self.session.add(model)
        self.session.flush()

    def add_tenant(self, model):
        self.session.add(model)
        self.session.flush()

    def get_organization_membership(self, organization_id, user_id):
        return self.session.execute(
            select(OrganizationMembershipModel).where(
                OrganizationMembershipModel.organization_id == organization_id,
                OrganizationMembershipModel.user_id == user_id,
            )
        ).scalar_one_or_none()

    def list_organization_memberships_for_users(self, organization_id, user_ids):
        if not user_ids:
            return []
        return self.session.execute(
            select(OrganizationMembershipModel).where(
                OrganizationMembershipModel.organization_id == organization_id,
                OrganizationMembershipModel.user_id.in_(user_ids),
            )
        ).scalars().all()

    def get_organization_membership_for_update(self, organization_id, user_id):
        return self.session.execute(
            select(OrganizationMembershipModel).where(
                OrganizationMembershipModel.organization_id == organization_id,
                OrganizationMembershipModel.user_id == user_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def list_organization_memberships(self, organization_id):
        return self.session.execute(
            select(OrganizationMembershipModel).where(
                OrganizationMembershipModel.organization_id == organization_id,
                OrganizationMembershipModel.role == "owner",
            ).order_by(OrganizationMembershipModel.created_at, OrganizationMembershipModel.id)
        ).scalars().all()

    def count_active_organization_owners(self, organization_id, for_update=False):
        statement = select(func.count(OrganizationMembershipModel.id)).join(
            ConsoleUserModel, ConsoleUserModel.id == OrganizationMembershipModel.user_id
        ).where(
            OrganizationMembershipModel.organization_id == organization_id,
            OrganizationMembershipModel.role == "owner",
            OrganizationMembershipModel.status == "active",
            ConsoleUserModel.status == "active",
        )
        if for_update:
            statement = statement.with_for_update()
        return self.session.execute(statement).scalar_one()

    def get_tenant_membership(self, tenant_id, user_id):
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.tenant_id == tenant_id,
                TenantMembershipModel.user_id == user_id,
            )
        ).scalar_one_or_none()

    def get_tenant_membership_for_update(self, tenant_id, user_id):
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.tenant_id == tenant_id,
                TenantMembershipModel.user_id == user_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def list_tenant_memberships(self, tenant_id):
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.tenant_id == tenant_id,
            ).order_by(TenantMembershipModel.created_at, TenantMembershipModel.id)
        ).scalars().all()

    def get_active_tenant_membership(self, user_id):
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.user_id == user_id,
                TenantMembershipModel.status == "active",
            )
        ).scalar_one_or_none()

    def list_active_tenant_memberships(self, user_ids):
        if not user_ids:
            return []
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.user_id.in_(user_ids),
                TenantMembershipModel.status == "active",
            )
        ).scalars().all()

    def get_active_tenant_membership_for_update(self, user_id):
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.user_id == user_id,
                TenantMembershipModel.status == "active",
            ).with_for_update()
        ).scalar_one_or_none()

    def list_tenant_memberships_for_user(self, user_id):
        return self.session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.user_id == user_id,
            ).order_by(TenantMembershipModel.created_at, TenantMembershipModel.id)
        ).scalars().all()

    def list_unassigned_user_candidates(self, organization_id, query=None, limit=50):
        owner_exists = select(OrganizationMembershipModel.id).where(
            OrganizationMembershipModel.organization_id == organization_id,
            OrganizationMembershipModel.user_id == ConsoleUserModel.id,
            OrganizationMembershipModel.status == "active",
        ).exists()
        tenant_exists = select(TenantMembershipModel.id).where(
            TenantMembershipModel.user_id == ConsoleUserModel.id,
            TenantMembershipModel.status == "active",
        ).exists()
        statement = select(ConsoleUserModel).where(
            ConsoleUserModel.status == "active",
            ~owner_exists,
            ~tenant_exists,
        )
        if query:
            pattern = f"%{query}%"
            statement = statement.where(or_(
                ConsoleUserModel.email.contains(pattern),
                ConsoleUserModel.display_name.contains(pattern),
            ))
        return self.session.execute(
            statement.order_by(ConsoleUserModel.email).limit(limit)
        ).scalars().all()

    def count_active_tenant_members(self, tenant_id):
        return self.session.execute(
            select(func.count(TenantMembershipModel.id)).where(
                TenantMembershipModel.tenant_id == tenant_id,
                TenantMembershipModel.status == "active",
            )
        ).scalar_one()

    def add_organization_membership(self, model):
        self.session.add(model)
        self.session.flush()

    def add_tenant_membership(self, model):
        self.session.add(model)
        self.session.flush()

    def count_active_organization_tenants(self, organization_id, for_update=False):
        statement = select(func.count(TenantModel.id)).where(
            TenantModel.organization_id == organization_id,
            TenantModel.status == "active",
        )
        if for_update:
            statement = statement.with_for_update()
        return self.session.execute(statement).scalar_one()

    def list_organization_tenants(self, organization_id):
        return self.session.execute(
            select(TenantModel).where(
                TenantModel.organization_id == organization_id,
            ).order_by(TenantModel.code)
        ).scalars().all()

    def _browse_conditions(self, search, status):
        conditions = []
        if search:
            conditions.append(or_(
                case_sensitive_contains(TenantModel.code, search, self.session.bind.dialect.name),
                case_sensitive_contains(TenantModel.name, search, self.session.bind.dialect.name),
            ))
        if status in {"active", "disabled"}:
            conditions.append(TenantModel.status == status)
        return conditions

    def browse_organization_tenants(self, organization_id, search, status, after, limit):
        conditions = [TenantModel.organization_id == organization_id]
        conditions.extend(self._browse_conditions(search, status))
        if after:
            conditions.append(TenantModel.code > after[0])
        return self.session.execute(
            select(TenantModel).where(*conditions).order_by(TenantModel.code).limit(limit + 1)
        ).scalars().all()

    def count_organization_tenants(self, organization_id, search, status):
        return self.session.execute(
            select(func.count(TenantModel.id)).where(
                TenantModel.organization_id == organization_id,
                *self._browse_conditions(search, status),
            )
        ).scalar_one()

    def browse_active_user_tenants(self, user_id, search, after, limit):
        conditions = [
            TenantMembershipModel.user_id == user_id,
            TenantMembershipModel.status == "active",
            TenantModel.status == "active",
        ]
        conditions.extend(self._browse_conditions(search, "active"))
        if after:
            conditions.append(TenantModel.code > after[0])
        return self.session.execute(
            select(TenantModel).join(
                TenantMembershipModel, TenantMembershipModel.tenant_id == TenantModel.id
            ).where(*conditions).order_by(TenantModel.code).limit(limit + 1)
        ).scalars().all()

    def count_active_user_tenants(self, user_id, search):
        return self.session.execute(
            select(func.count(TenantModel.id)).join(
                TenantMembershipModel, TenantMembershipModel.tenant_id == TenantModel.id
            ).where(
                TenantMembershipModel.user_id == user_id,
                TenantMembershipModel.status == "active",
                TenantModel.status == "active",
                *self._browse_conditions(search, "active"),
            )
        ).scalar_one()

    def list_active_organization_tenants(self, organization_id):
        return self.session.execute(
            select(TenantModel).where(
                TenantModel.organization_id == organization_id,
                TenantModel.status == "active",
            ).order_by(TenantModel.code)
        ).scalars().all()

    def list_active_user_tenants(self, user_id):
        return self.session.execute(
            select(TenantModel).join(
                TenantMembershipModel, TenantMembershipModel.tenant_id == TenantModel.id
            ).where(
                TenantMembershipModel.user_id == user_id,
                TenantMembershipModel.status == "active",
                TenantModel.status == "active",
            ).order_by(TenantModel.code)
        ).scalars().all()
