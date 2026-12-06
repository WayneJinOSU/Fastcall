import copy
import datetime

from fastcall_core.application.dto import new_id, utcnow
from fastcall.application.dto import app_view
from fastcall.application.pagination import decode_cursor, encode_cursor
from fastcall.application.ports import (
    AuditEntry,
    RobotAppRecord,
    RobotConfigUnitOfWork,
)
from fastcall.domain.contract import SCHEMA_VERSION
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE


def _get_app(uow, app_id: str, lock=False, tenant_id=DEFAULT_TENANT_SCOPE.tenant_id) -> RobotAppRecord:
    app = (
        uow.apps.get_for_update(app_id, tenant_id)
        if lock else uow.apps.get(app_id, tenant_id)
    )
    if app is None:
        raise RobotConfigError("ROBOT_APP_NOT_FOUND", "Robot app not found")
    return app


def _audit(uow, actor, action, app_id, detail, version_id=None, config_hash=None):
    uow.audits.append(AuditEntry(
        id=new_id("audit"),
        actor=actor,
        action=action,
        object_type="robot_app",
        object_id=app_id,
        app_version_id=version_id,
        config_hash=config_hash,
        detail_json=detail,
        created_at=utcnow(),
    ))


def _check_identity(config, app_code, name):
    if not isinstance(config, dict) or not isinstance(config.get("app"), dict):
        raise RobotConfigError("CONFIG_VALIDATION_FAILED", "config.app must be an object")
    app = config["app"]
    if set(app) != {"code", "name"} or app.get("code") != app_code or app.get("name") != name:
        raise RobotConfigError(
            "CONFIG_VALIDATION_FAILED",
            "config.app must contain only the current app code and name",
        )


