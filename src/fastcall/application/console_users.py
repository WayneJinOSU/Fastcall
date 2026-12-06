import datetime
import secrets
import threading
import time

from sqlalchemy.exc import IntegrityError

from fastcall.domain.passwords import (
    generate_password,
    hash_password,
    normalize_email,
    validate_password_strength,
)
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.orm import ConsoleUserModel
from fastcall.application.ports import AuditEntry
from fastcall.application.pagination import decode_cursor, encode_cursor


ROLES = ("owner", "admin", "operator", "viewer")
ROLE_LEVEL = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}


def _audit(uow, actor, action, object_id, detail):
    uow.audits.append(AuditEntry(
        id=new_id("audit"), actor=actor, action=action, object_type="console_user",
        object_id=object_id, app_version_id=None, config_hash=None,
        detail_json=detail, created_at=utcnow(),
    ))


def user_view(user):
    return {
        "user_id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "role": user.role,
        "status": user.status,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
    }


class ConsoleUsersUseCase:
    def __init__(self, uow, clock=utcnow, organization_id=None):
        self.uow = uow
        self.clock = clock
        self.organization_id = organization_id

    def list_users(self):
        result = []
        for user in self.uow.console_users.list():
            item = user_view(user)
            if self.organization_id is not None:
                owner = self.uow.tenants.get_organization_membership(
                    self.organization_id, user.id
                )
                membership = self.uow.tenants.get_active_tenant_membership(user.id)
                item["organization_role"] = (
                    "owner" if owner is not None and owner.status == "active" else None
                )
                item["membership"] = None
                if membership is not None:
                    tenant = self.uow.tenants.get_tenant(membership.tenant_id)
                    item["membership"] = {
                        "tenant_id": membership.tenant_id,
                        "code": tenant.code if tenant is not None else None,
                        "name": tenant.name if tenant is not None else None,
                        "role": membership.role,
                    }
            result.append(item)
        return result

    def browse_users(self, search="", status="all", cursor=None, limit=20):
        search = (search or "").strip()
        status = "all" if status is None else status
        if status not in {"all", "active", "disabled"}:
            raise RobotConfigError("INVALID_USER_FILTER", "Console user status filter is invalid")
        scope = self.organization_id or "legacy"
        filters = {
            "resource": "console_users", "scope": f"organization:{scope}",
            "search": search, "status": status,
        }
        after = decode_cursor(cursor, filters)
        if after is not None:
            try:
                if not isinstance(after, list) or len(after) != 2 or not all(
                    isinstance(value, str) and value for value in after
                ):
                    raise ValueError("Cursor position must contain timestamp and id")
                after = [datetime.datetime.fromisoformat(after[0]), after[1]]
            except ValueError as error:
                raise RobotConfigError("INVALID_CURSOR", "Cursor position is invalid") from error
        users = self.uow.console_users.browse(search, status, after, limit)
        page = users[:limit]
        user_ids = [user.id for user in page]
        owners = {}
        memberships = {}
        tenants = {}
        if self.organization_id is not None:
            owners = {
                membership.user_id: membership
                for membership in self.uow.tenants.list_organization_memberships_for_users(
                    self.organization_id, user_ids
                )
                if membership.status == "active"
            }
            memberships = {
                membership.user_id: membership
                for membership in self.uow.tenants.list_active_tenant_memberships(user_ids)
            }
            tenants = {
                tenant.id: tenant for tenant in self.uow.tenants.list_tenants_by_ids([
                    membership.tenant_id for membership in memberships.values()
                ])
            }
        items = []
        for user in page:
            item = user_view(user)
            if self.organization_id is not None:
                owner = owners.get(user.id)
                membership = memberships.get(user.id)
                tenant = tenants.get(membership.tenant_id) if membership else None
                item["organization_role"] = "owner" if owner is not None else None
                item["membership"] = None
                if membership is not None:
                    item["membership"] = {
                        "tenant_id": membership.tenant_id,
                        "code": tenant.code if tenant else None,
                        "name": tenant.name if tenant else None,
                        "role": membership.role,
                    }
            items.append(item)
        next_cursor = None
        if len(users) > limit and page:
            last = page[-1]
            next_cursor = encode_cursor(filters, [last.created_at.isoformat(), last.id])
        return {
            "items": items, "total": self.uow.console_users.count(search, status),
            "next_cursor": next_cursor,
        }

    def create_user(self, email, display_name, role, actor, commit=True):
        return self._create_user(email, display_name, role, actor, "user.create", commit)

    def invite(self, email, display_name, role, actor, commit=True):
        return self._create_user(email, display_name, role, actor, "user.invite", commit)

    def _create_user(self, email, display_name, role, actor, audit_action, commit=True):
        email = normalize_email(email)
        display_name = (display_name or "").strip()
        if not email or "@" not in email or len(email) > 255:
            raise RobotConfigError("INVALID_EMAIL", "请输入有效邮箱")
        if not display_name:
            raise RobotConfigError("INVALID_DISPLAY_NAME", "显示名不能为空")
        if role not in ROLES:
            raise RobotConfigError("INVALID_ROLE", "无效角色")
        if self.uow.console_users.get_by_email(email):
            raise RobotConfigError("USER_EXISTS", "该邮箱已存在")
        now = self.clock()
        password = generate_password()
        user = ConsoleUserModel(
            id=new_id("user"), email=email, password_hash=hash_password(password),
            display_name=display_name, role=role, status="active",
            auth_version=0, created_at=now, updated_at=now,
        )
        try:
            self.uow.console_users.add(user)
            _audit(self.uow, actor, audit_action, user.id, {"email": email, "role": role})
            if commit:
                self.uow.commit()
        except IntegrityError as error:
            if commit:
                self.uow.rollback()
            raise RobotConfigError("USER_EXISTS", "该邮箱已存在") from error
        except Exception:
            if commit:
                self.uow.rollback()
            raise
        return {"user": user_view(user), "initial_password": password}

    def _get_mutable(self, user_id):
        if self.organization_id is not None:
            self.uow.tenants.get_organization_for_update(self.organization_id)
        user = self.uow.console_users.get_for_update(user_id)
        if user is None:
            raise RobotConfigError("USER_NOT_FOUND", "用户不存在")
        return user

    def _protect_last_owner(self, user, target_role=None, target_status=None):
        if self.organization_id is not None:
            disabling = target_status is not None and target_status != "active"
            if not disabling:
                return
            membership = self.uow.tenants.get_organization_membership(
                self.organization_id, user.id
            )
            if membership is None or membership.status != "active":
                return
            if self.uow.tenants.count_active_organization_owners(
                self.organization_id, for_update=True
            ) <= 1:
                raise RobotConfigError("LAST_OWNER", "不能停用最后一名 Organization owner")
            return
        if user.role != "owner" or user.status != "active":
            return
        demoting = target_role is not None and target_role != "owner"
        disabling = target_status is not None and target_status != "active"
        if not demoting and not disabling:
            return
        if self.uow.console_users.count_active_owners(for_update=True) <= 1:
            raise RobotConfigError("LAST_OWNER", "不能降级或停用最后一名管理员")

    def change_role(self, user_id, role, actor):
        if role not in ROLES:
            raise RobotConfigError("INVALID_ROLE", "无效角色")
        user = self._get_mutable(user_id)
        self._protect_last_owner(user, target_role=role)
        user.role = role
        user.auth_version += 1
        self.uow.console_users.save(user)
        try:
            _audit(self.uow, actor, "user.role_change", user.id, {"role": role})
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return user_view(user)

    def set_status(self, user_id, status, actor):
        if status not in ("active", "disabled"):
            raise RobotConfigError("INVALID_STATUS", "无效状态")
        user = self._get_mutable(user_id)
        self._protect_last_owner(user, target_status=status)
        user.status = status
        user.auth_version += 1
        self.uow.console_users.save(user)
        try:
            _audit(self.uow, actor, "user.status_change", user.id, {"status": status})
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return user_view(user)

    def reset_password(self, user_id, actor):
        user = self._get_mutable(user_id)
        password = generate_password()
        user.password_hash = hash_password(password)
        user.auth_version += 1
        self.uow.console_users.save(user)
        try:
            _audit(self.uow, actor, "user.password_reset", user.id, {})
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return {"user": user_view(user), "new_password": password}

    def change_password(self, user_id, new_password):
        user = self._get_mutable(user_id)
        validate_password_strength(new_password, user.email, user.display_name)
        user.password_hash = hash_password(new_password)
        user.auth_version += 1
        self.uow.console_users.save(user)
        self.uow.commit()
        return user_view(user)

    def audit_login_failure(self, email, actor):
        _audit(self.uow, actor, "user.login_failed", "console-login", {"email": email})
        self.uow.commit()


