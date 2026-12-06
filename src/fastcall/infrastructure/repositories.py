from sqlalchemy import case, func, or_, select, tuple_

from fastcall_core.application.dto import utcnow
from fastcall_core.domain.tenancy import DEFAULT_TENANT_ID

from fastcall.infrastructure.search import case_sensitive_contains
from fastcall.application.ports import (
    AuditEntry,
    RobotAppRecord,
    RobotReleaseRecord,
    RobotVersionRecord,
)
from fastcall_core.infrastructure.orm import (
    ConsoleUserModel,
    RobotAppModel,
    RobotAppVersionModel,
    RobotConfigAuditLogModel,
    RobotReleaseModel,
)


def _app_record(model):
    return RobotAppRecord(
        id=model.id, organization_id=model.organization_id, tenant_id=model.tenant_id,
        app_code=model.app_code, name=model.name, enabled=model.enabled,
        draft_json=model.draft_json, draft_revision=model.draft_revision,
        max_concurrent_calls=model.max_concurrent_calls,
        calls_per_minute=model.calls_per_minute,
        next_dial_at=model.next_dial_at, quota_version=model.quota_version,
        created_at=model.created_at, updated_at=model.updated_at,
    )


def _version_record(model):
    return RobotVersionRecord(
        id=model.id, app_id=model.app_id, version_no=model.version_no,
        source_draft_revision=model.source_draft_revision,
        content_json=model.content_json, config_hash=model.config_hash,
        schema_version=model.schema_version, runtime_engine=model.runtime_engine,
        runtime_adapter=model.runtime_adapter,
        runtime_catalog_version=model.runtime_catalog_version,
        validation_report_json=model.validation_report_json,
        validated_at=model.validated_at, created_by=model.created_by,
        created_at=model.created_at,
    )


def _release_record(model):
    return RobotReleaseRecord(
        id=model.id, app_id=model.app_id,
        robot_app_version_id=model.robot_app_version_id,
        updated_by=model.updated_by, updated_at=model.updated_at,
    )


