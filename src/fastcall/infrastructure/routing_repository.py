from sqlalchemy import func, or_, select
import datetime

from fastcall.infrastructure.search import case_sensitive_contains
from fastcall_core.domain.calls import ACTIVE_CALL_STATUSES
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel, OutboundTaskModel
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel,
    SipTrunkModel,
    SipTrunkSecretModel,
    TenantTrunkGrantModel,
)
from fastcall.infrastructure.tenant_orm import TenantModel


class SqlAlchemyRoutingRepository:
    def __init__(self, session):
        self.session = session

    def list_trunks(self, organization_id):
        return self.session.execute(
            select(SipTrunkModel).where(
                SipTrunkModel.organization_id == organization_id,
            ).order_by(SipTrunkModel.code)
        ).scalars().all()

    def _trunk_browse_conditions(self, organization_id, search, admin_status, health_state):
        conditions = [SipTrunkModel.organization_id == organization_id]
        if search:
            conditions.append(or_(
                case_sensitive_contains(SipTrunkModel.code, search, self.session.bind.dialect.name),
                case_sensitive_contains(SipTrunkModel.display_name, search, self.session.bind.dialect.name),
                case_sensitive_contains(SipTrunkModel.host, search, self.session.bind.dialect.name),
                case_sensitive_contains(SipTrunkModel.destination_prefix, search, self.session.bind.dialect.name),
            ))
        if admin_status in {"enabled", "draining", "disabled"}:
            conditions.append(SipTrunkModel.admin_status == admin_status)
        if health_state != "all":
            conditions.append(func.coalesce(SipTrunkHealthModel.health_state, "unknown") == health_state)
        return conditions

    def browse_trunks(self, organization_id, search, admin_status, health_state, after, limit):
        conditions = self._trunk_browse_conditions(
            organization_id, search, admin_status, health_state
        )
        if after:
            conditions.append(SipTrunkModel.code > after[0])
        return self.session.execute(
            select(SipTrunkModel).outerjoin(
                SipTrunkHealthModel, SipTrunkHealthModel.trunk_id == SipTrunkModel.id
            ).where(*conditions).order_by(SipTrunkModel.code).limit(limit + 1)
        ).scalars().all()

    def count_trunks(self, organization_id, search, admin_status, health_state):
        return self.session.execute(
            select(func.count(SipTrunkModel.id)).outerjoin(
                SipTrunkHealthModel, SipTrunkHealthModel.trunk_id == SipTrunkModel.id
            ).where(*self._trunk_browse_conditions(
                organization_id, search, admin_status, health_state
            ))
        ).scalar_one()

    def get_trunk(self, trunk_id, organization_id=None):
        statement = select(SipTrunkModel).where(SipTrunkModel.id == trunk_id)
        if organization_id is not None:
            statement = statement.where(SipTrunkModel.organization_id == organization_id)
        return self.session.execute(statement).scalar_one_or_none()

    def get_trunk_for_update(self, trunk_id, organization_id=None):
        statement = select(SipTrunkModel).where(SipTrunkModel.id == trunk_id)
        if organization_id is not None:
            statement = statement.where(SipTrunkModel.organization_id == organization_id)
        return self.session.execute(statement.with_for_update()).scalar_one_or_none()

    def add_trunk(self, model):
        self.session.add(model)
        self.session.flush()

    def get_health(self, trunk_id):
        return self.session.get(SipTrunkHealthModel, trunk_id)

    def add_health(self, model):
        self.session.add(model)
        self.session.flush()

    def get_secret(self, trunk_id):
        return self.session.get(SipTrunkSecretModel, trunk_id)

    def add_secret(self, model):
        self.session.add(model)
        self.session.flush()

    def list_health_by_trunks(self, trunk_ids):
        if not trunk_ids:
            return {}
        models = self.session.execute(
            select(SipTrunkHealthModel).where(SipTrunkHealthModel.trunk_id.in_(trunk_ids))
        ).scalars().all()
        return {model.trunk_id: model for model in models}

    def list_secrets_by_trunks(self, trunk_ids):
        if not trunk_ids:
            return {}
        models = self.session.execute(
            select(SipTrunkSecretModel).where(SipTrunkSecretModel.trunk_id.in_(trunk_ids))
        ).scalars().all()
        return {model.trunk_id: model for model in models}

    def grant_capacity_by_trunks(self, trunk_ids):
        if not trunk_ids:
            return {}
        rows = self.session.execute(
            select(
                TenantTrunkGrantModel.trunk_id,
                func.coalesce(func.sum(TenantTrunkGrantModel.max_concurrent_calls), 0),
                func.coalesce(func.sum(TenantTrunkGrantModel.calls_per_minute), 0),
            ).where(TenantTrunkGrantModel.trunk_id.in_(trunk_ids))
            .group_by(TenantTrunkGrantModel.trunk_id)
        ).all()
        return {trunk_id: (int(capacity), int(cpm)) for trunk_id, capacity, cpm in rows}

    def list_grants(self, tenant_id=None, trunk_id=None):
        statement = select(TenantTrunkGrantModel)
        if tenant_id is not None:
            statement = statement.where(TenantTrunkGrantModel.tenant_id == tenant_id)
        if trunk_id is not None:
            statement = statement.where(TenantTrunkGrantModel.trunk_id == trunk_id)
        return self.session.execute(
            statement.order_by(TenantTrunkGrantModel.created_at, TenantTrunkGrantModel.id)
        ).scalars().all()

    def get_grant(self, grant_id):
        return self.session.get(TenantTrunkGrantModel, grant_id)

    def get_grant_for_update(self, grant_id):
        return self.session.execute(
            select(TenantTrunkGrantModel).where(
                TenantTrunkGrantModel.id == grant_id,
            ).with_for_update()
        ).scalar_one_or_none()

    def add_grant(self, model):
        self.session.add(model)
        self.session.flush()

    def grant_capacity_sum(self, trunk_id, exclude_grant_id=None):
        statement = select(
            func.coalesce(func.sum(TenantTrunkGrantModel.max_concurrent_calls), 0),
            func.coalesce(func.sum(TenantTrunkGrantModel.calls_per_minute), 0),
        ).where(TenantTrunkGrantModel.trunk_id == trunk_id)
        if exclude_grant_id is not None:
            statement = statement.where(TenantTrunkGrantModel.id != exclude_grant_id)
        return self.session.execute(statement).one()

    def has_nonterminal_tasks(self, organization_id):
        return self.session.execute(
            select(OutboundTaskModel.id).where(
                OutboundTaskModel.organization_id == organization_id,
                OutboundTaskModel.status.not_in(["completed", "cancelled"]),
            ).limit(1)
        ).scalar_one_or_none() is not None

    def select_route_for_reservation(
        self, task, contact, phone, now, excluded_trunk_id=None, call_id=None
    ):
        tenant = self.session.execute(
            select(TenantModel).where(TenantModel.id == task.tenant_id).with_for_update()
        ).scalar_one_or_none()
        if tenant is None or tenant.status != "active":
            return None
        models = self.session.execute(
            select(TenantTrunkGrantModel, SipTrunkModel, SipTrunkHealthModel)
            .join(SipTrunkModel, SipTrunkModel.id == TenantTrunkGrantModel.trunk_id)
            .join(TenantModel, TenantModel.id == TenantTrunkGrantModel.tenant_id)
            .join(SipTrunkHealthModel, SipTrunkHealthModel.trunk_id == SipTrunkModel.id)
            .where(
                TenantTrunkGrantModel.tenant_id == task.tenant_id,
                TenantTrunkGrantModel.status == "enabled",
                TenantModel.status == "active",
                SipTrunkModel.organization_id == task.organization_id,
                SipTrunkModel.admin_status == "enabled",
            )
        ).all()
        destination = phone.lstrip("+")
        candidates = []
        for grant, trunk, health in models:
            if excluded_trunk_id is not None and trunk.id == excluded_trunk_id:
                continue
            if not destination.startswith(trunk.destination_prefix):
                continue
            if not self._config_eligible(trunk, health):
                continue
            if not self._health_eligible(health, now):
                continue
            if health.health_state == "recovering" and not self._probe_available(health, now):
                continue
            if trunk.next_dial_at and trunk.next_dial_at > now:
                continue
            if grant.next_dial_at and grant.next_dial_at > now:
                continue
            active = self._active_calls(trunk.id, task.tenant_id)
            if (
                self._active_calls(trunk.id) >= trunk.max_concurrent_calls
                or active >= grant.max_concurrent_calls
            ):
                continue
            last_dispatched = grant.last_dispatched_at or datetime.datetime.min
            candidates.append((
                0 if health.health_state == "healthy" else 1 if health.health_state == "suspect" else 2,
                active / grant.max_concurrent_calls,
                last_dispatched,
                trunk.code,
                grant.id,
            ))
        if not candidates:
            return None
        candidates.sort()
        grant_id = candidates[0][-1]
        selected = next(item for item in models if item[0].id == grant_id)
        trunk_id = selected[1].id
        trunk = self.get_trunk_for_update(trunk_id, task.organization_id)
        grant = self.session.execute(
            select(TenantTrunkGrantModel).where(
                TenantTrunkGrantModel.id == grant_id,
            ).with_for_update()
        ).scalar_one()
        health = self.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.trunk_id == trunk_id,
            ).with_for_update()
        ).scalar_one()
        if not self._route_eligible(task, grant, trunk, health, phone, now):
            return None
        if health.health_state == "recovering":
            if call_id is None or not self._probe_available(health, now):
                return None
            health.recovering_probe_call_id = call_id
            health.probe_lease_until = now + datetime.timedelta(seconds=60)
        return trunk.id

    def _route_eligible(self, task, grant, trunk, health, phone, now):
        tenant = self.session.get(TenantModel, task.tenant_id)
        if tenant is None or tenant.status != "active":
            return False
        if (
            grant.tenant_id != task.tenant_id
            or grant.status != "enabled"
            or trunk.organization_id != task.organization_id
            or trunk.admin_status != "enabled"
            or not self._config_eligible(trunk, health)
            or not phone.lstrip("+").startswith(trunk.destination_prefix)
            or not self._health_eligible(health, now)
        ):
            return False
        if trunk.next_dial_at and trunk.next_dial_at > now:
            return False
        if grant.next_dial_at and grant.next_dial_at > now:
            return False
        if self._active_calls(trunk.id, for_update=True) >= trunk.max_concurrent_calls:
            return False
        if self._active_calls(trunk.id, task.tenant_id, for_update=True) >= grant.max_concurrent_calls:
            return False
        return True

    @staticmethod
    def _health_eligible(health, now):
        return (
            health.inventory_present
            and health.apply_state == "applied"
            and health.health_state in {"healthy", "suspect", "recovering"}
            and health.observed_at is not None
            and now - health.observed_at <= datetime.timedelta(seconds=30)
        )

    @staticmethod
    def _config_eligible(trunk, health):
        return (
            health.applied_config_revision == trunk.config_revision
            and health.health_observed_config_revision == trunk.config_revision
        )

    def _probe_available(self, health, now):
        if health.recovering_probe_call_id is None:
            return True
        if health.probe_lease_until is not None and health.probe_lease_until > now:
            return False
        status = self.session.execute(
            select(OutboundCallModel.status).where(
                OutboundCallModel.id == health.recovering_probe_call_id,
            )
        ).scalar_one_or_none()
        return status in {"succeeded", "failed", "cancelled"}

    def _active_calls(self, trunk_id, tenant_id=None, for_update=False):
        statement = select(func.count(OutboundCallModel.id)).where(
            OutboundCallModel.trunk_id == trunk_id,
            OutboundCallModel.status.in_([
                status.value for status in ACTIVE_CALL_STATUSES
            ]),
        )
        if tenant_id is not None:
            statement = statement.where(OutboundCallModel.tenant_id == tenant_id)
        if for_update:
            statement = statement.with_for_update()
        return self.session.execute(statement).scalar_one()

    def has_destination_coverage(self, tenant_id, phone):
        prefixes = self.session.execute(
            select(SipTrunkModel.destination_prefix).join(
                TenantTrunkGrantModel,
                TenantTrunkGrantModel.trunk_id == SipTrunkModel.id,
            ).where(TenantTrunkGrantModel.tenant_id == tenant_id)
        ).scalars().all()
        destination = phone.lstrip("+")
        return any(destination.startswith(prefix) for prefix in prefixes)
