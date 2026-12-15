from sqlalchemy import func, or_, select
import datetime
from types import SimpleNamespace

from fastcall_core.application.dto import utcnow
from fastcall_core.domain.cells import is_valid_cell_dispatch_url

from fastcall.infrastructure.search import case_sensitive_contains
from fastcall_core.domain.calls import ACTIVE_CALL_STATUSES
from fastcall_core.infrastructure.outbound_orm import OutboundCallModel, OutboundTaskModel
from fastcall_core.infrastructure.routing_orm import (
    AdapterCellModel,
    SipTrunkHealthModel,
    SipTrunkModel,
    SipTrunkSecretModel,
    TenantTrunkGrantModel,
)
from fastcall.infrastructure.tenant_orm import TenantModel


HEALTH_OBSERVATION_STALE_SECONDS = 30


class SqlAlchemyRoutingRepository:
    def __init__(self, session, cell_stale_seconds=30):
        self.session = session
        self.cell_stale_seconds = cell_stale_seconds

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
            trunk_ids = self.session.execute(
                select(SipTrunkModel.id).where(
                    SipTrunkModel.organization_id == organization_id
                )
            ).scalars().all()
            projections = self.list_health_by_trunks(trunk_ids)
            matching_ids = [
                trunk_id for trunk_id in trunk_ids
                if (
                    projections[trunk_id].health_state
                    if projections.get(trunk_id) is not None else "unknown"
                ) == health_state
            ]
            conditions.append(SipTrunkModel.id.in_(matching_ids))
        return conditions

    def browse_trunks(self, organization_id, search, admin_status, health_state, after, limit):
        conditions = self._trunk_browse_conditions(
            organization_id, search, admin_status, health_state
        )
        if after:
            conditions.append(SipTrunkModel.code > after[0])
        return self.session.execute(
            select(SipTrunkModel)
            .where(*conditions).order_by(SipTrunkModel.code).limit(limit + 1)
        ).scalars().all()

    def count_trunks(self, organization_id, search, admin_status, health_state):
        return self.session.execute(
            select(func.count(SipTrunkModel.id)).where(*self._trunk_browse_conditions(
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
        return self.session.execute(
            statement.with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()

    def add_trunk(self, model):
        self.session.add(model)
        self.session.flush()

    def list_cells(self):
        return self.session.execute(
            select(AdapterCellModel).order_by(AdapterCellModel.id)
        ).scalars().all()

    def get_health(self, trunk_id):
        return self.list_health_by_trunks([trunk_id]).get(trunk_id)

    def add_health(self, model):
        self.session.add(model)
        self.session.flush()

    def get_secret(self, trunk_id):
        return self.session.get(SipTrunkSecretModel, trunk_id)

    def add_secret(self, model):
        self.session.add(model)
        self.session.flush()

    @staticmethod
    def _current_health_conditions():
        return (
            SipTrunkHealthModel.freeswitch_instance_id
            == AdapterCellModel.freeswitch_instance_id,
            SipTrunkHealthModel.registration_epoch == AdapterCellModel.registration_epoch,
        )

    def _available_health_conditions(self, now):
        heartbeat_threshold = now - datetime.timedelta(seconds=self.cell_stale_seconds)
        observation_threshold = now - datetime.timedelta(
            seconds=HEALTH_OBSERVATION_STALE_SECONDS
        )
        return (
            AdapterCellModel.admin_status == "enabled",
            AdapterCellModel.lifecycle_drain_epoch.is_(None),
            AdapterCellModel.freeswitch_instance_id.is_not(None),
            AdapterCellModel.last_heartbeat_at.is_not(None),
            AdapterCellModel.last_heartbeat_at >= heartbeat_threshold,
            SipTrunkHealthModel.observed_at.is_not(None),
            SipTrunkHealthModel.observed_at >= observation_threshold,
        )

    def _health_is_available(self, health, cell, now):
        threshold = now - datetime.timedelta(
            seconds=HEALTH_OBSERVATION_STALE_SECONDS
        )
        return (
            self._cell_eligible(cell, now, self.cell_stale_seconds)
            and health.observed_at is not None
            and health.observed_at >= threshold
        )

    def list_health_by_trunks(self, trunk_ids):
        if not trunk_ids:
            return {}
        rows = self.session.execute(
            select(SipTrunkHealthModel, AdapterCellModel).join(
                AdapterCellModel, AdapterCellModel.id == SipTrunkHealthModel.cell_id
            ).where(
                SipTrunkHealthModel.trunk_id.in_(trunk_ids),
                *self._current_health_conditions(),
            )
        ).all()
        cells = self.session.execute(select(AdapterCellModel)).scalars().all()
        grouped = {}
        for health, cell in rows:
            grouped.setdefault(health.trunk_id, []).append((health, cell))
        now = utcnow()
        current_cells = [
            cell for cell in cells if self._cell_eligible(cell, now, self.cell_stale_seconds)
        ]
        result = {}
        for trunk_id in trunk_ids:
            pairs = [
                (health, cell) for health, cell in grouped.get(trunk_id, [])
                if self._cell_eligible(cell, now, self.cell_stale_seconds)
            ]
            cells_with_health = {cell.id for _, cell in pairs}
            missing_health = any(cell.id not in cells_with_health for cell in current_cells)
            result[trunk_id] = self._aggregate_health(
                [health for health, _ in pairs],
                [
                    health for health, cell in pairs
                    if self._health_is_available(health, cell, now)
                ],
                missing_health=missing_health,
            )
        return result

    @staticmethod
    def _aggregate_health(rows, available_rows, missing_health=False):
        def consistent(field, source):
            values = [getattr(row, field) for row in source]
            return (
                values[0]
                if values and all(value == values[0] for value in values)
                else None
            )

        health_states = {row.health_state for row in available_rows}
        apply_states = {row.apply_state for row in rows}
        registrations = {row.registration_state for row in available_rows}
        return SimpleNamespace(
            inventory_present=any(row.inventory_present for row in available_rows),
            health_state=next(
                (state for state in ("healthy", "suspect", "recovering", "unhealthy")
                 if state in health_states), "unknown",
            ),
            registration_state=(
                "reged" if "reged" in registrations
                else "not_applicable" if registrations == {"not_applicable"}
                else "unknown"
            ),
            observed_at=max(
                (row.observed_at for row in available_rows if row.observed_at is not None),
                default=None,
            ),
            apply_state=(
                "failed" if "failed" in apply_states
                else "applied" if apply_states == {"applied"} and not missing_health
                else "pending"
            ),
            applied_config_revision=consistent("applied_config_revision", rows),
            health_observed_config_revision=consistent(
                "health_observed_config_revision", available_rows
            ),
            apply_error=next((row.apply_error for row in rows if row.apply_error), None),
            apply_failed_at=max(
                (row.apply_failed_at for row in rows if row.apply_failed_at is not None),
                default=None,
            ),
        )

    def mark_health_pending(self, trunk_id):
        models = self.session.execute(
            select(SipTrunkHealthModel).where(SipTrunkHealthModel.trunk_id == trunk_id)
        ).scalars().all()
        for health in models:
            health.apply_state = "pending"
            health.apply_error = None
        self.session.flush()

    def has_ready_health(self, trunk, now):
        rows = self.session.execute(
            select(SipTrunkHealthModel, AdapterCellModel).join(
                AdapterCellModel, AdapterCellModel.id == SipTrunkHealthModel.cell_id
            ).where(
                SipTrunkHealthModel.trunk_id == trunk.id,
                *self._current_health_conditions(),
                *self._available_health_conditions(now),
            )
        ).all()
        return any(
            self._cell_eligible(cell, now, self.cell_stale_seconds)
            and health.inventory_present
            and health.apply_state == "applied"
            and health.applied_config_revision == trunk.config_revision
            and health.health_observed_config_revision == trunk.config_revision
            and health.health_state in {"healthy", "suspect", "recovering"}
            and health.observed_at is not None
            and now - health.observed_at <= datetime.timedelta(
                seconds=HEALTH_OBSERVATION_STALE_SECONDS
            )
            for health, cell in rows
        )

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
        self, task, contact, phone, now, excluded_trunk_id=None, call_id=None,
        cell_stale_seconds=30,
    ):
        cells = self.session.execute(
            select(AdapterCellModel).where(AdapterCellModel.admin_status == "enabled")
        ).scalars().all()
        models = self.session.execute(
            select(TenantTrunkGrantModel, SipTrunkModel)
            .join(SipTrunkModel, SipTrunkModel.id == TenantTrunkGrantModel.trunk_id)
            .join(TenantModel, TenantModel.id == TenantTrunkGrantModel.tenant_id)
            .where(
                TenantTrunkGrantModel.tenant_id == task.tenant_id,
                TenantTrunkGrantModel.status == "enabled",
                TenantModel.status == "active",
                SipTrunkModel.organization_id == task.organization_id,
                SipTrunkModel.admin_status == "enabled",
            )
        ).all()
        trunk_ids = [trunk.id for _, trunk in models]
        health_rows = self.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.trunk_id.in_(trunk_ids or [None])
            )
        ).scalars().all()
        health_by_route = {
            (health.cell_id, health.trunk_id): health for health in health_rows
        }
        destination = phone.lstrip("+")
        candidates = []
        for cell in cells:
            if not self._cell_eligible(cell, now, cell_stale_seconds):
                continue
            cell_active = self._active_calls_for_cell(cell.id)
            if cell_active >= cell.max_concurrent_calls:
                continue
            for grant, trunk in models:
                health = health_by_route.get((cell.id, trunk.id))
                if health is None or (
                    health.freeswitch_instance_id != cell.freeswitch_instance_id
                    or health.registration_epoch != cell.registration_epoch
                ):
                    continue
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
                    cell_active / cell.max_concurrent_calls,
                    active / grant.max_concurrent_calls,
                    last_dispatched,
                    cell.id,
                    trunk.code,
                    grant.id,
                ))
        if not candidates:
            return None
        candidates.sort()
        selected_cell_id, _, selected_grant_id = candidates[0][-3:]
        cell = self.session.execute(
            select(AdapterCellModel).where(AdapterCellModel.id == selected_cell_id)
            .with_for_update().execution_options(populate_existing=True)
        ).scalar_one()
        if (
            not self._cell_eligible(cell, now, cell_stale_seconds)
            or self._active_calls_for_cell(cell.id) >= cell.max_concurrent_calls
        ):
            return None
        tenant = self.session.execute(
            select(TenantModel).where(TenantModel.id == task.tenant_id)
            .with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if tenant is None or tenant.status != "active":
            return None
        selected = next(item for item in models if item[0].id == selected_grant_id)
        trunk = self.get_trunk_for_update(selected[1].id, task.organization_id)
        grant = self.session.execute(
            select(TenantTrunkGrantModel).where(
                TenantTrunkGrantModel.id == selected_grant_id,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one()
        health = self.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.cell_id == cell.id,
                SipTrunkHealthModel.trunk_id == trunk.id,
                SipTrunkHealthModel.freeswitch_instance_id == cell.freeswitch_instance_id,
                SipTrunkHealthModel.registration_epoch == cell.registration_epoch,
            ).with_for_update().execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if health is None or not self._route_eligible(task, grant, trunk, health, phone, now):
            return None
        if health.health_state == "recovering":
            if call_id is None or not self._probe_available(health, now):
                return None
            health.recovering_probe_call_id = call_id
            health.probe_lease_until = now + datetime.timedelta(seconds=60)
        return cell, trunk.id

    @staticmethod
    def _cell_eligible(cell, now, stale_seconds):
        return (
            cell.admin_status == "enabled"
            and getattr(cell, "lifecycle_drain_epoch", None) is None
            and bool(cell.freeswitch_instance_id)
            and cell.last_heartbeat_at is not None
            and now - cell.last_heartbeat_at <= datetime.timedelta(seconds=stale_seconds)
            and is_valid_cell_dispatch_url(cell.dispatch_url)
        )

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

    def _active_calls_for_cell(self, cell_id):
        return self.session.execute(
            select(func.count(OutboundCallModel.id)).where(
                func.coalesce(OutboundCallModel.cell_id, "cell-default") == cell_id,
                OutboundCallModel.status.in_([
                    status.value for status in ACTIVE_CALL_STATUSES
                ]),
            )
        ).scalar_one()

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