class SqlAlchemyRobotAppRepository:
    def __init__(self, session):
        self.session = session

    def list(self, tenant_id=DEFAULT_TENANT_ID):
        models = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.tenant_id == tenant_id,
            ).order_by(RobotAppModel.app_code)
        ).scalars().all()
        return [_app_record(model) for model in models]

    def _browse_conditions(self, tenant_id, search, status):
        conditions = [RobotAppModel.tenant_id == tenant_id]
        release_exists = select(RobotReleaseModel.id).where(
            RobotReleaseModel.app_id == RobotAppModel.id
        ).exists()
        if search:
            conditions.append(or_(
                case_sensitive_contains(RobotAppModel.app_code, search, self.session.bind.dialect.name),
                case_sensitive_contains(RobotAppModel.name, search, self.session.bind.dialect.name),
            ))
        if status == "enabled":
            conditions.append(RobotAppModel.enabled.is_(True))
        elif status == "disabled":
            conditions.append(RobotAppModel.enabled.is_(False))
        elif status == "unpublished":
            conditions.append(~release_exists)
        return conditions, release_exists

    def browse(self, tenant_id, search, status, after, limit):
        conditions, _ = self._browse_conditions(tenant_id, search, status)
        if after:
            conditions.append(RobotAppModel.app_code > after[0])
        models = self.session.execute(
            select(RobotAppModel).where(*conditions)
            .order_by(RobotAppModel.app_code).limit(limit + 1)
        ).scalars().all()
        return [_app_record(model) for model in models]

    def count(self, tenant_id, search, status):
        conditions, _ = self._browse_conditions(tenant_id, search, status)
        return self.session.execute(
            select(func.count(RobotAppModel.id)).where(*conditions)
        ).scalar_one()

    def summary(self, tenant_id):
        conditions, release_exists = self._browse_conditions(tenant_id, "", "all")
        row = self.session.execute(
            select(
                func.count(RobotAppModel.id),
                func.coalesce(func.sum(case((RobotAppModel.enabled, 1), else_=0)), 0),
                func.coalesce(func.sum(case((~release_exists, 1), else_=0)), 0),
            ).where(*conditions)
        ).one()
        total, enabled, unpublished = (int(value) for value in row)
        return {
            "total": total, "enabled": enabled, "disabled": total - enabled,
            "unpublished": unpublished,
        }

    def get(self, app_id, tenant_id=DEFAULT_TENANT_ID):
        model = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.id == app_id,
                RobotAppModel.tenant_id == tenant_id,
            )
        ).scalar_one_or_none()
        return _app_record(model) if model else None

    def get_for_update(self, app_id, tenant_id=DEFAULT_TENANT_ID):
        model = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.id == app_id,
                RobotAppModel.tenant_id == tenant_id,
            ).with_for_update()
        ).scalar_one_or_none()
        return _app_record(model) if model else None

    def get_by_code(self, app_code, tenant_id=DEFAULT_TENANT_ID):
        model = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.app_code == app_code,
                RobotAppModel.tenant_id == tenant_id,
            )
        ).scalar_one_or_none()
        return _app_record(model) if model else None

    def get_by_code_for_update(self, app_code, tenant_id=DEFAULT_TENANT_ID):
        model = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.app_code == app_code,
                RobotAppModel.tenant_id == tenant_id,
            ).with_for_update()
        ).scalar_one_or_none()
        return _app_record(model) if model else None

    def add(self, record):
        self.session.add(RobotAppModel(**record.__dict__))
        self.session.flush()

    def save(self, record):
        model = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.id == record.id,
                RobotAppModel.tenant_id == record.tenant_id,
            )
        ).scalar_one()
        for field in ("name", "enabled", "draft_json", "draft_revision", "updated_at"):
            setattr(model, field, getattr(record, field))
        self.session.flush()

    def save_quota(self, record):
        model = self.session.execute(
            select(RobotAppModel).where(
                RobotAppModel.id == record.id,
                RobotAppModel.tenant_id == record.tenant_id,
            )
        ).scalar_one()
        for field in (
            "max_concurrent_calls", "calls_per_minute", "next_dial_at",
            "quota_version", "updated_at",
        ):
            setattr(model, field, getattr(record, field))
        self.session.flush()


class SqlAlchemyRobotVersionRepository:
    def __init__(self, session):
        self.session = session

    def list(self, app_id):
        models = self.session.execute(
            select(RobotAppVersionModel)
            .where(RobotAppVersionModel.app_id == app_id)
            .order_by(RobotAppVersionModel.version_no.desc())
        ).scalars().all()
        return [_version_record(model) for model in models]

    def get_by_id(self, version_id):
        model = self.session.get(RobotAppVersionModel, version_id)
        return _version_record(model) if model else None

    def get(self, app_id, version_id):
        model = self.session.execute(
            select(RobotAppVersionModel).where(
                RobotAppVersionModel.app_id == app_id,
                RobotAppVersionModel.id == version_id,
            )
        ).scalar_one_or_none()
        return _version_record(model) if model else None

    def get_by_no(self, app_id, version_no):
        model = self.session.execute(
            select(RobotAppVersionModel).where(
                RobotAppVersionModel.app_id == app_id,
                RobotAppVersionModel.version_no == version_no,
            )
        ).scalar_one_or_none()
        return _version_record(model) if model else None

    def get_by_hash(self, app_id, config_hash):
        model = self.session.execute(
            select(RobotAppVersionModel).where(
                RobotAppVersionModel.app_id == app_id,
                RobotAppVersionModel.config_hash == config_hash,
            )
        ).scalar_one_or_none()
        return _version_record(model) if model else None

    def next_version_no(self, app_id):
        current = self.session.execute(
            select(func.max(RobotAppVersionModel.version_no)).where(
                RobotAppVersionModel.app_id == app_id
            )
        ).scalar()
        return (current or 0) + 1

    def add(self, record):
        self.session.add(RobotAppVersionModel(**record.__dict__))
        self.session.flush()