class LoginRateLimiter:
    """单实例内存限流：同一 IP+邮箱 15 分钟最多 5 次失败，重启清零。"""    """单实例内存限流：同一 IP+邮箱 15 分钟最多 5 次失败，重启清零。"""

    def __init__(self, max_failures=5, window_sec=900, clock=time.monotonic):
        self.max_failures = max_failures
        self.window_sec = window_sec
        self.clock = clock
        self._failures = {}
        self._lock = threading.Lock()

    def check(self, key):
        now = self.clock()
        with self._lock:
            entry = self._failures.get(key)
            if entry and now - entry[0] < self.window_sec and entry[1] >= self.max_failures:
                raise RobotConfigError("LOGIN_RATE_LIMITED", "尝试次数过多，请稍后再试")

    def fail(self, key):
        now = self.clock()
        with self._lock:
            self._failures = {
                k: v for k, v in self._failures.items() if now - v[0] < self.window_sec
            }
            entry = self._failures.get(key)
            self._failures[key] = (now, (entry[1] if entry else 0) + 1)

    def attempt(self, key):
        """锁内原子预占一次尝试；超过窗口内失败上限即拒绝，成功登录后由 reset 清零。"""
        now = self.clock()
        with self._lock:
            self._failures = {
                k: v for k, v in self._failures.items() if now - v[0] < self.window_sec
            }
            entry = self._failures.get(key)
            if entry and entry[1] >= self.max_failures:
                raise RobotConfigError("LOGIN_RATE_LIMITED", "尝试次数过多，请稍后再试")
            self._failures[key] = (now, (entry[1] if entry else 0) + 1)
    def reset(self, key):
        with self._lock:
            self._failures.pop(key, None)


def seed_console_owner(settings, uow, require_legacy_owner=True):
    """空表时把环境变量管理员迁为首位 owner（幂等）；非空表必须有 active owner。"""
    users = uow.console_users.list()
    if users:
        if require_legacy_owner and uow.console_users.count_active_owners() == 0:
            raise RuntimeError("Console 用户表中没有 active owner，启动失败")
        return
    actor = settings.console_admin_actor_id
    if not actor or not settings.console_admin_password_hash:
        raise RuntimeError(
            "首次启动需要 FASTCALL_CONSOLE_ADMIN_ACTOR_ID 与 FASTCALL_CONSOLE_ADMIN_PASSWORD_HASH"
        )
    if len(actor) > 40:
        raise RuntimeError("FASTCALL_CONSOLE_ADMIN_ACTOR_ID 长度不能超过 40")
    now = utcnow()
    uow.console_users.add(ConsoleUserModel(
        id=actor,
        email=normalize_email(actor),
        password_hash=settings.console_admin_password_hash,
        display_name=actor,
        role="owner",
        status="active",
        auth_version=0,
        created_at=now,
        updated_at=now,
    ))
    uow.commit()
