import re
import uuid

from sqlalchemy.exc import IntegrityError

from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.records import AuditEntry
from fastcall_core.domain.errors import RobotConfigError
from fastcall.application.console_users import ConsoleUsersUseCase
from fastcall.application.pagination import decode_cursor, encode_cursor
from fastcall.domain.passwords import normalize_email
from fastcall.infrastructure.tenant_orm import (
    OrganizationMembershipModel, TenantMembershipModel, TenantModel,
)


def _membership_integrity_error(error):
    message = str(error).lower()
    if "console_user" in message and "email" in message:
        return RobotConfigError("USER_EXISTS", "该邮箱已存在")
    if "uq_tenant_membership_user" in message:
        return RobotConfigError("TENANT_MEMBERSHIP_EXISTS", "User is already a Tenant member")
    return RobotConfigError("TENANT_IDENTITY_CONFLICT", "Account already belongs to a Tenant")


class TenantAdminUseCase:
    def __init__(self, uow, scope, clock=utcnow):
        self.uow = uow
        self.scope = scope
        self.clock = clock

    def create_tenant(self, code, name, actor, mode, app_env, allowlist):
        allowed = (
            mode == "ga"
            or (mode == "test" and app_env == "test")
            or (mode == "allowlist" and code in allowlist)
        )
        if not allowed:
            raise RobotConfigError("CONSOLE_FORBIDDEN", "Tenant creation is not enabled")
        code = (code or "").strip() or f"tenant-{uuid.uuid4().hex}"
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", code):
            raise RobotConfigError("INVALID_TENANT_CODE", "Tenant code is invalid")
        name = name.strip()
        if not name:
            raise RobotConfigError("INVALID_TENANT_NAME", "Tenant name is required")
        self.uow.tenants.get_organization_for_update(self.scope.organization_id)
        if self.uow.tenants.get_tenant_by_code(self.scope.organization_id, code):
            raise RobotConfigError("TENANT_EXISTS", "Tenant code already exists")
        now = self.clock()
        tenant = TenantModel(
            id=new_id("tenant"), organization_id=self.scope.organization_id,
            code=code, name=name, status="active", created_at=now, updated_at=now,
        )
        try:
            self.uow.tenants.add_tenant(tenant)
            self._audit(actor, "tenant.create", tenant.id, {"code": code})
            self.uow.commit()
        except IntegrityError as error:
            self.uow.rollback()
            raise RobotConfigError("TENANT_EXISTS", "Tenant code already exists") from error
        return {"tenant_id": tenant.id, "code": tenant.code, "name": tenant.name}

    def browse_tenants(self, user_id, role, search="", status="all", cursor=None, limit=20):
        search = (search or "").strip()
        status = "all" if status is None else status
        if status not in {"all", "active", "disabled"} or (
            role != "owner" and status == "disabled"
        ):
            raise RobotConfigError("INVALID_TENANT_FILTER", "Tenant status filter is invalid")
        scope = self.scope.organization_id if role == "owner" else user_id
        filters = {
            "resource": "tenants", "scope": f"{role}:{scope}",
            "search": search, "status": status,
        }
        after = decode_cursor(cursor, filters)
        if after is not None and (
            not isinstance(after, list) or len(after) != 1
            or not isinstance(after[0], str) or not after[0]
        ):
            raise RobotConfigError("INVALID_CURSOR", "Cursor position is invalid")
        if role == "owner":
            tenants = self.uow.tenants.browse_organization_tenants(
                self.scope.organization_id, search, status, after, limit
            )
            total = self.uow.tenants.count_organization_tenants(
                self.scope.organization_id, search, status
            )
        else:
            tenants = self.uow.tenants.browse_active_user_tenants(
                user_id, search, after, limit
            )
            total = self.uow.tenants.count_active_user_tenants(user_id, search)
        page = tenants[:limit]
        next_cursor = None
        if len(tenants) > limit and page:
            next_cursor = encode_cursor(filters, [page[-1].code])
        return {
            "items": [
                {"tenant_id": tenant.id, "code": tenant.code, "name": tenant.name, "status": tenant.status}
                for tenant in page
            ],
            "total": total, "next_cursor": next_cursor,
        }

    def set_tenant_status(self, tenant_id, status, actor):
        if status not in {"active", "disabled"}:
            raise RobotConfigError("INVALID_TENANT_STATUS", "Tenant status is invalid")
        organization = self.uow.tenants.get_organization_for_update(self.scope.organization_id)
        if organization is None:
            raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
        tenant = self.uow.tenants.get_tenant_for_update(tenant_id)
        if tenant is None or tenant.organization_id != self.scope.organization_id:
            raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
        if (
            status != "active" and tenant.status == "active"
            and self.uow.tenants.count_active_organization_tenants(
                self.scope.organization_id, for_update=True
            ) <= 1
        ):
            raise RobotConfigError("LAST_ACTIVE_TENANT", "Cannot disable the last active Tenant")
        tenant.status = status
        tenant.updated_at = self.clock()
        self._audit(actor, "tenant.status_change", tenant.id, {"status": status}, object_type="tenant")
        self.uow.commit()
        return {
            "tenant_id": tenant.id, "code": tenant.code, "name": tenant.name,
            "status": tenant.status,
        }

    def list_members(self):
        result = []
        for membership in self.uow.tenants.list_tenant_memberships(self.scope.tenant_id):
            user = self.uow.console_users.get(membership.user_id)
            if user is not None:
                result.append(self._member_view(membership, user))
        return result

    def _lock_user(self, user_id):
        organization = self.uow.tenants.get_organization_for_update(self.scope.organization_id)
        if organization is None:
            raise RobotConfigError("TENANT_NOT_FOUND", "Organization not found")
        user = self.uow.console_users.get_for_update(user_id)
        if user is None:
            raise RobotConfigError("USER_NOT_FOUND", "Global user account not found")
        return user

    def _assert_unassigned(self, user):
        owner = self.uow.tenants.get_organization_membership(
            self.scope.organization_id, user.id
        )
        if owner is not None and owner.status == "active":
            raise RobotConfigError(
                "TENANT_IDENTITY_CONFLICT", "Organization owner cannot be a Tenant member"
            )
        active = self.uow.tenants.get_active_tenant_membership_for_update(user.id)
        if active is not None:
            raise RobotConfigError(
                "TENANT_IDENTITY_CONFLICT", "Account already belongs to a Tenant"
            )

    def _require_active_tenant(self, tenant_id):
        tenant = self.uow.tenants.get_tenant(tenant_id)
        if (
            tenant is None or tenant.organization_id != self.scope.organization_id
            or tenant.status != "active"
        ):
            raise RobotConfigError("TENANT_NOT_FOUND", "Active Tenant not found")
        return tenant

    def add_member(self, user_id, role, actor, email=None, commit=True):
        self._validate_role(role)
        if user_id is None and email is None:
            raise RobotConfigError("USER_NOT_FOUND", "Existing user_id or email is required")
        if user_id is None:
            account = self.uow.console_users.get_by_email(normalize_email(email))
            user_id = account.id if account is not None else None
        user = self._lock_user(user_id)
        if user.status != "active":
            raise RobotConfigError("USER_DISABLED", "Global user account is disabled")
        self._require_active_tenant(self.scope.tenant_id)
        self._assert_unassigned(user)
        if self.uow.tenants.get_tenant_membership(self.scope.tenant_id, user.id):
            raise RobotConfigError("TENANT_MEMBERSHIP_EXISTS", "User is already a Tenant member")
        now = self.clock()
        membership = TenantMembershipModel(
            id=new_id("tmem"), tenant_id=self.scope.tenant_id, user_id=user.id,
            role=role, status="active", created_at=now, updated_at=now,
        )
        try:
            self.uow.tenants.add_tenant_membership(membership)
            self._audit(actor, "tenant_membership.create", membership.id, {
                "tenant_id": self.scope.tenant_id, "role": role,
            })
            if commit:
                self.uow.commit()
        except IntegrityError as error:
            if commit:
                self.uow.rollback()
            raise _membership_integrity_error(error) from error
        except Exception:
            if commit:
                self.uow.rollback()
            raise
        return {"member": self._member_view(membership, user)}

    def create_account_and_assign(self, email, display_name, role, actor):
        try:
            created = ConsoleUsersUseCase(self.uow).create_user(
                email, display_name, "viewer", actor, commit=False
            )
            assigned = self.add_member(
                created["user"]["user_id"], role, actor, commit=False
            )
            self.uow.commit()
            return {**created, **assigned}
        except IntegrityError as error:
            self.uow.rollback()
            raise _membership_integrity_error(error) from error
        except Exception:
            self.uow.rollback()
            raise

    def transfer_membership(self, user_id, target_tenant_id, role, actor):
        self._validate_role(role)
        user = self._lock_user(user_id)
        if user.status != "active":
            raise RobotConfigError("USER_DISABLED", "Global user account is disabled")
        self._require_active_tenant(target_tenant_id)
        owner = self.uow.tenants.get_organization_membership(
            self.scope.organization_id, user.id
        )
        if owner is not None and owner.status == "active":
            raise RobotConfigError(
                "TENANT_IDENTITY_CONFLICT", "Organization owner has no Tenant membership"
            )
        current = self.uow.tenants.get_active_tenant_membership_for_update(user.id)
        target = self.uow.tenants.get_tenant_membership_for_update(target_tenant_id, user.id)
        if current is not None and current.tenant_id == target_tenant_id:
            if current.role != role:
                current.role = role
                current.updated_at = self.clock()
                user.auth_version += 1
                self.uow.console_users.save(user)
                self._audit(actor, "tenant_membership.transfer", current.id, {
                    "from_tenant_id": target_tenant_id,
                    "to_tenant_id": target_tenant_id, "role": role,
                })
            self.uow.commit()
            return {"member": self._member_view(current, user)}
        now = self.clock()
        try:
            if current is not None:
                current.status = "disabled"
                current.updated_at = now
                self.uow.session.flush()
            if target is None:
                target = TenantMembershipModel(
                    id=new_id("tmem"), tenant_id=target_tenant_id, user_id=user.id,
                    role=role, status="active", created_at=now, updated_at=now,
                )
                self.uow.tenants.add_tenant_membership(target)
            else:
                target.role = role
                target.status = "active"
                target.updated_at = now
            user.auth_version += 1
            self.uow.console_users.save(user)
            self._audit(actor, "tenant_membership.transfer", target.id, {
                "from_tenant_id": current.tenant_id if current is not None else None,
                "to_tenant_id": target_tenant_id, "role": role,
            })
            self.uow.commit()
        except IntegrityError as error:
            self.uow.rollback()
            raise _membership_integrity_error(error) from error
        except Exception:
            self.uow.rollback()
            raise
        return {"member": self._member_view(target, user)}

    def list_member_candidates(self, query=None):
        return [{
            "user_id": user.id, "email": user.email,
            "display_name": user.display_name, "status": user.status,
        } for user in self.uow.tenants.list_unassigned_user_candidates(
            self.scope.organization_id, query=query
        )]

    def list_organization_owners(self):
        result = []
        for membership in self.uow.tenants.list_organization_memberships(
            self.scope.organization_id
        ):
            user = self.uow.console_users.get(membership.user_id)
            if user is not None:
                result.append(self._member_view(membership, user))
        return result

    def assign_organization_owner(self, user_id, actor):
        user = self._lock_user(user_id)
        if user.status != "active":
            raise RobotConfigError("USER_DISABLED", "Global user account is disabled")
        if self.uow.tenants.get_active_tenant_membership_for_update(user.id) is not None:
            raise RobotConfigError(
                "TENANT_IDENTITY_CONFLICT", "Unassign the Tenant membership before assigning owner"
            )
        membership = self.uow.tenants.get_organization_membership_for_update(
            self.scope.organization_id, user_id
        )
        now = self.clock()
        if membership is None:
            membership = OrganizationMembershipModel(
                id=new_id("orgmem"), organization_id=self.scope.organization_id,
                user_id=user_id, role="owner", status="active",
                created_at=now, updated_at=now,
            )
            self.uow.tenants.add_organization_membership(membership)
        else:
            membership.status = "active"
            membership.updated_at = now
        self._audit(
            actor, "organization_owner.assign", membership.id,
            {"organization_id": self.scope.organization_id},
            object_type="organization_membership",
        )
        self.uow.commit()
        return self._member_view(membership, user)

    def remove_organization_owner(self, user_id, actor):
        self._lock_user(user_id)
        membership = self.uow.tenants.get_organization_membership_for_update(
            self.scope.organization_id, user_id
        )
        if membership is None or membership.status != "active":
            raise RobotConfigError("ORGANIZATION_OWNER_NOT_FOUND", "Organization owner not found")
        if self.uow.tenants.count_active_organization_owners(
            self.scope.organization_id, for_update=True
        ) <= 1:
            raise RobotConfigError("LAST_OWNER", "不能移除最后一名 Organization owner")
        membership.status = "disabled"
        membership.updated_at = self.clock()
        self._audit(
            actor, "organization_owner.remove", membership.id, {},
            object_type="organization_membership",
        )
        self.uow.commit()
        return self._member_view(membership, self.uow.console_users.get(user_id))

    def change_role(self, user_id, role, actor):
        self._validate_role(role)
        user = self._lock_user(user_id)
        membership = self.uow.tenants.get_tenant_membership_for_update(
            self.scope.tenant_id, user_id
        )
        if membership is None:
            raise RobotConfigError("TENANT_MEMBERSHIP_NOT_FOUND", "Tenant membership not found")
        if membership.role != role:
            membership.role = role
            membership.updated_at = self.clock()
            user.auth_version += 1
            self.uow.console_users.save(user)
        self._audit(actor, "tenant_membership.role_change", membership.id, {"role": role})
        self.uow.commit()
        return self._member_view(membership, self.uow.console_users.get(user_id))

    def set_status(self, user_id, status, actor):
        if status not in {"active", "disabled"}:
            raise RobotConfigError("INVALID_STATUS", "Invalid membership status")
        user = self._lock_user(user_id)
        membership = self.uow.tenants.get_tenant_membership_for_update(
            self.scope.tenant_id, user_id
        )
        if membership is None:
            raise RobotConfigError("TENANT_MEMBERSHIP_NOT_FOUND", "Tenant membership not found")
        if status == "active":
            if user.status != "active":
                raise RobotConfigError("USER_DISABLED", "Global user account is disabled")
            self._require_active_tenant(self.scope.tenant_id)
            self._assert_unassigned(user)
        membership.status = status
        membership.updated_at = self.clock()
        self._audit(actor, "tenant_membership.status_change", membership.id, {"status": status})
        self.uow.commit()
        return self._member_view(membership, self.uow.console_users.get(user_id))

    @staticmethod
    def _validate_role(role):
        if role not in {"admin", "operator", "viewer"}:
            raise RobotConfigError("INVALID_ROLE", "Invalid Tenant role")

    @staticmethod
    def _member_view(membership, user):
        return {
            "user_id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "role": membership.role,
            "status": membership.status,
        }

    def _audit(self, actor, action, object_id, detail, object_type="tenant_membership"):
        self.uow.audits.append(AuditEntry(
            id=new_id("audit"), actor=actor, action=action,
            object_type=object_type, object_id=object_id,
            app_version_id=None, config_hash=None, detail_json=detail,
            created_at=self.clock(),
        ))