class SqlAlchemyRobotReleaseRepository:
    def __init__(self, session):
        self.session = session

    def get(self, app_id):
        model = self.session.execute(
            select(RobotReleaseModel).where(RobotReleaseModel.app_id == app_id)
        ).scalar_one_or_none()
        return _release_record(model) if model else None

    def list_by_apps(self, app_ids):
        if not app_ids:
            return {}
        models = self.session.execute(
            select(RobotReleaseModel).where(RobotReleaseModel.app_id.in_(app_ids))
        ).scalars().all()
        return {model.app_id: _release_record(model) for model in models}

    def get_for_update(self, app_id):
        model = self.session.execute(
            select(RobotReleaseModel).where(RobotReleaseModel.app_id == app_id).with_for_update()
        ).scalar_one_or_none()
        return _release_record(model) if model else None

    def add(self, record):
        self.session.add(RobotReleaseModel(**record.__dict__))
        self.session.flush()

    def save(self, record):
        model = self.session.get(RobotReleaseModel, record.id)
        model.robot_app_version_id = record.robot_app_version_id
        model.updated_by = record.updated_by
        model.updated_at = record.updated_at
        self.session.flush()


class SqlAlchemyAuditLogRepository:
    def __init__(self, session):
        self.session = session

    def append(self, entry: AuditEntry):
        self.session.add(RobotConfigAuditLogModel(**entry.__dict__))
        self.session.flush()


class SqlAlchemyConsoleUserRepository:
    def __init__(self, session):
        self.session = session

    def list(self):
        return self.session.execute(
            select(ConsoleUserModel).order_by(ConsoleUserModel.created_at, ConsoleUserModel.id)
        ).scalars().all()

    def _browse_conditions(self, search, status):
        conditions = []
        if search:
            conditions.append(or_(
                case_sensitive_contains(ConsoleUserModel.email, search, self.session.bind.dialect.name),
                case_sensitive_contains(ConsoleUserModel.display_name, search, self.session.bind.dialect.name),
            ))
        if status in {"active", "disabled"}:
            conditions.append(ConsoleUserModel.status == status)
        return conditions

    def browse(self, search, status, after, limit):
        conditions = self._browse_conditions(search, status)
        if after:
            conditions.append(tuple_(ConsoleUserModel.created_at, ConsoleUserModel.id) > (after[0], after[1]))
        return self.session.execute(
            select(ConsoleUserModel).where(*conditions)
            .order_by(ConsoleUserModel.created_at, ConsoleUserModel.id).limit(limit + 1)
        ).scalars().all()

    def count(self, search, status):
        return self.session.execute(
            select(func.count(ConsoleUserModel.id)).where(*self._browse_conditions(search, status))
        ).scalar_one()

    def get(self, user_id):
        return self.session.get(ConsoleUserModel, user_id)
    def get_for_update(self, user_id):
        return self.session.execute(
            select(ConsoleUserModel).where(ConsoleUserModel.id == user_id).with_for_update()
        ).scalar_one_or_none()

    def get_by_email(self, email):
        return self.session.execute(
            select(ConsoleUserModel).where(ConsoleUserModel.email == email)
        ).scalar_one_or_none()

    def count_active_owners(self, for_update=False):
        query = select(func.count(ConsoleUserModel.id)).where(
            ConsoleUserModel.role == "owner", ConsoleUserModel.status == "active"
        )
        if for_update:
            query = query.with_for_update()
        return self.session.execute(query).scalar() or 0

    def add(self, user):
        self.session.add(user)

    def save(self, user):
        user.updated_at = utcnow()
        self.session.flush()