class RobotAppsUseCase:
    def __init__(self, uow: RobotConfigUnitOfWork, scope=DEFAULT_TENANT_SCOPE):
        self.uow = uow
        self.scope = scope

    def list(self):
        apps = self.uow.apps.list(self.scope.tenant_id)
        active_counts = self.uow.calls.count_active_by_apps([app.id for app in apps])
        return [
            app_view(
                app, self.uow.releases.get(app.id),
                active_call_count=active_counts.get(app.id, 0),
            )
            for app in apps
        ]

    def browse(self, search="", status="all", cursor=None, limit=12):
        search = (search or "").strip()
        status = "all" if status is None else status
        if status not in {"all", "enabled", "disabled", "unpublished"}:
            raise RobotConfigError("INVALID_APP_FILTER", "Robot app status filter is invalid")
        filters = {
            "resource": "robot_apps", "scope": f"tenant:{self.scope.tenant_id}",
            "search": search, "status": status,
        }
        after = decode_cursor(cursor, filters)
        if after is not None and (
            not isinstance(after, list) or len(after) != 1
            or not isinstance(after[0], str) or not after[0]
        ):
            raise RobotConfigError("INVALID_CURSOR", "Cursor position is invalid")
        apps = self.uow.apps.browse(self.scope.tenant_id, search, status, after, limit)
        page = apps[:limit]
        releases = self.uow.releases.list_by_apps([app.id for app in page])
        active_counts = self.uow.calls.count_active_by_apps([app.id for app in page])
        next_cursor = None
        if len(apps) > limit and page:
            next_cursor = encode_cursor(filters, [page[-1].app_code])
        return {
            "items": [
                app_view(
                    app, releases.get(app.id),
                    active_call_count=active_counts.get(app.id, 0),
                )
                for app in page
            ],
            "total": self.uow.apps.count(self.scope.tenant_id, search, status),
            "next_cursor": next_cursor,
            "summary": self.uow.apps.summary(self.scope.tenant_id),
        }

    def get(self, app_id):
        app = _get_app(self.uow, app_id, tenant_id=self.scope.tenant_id)
        return app_view(
            app, self.uow.releases.get(app.id),
            active_call_count=self.uow.calls.count_active_by_app(app.id),
        )

    def create(self, app_code, name, config, actor):
        app_code = (app_code or "").strip() or new_id("robot")
        name = name.strip()
        if self.uow.apps.get_by_code(app_code, self.scope.tenant_id):
            raise RobotConfigError("ROBOT_APP_EXISTS", "app_code already exists")
        draft = copy.deepcopy(config) if config is not None else {
            "schema_version": SCHEMA_VERSION,
            "app": {"code": app_code, "name": name},
            "variables": [],
        }
        _check_identity(draft, app_code, name)
        now = utcnow()
        app = RobotAppRecord(
            id=new_id("app"),
            organization_id=self.scope.organization_id,
            tenant_id=self.scope.tenant_id,
            app_code=app_code,
            name=name,
            enabled=True,
            draft_json=draft,
            draft_revision=1,
            created_at=now,
            updated_at=now,
        )
        try:
            self.uow.apps.add(app)
            _audit(self.uow, actor, "app.create", app.id, {"draft_revision": 1})
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return app_view(app, active_call_count=0)

    def duplicate(self, app_id, name, actor):
        source = _get_app(self.uow, app_id, tenant_id=self.scope.tenant_id)
        name = (name or "").strip() or f"{source.name} 副本"
        base_code = source.app_code[:112]
        app_code = f"{base_code}-copy"
        suffix = 2
        while self.uow.apps.get_by_code(app_code, self.scope.tenant_id):
            app_code = f"{base_code}-copy-{suffix}"
            suffix += 1
        draft = copy.deepcopy(source.draft_json)
        draft["app"] = {"code": app_code, "name": name}
        return self.create(app_code, name, draft, actor)

    def update_draft(self, app_id, revision, config, actor):
        try:
            app = _get_app(
                self.uow, app_id, lock=True, tenant_id=self.scope.tenant_id
            )
            if app.draft_revision != revision:
                raise RobotConfigError("DRAFT_REVISION_CONFLICT", "Draft revision does not match")
            _check_identity(config, app.app_code, app.name)
            app.draft_json = copy.deepcopy(config)
            app.draft_revision += 1
            app.updated_at = utcnow()
            self.uow.apps.save(app)
            _audit(self.uow, actor, "draft.update", app.id, {"draft_revision": app.draft_revision})
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return app_view(app)

    def update_quota(
        self, app_id, max_concurrent_calls, calls_per_minute, expected_quota_version, actor
    ):
        values = (max_concurrent_calls, calls_per_minute)
        if (max_concurrent_calls is None) != (calls_per_minute is None) or any(
            value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10000
            )
            for value in values
        ):
            raise RobotConfigError(
                "INVALID_APP_QUOTA", "App concurrent calls and CPM must be configured together"
            )
        try:
            app = _get_app(
                self.uow, app_id, lock=True, tenant_id=self.scope.tenant_id
            )
            if app.quota_version != expected_quota_version:
                raise RobotConfigError(
                    "APP_QUOTA_VERSION_CONFLICT", "App quota has changed"
                )
            if (
                max_concurrent_calls is None
                and self.uow.tasks.has_nonterminal_app_mode_tasks(app.id)
            ):
                raise RobotConfigError(
                    "APP_QUOTA_IN_USE", "App quota is used by nonterminal tasks"
                )
            now = utcnow()
            if calls_per_minute is None:
                app.next_dial_at = None
            elif calls_per_minute != app.calls_per_minute:
                app.next_dial_at = now + datetime.timedelta(seconds=60 / calls_per_minute)
            app.max_concurrent_calls = max_concurrent_calls
            app.calls_per_minute = calls_per_minute
            app.quota_version += 1
            app.updated_at = now
            self.uow.apps.save_quota(app)
            _audit(self.uow, actor, "app.quota.update", app.id, {
                "max_concurrent_calls": max_concurrent_calls,
                "calls_per_minute": calls_per_minute,
                "quota_version": app.quota_version,
            })
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return app_view(
            app, active_call_count=self.uow.calls.count_active_by_app(app.id)
        )

    def set_enabled(self, app_id, enabled, actor):
        try:
            app = _get_app(
                self.uow, app_id, lock=True, tenant_id=self.scope.tenant_id
            )
            app.enabled = enabled
            app.updated_at = utcnow()
            self.uow.apps.save(app)
            _audit(self.uow, actor, "app.enabled", app.id, {"enabled": enabled})
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return app_view(app)

    def validate(self, app_id, revision, validate_use_case):
        app = _get_app(self.uow, app_id, tenant_id=self.scope.tenant_id)
        if app.draft_revision != revision:
            raise RobotConfigError("DRAFT_REVISION_CONFLICT", "Draft revision does not match")
        return validate_use_case.execute(app.draft_json).as_dict()
