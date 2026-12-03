import re

from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel,
    SipTrunkModel,
    TenantTrunkGrantModel,
)


class TrunkAdminUseCase:
    def __init__(self, uow, scope, clock=utcnow):
        self.uow = uow
        self.scope = scope
        self.clock = clock

    def list_trunks(self):
        return [self._trunk_view(trunk, self.uow.routing.get_health(trunk.id))
                for trunk in self.uow.routing.list_trunks(self.scope.organization_id)]

    def create_trunk(self, data, actor):
        self._validate_trunk(data)
        now = self.clock()
        trunk = SipTrunkModel(
            id=new_id("trunk"), organization_id=self.scope.organization_id,
            code=data["code"], display_name=data["display_name"],
            provider=data.get("provider") or "unspecified",
            destination_prefix=data["destination_prefix"], admin_status="disabled",
            max_concurrent_calls=data["max_concurrent_calls"],
            calls_per_minute=data["calls_per_minute"], next_dial_at=None,
            last_dispatched_at=None, state_version=1, created_at=now, updated_at=now,
        )
        try:
            self.uow.routing.add_trunk(trunk)
            self.uow.routing.add_health(SipTrunkHealthModel(
                trunk_id=trunk.id, inventory_present=False, health_state="unknown",
                registration_state="unknown", observed_at=None, last_success_at=None,
                last_failure_at=None, consecutive_failures=0, consecutive_successes=0,
                last_error_code=None, unhealthy_reason="none",
                recent_window_started_at=None, recent_technical_failure_count=0,
                recent_distinct_failure_call_count=0, recovering_probe_call_id=None,
                probe_lease_until=None,
            ))
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return self._trunk_view(trunk, self.uow.routing.get_health(trunk.id))

    def update_trunk(self, trunk_id, data, expected_state_version):
        trunk = self.uow.routing.get_trunk_for_update(trunk_id, self.scope.organization_id)
        if trunk is None:
            raise RobotConfigError("TRUNK_NOT_FOUND", "Trunk not found")
        if trunk.state_version != expected_state_version:
            raise RobotConfigError("STATE_VERSION_CONFLICT", "Trunk changed")
        values = {
            "display_name": data.get("display_name", trunk.display_name),
            "provider": data.get("provider", trunk.provider),
            "destination_prefix": data.get("destination_prefix", trunk.destination_prefix),
            "admin_status": data.get("admin_status", trunk.admin_status),
            "max_concurrent_calls": data.get(
                "max_concurrent_calls", trunk.max_concurrent_calls
            ),
            "calls_per_minute": data.get("calls_per_minute", trunk.calls_per_minute),
        }
        self._validate_trunk({**self._trunk_view(trunk), **values})
        if values["admin_status"] not in {"enabled", "draining", "disabled"}:
            raise RobotConfigError("INVALID_TRUNK_STATUS", "Invalid Trunk status")
        if (
            values["destination_prefix"] != trunk.destination_prefix
            and self.uow.routing.has_nonterminal_tasks(self.scope.organization_id)
        ):
            raise RobotConfigError(
                "TRUNK_DESTINATION_LOCKED", "Destination cannot change with nonterminal tasks"
            )
        concurrent, cpm = self.uow.routing.grant_capacity_sum(trunk.id)
        if values["max_concurrent_calls"] < concurrent or values["calls_per_minute"] < cpm:
            raise RobotConfigError("TRUNK_CAPACITY_OVERALLOCATED", "Granted capacity exceeds Trunk")
        for key, value in values.items():
            setattr(trunk, key, value)
        trunk.state_version += 1
        trunk.updated_at = self.clock()
        self.uow.commit()
        return self._trunk_view(trunk, self.uow.routing.get_health(trunk.id))

    def list_grants(self, tenant_id=None):
        if tenant_id is not None:
            return [self._grant_view(grant)
                    for grant in self.uow.routing.list_grants(tenant_id=tenant_id)]
        result = []
        for trunk in self.uow.routing.list_trunks(self.scope.organization_id):
            result.extend(
                self._grant_view(grant)
                for grant in self.uow.routing.list_grants(trunk_id=trunk.id)
            )
        return result

    def create_grant(self, trunk_id, tenant_id, data, actor):
        trunk = self.uow.routing.get_trunk_for_update(trunk_id, self.scope.organization_id)
        tenant = self.uow.tenants.get_tenant(tenant_id)
        if trunk is None or tenant is None or tenant.organization_id != self.scope.organization_id:
            raise RobotConfigError("TRUNK_GRANT_NOT_FOUND", "Trunk or Tenant not found")
        if self.uow.routing.list_grants(tenant_id=tenant_id, trunk_id=trunk_id):
            raise RobotConfigError("TRUNK_GRANT_EXISTS", "Tenant grant already exists")
        self._validate_grant(data)
        concurrent, cpm = self.uow.routing.grant_capacity_sum(trunk.id)
        if (
            concurrent + data["max_concurrent_calls"] > trunk.max_concurrent_calls
            or cpm + data["calls_per_minute"] > trunk.calls_per_minute
        ):
            raise RobotConfigError("TRUNK_CAPACITY_OVERALLOCATED", "Granted capacity exceeds Trunk")
        now = self.clock()
        grant = TenantTrunkGrantModel(
            id=new_id("grant"), tenant_id=tenant_id, trunk_id=trunk.id,
            status="enabled", max_concurrent_calls=data["max_concurrent_calls"],
            calls_per_minute=data["calls_per_minute"], next_dial_at=None,
            last_dispatched_at=None, state_version=1, created_at=now,
            updated_at=now, created_by=actor,
        )
        self.uow.routing.add_grant(grant)
        self.uow.commit()
        return self._grant_view(grant)

    def update_grant(self, grant_id, data, expected_state_version):
        current = self.uow.routing.get_grant(grant_id)
        if current is None:
            raise RobotConfigError("TRUNK_GRANT_NOT_FOUND", "Grant not found")
        trunk_id = current.trunk_id
        self.uow.rollback()
        trunk = self.uow.routing.get_trunk_for_update(
            trunk_id, self.scope.organization_id
        )
        if trunk is None:
            raise RobotConfigError("TRUNK_GRANT_NOT_FOUND", "Grant not found")
        grant = self.uow.routing.get_grant_for_update(grant_id)
        if grant.state_version != expected_state_version:
            raise RobotConfigError("STATE_VERSION_CONFLICT", "Grant changed")
        values = {
            "status": data.get("status", grant.status),
            "max_concurrent_calls": data.get(
                "max_concurrent_calls", grant.max_concurrent_calls
            ),
            "calls_per_minute": data.get("calls_per_minute", grant.calls_per_minute),
        }
        if values["status"] not in {"enabled", "draining", "disabled"}:
            raise RobotConfigError("INVALID_GRANT_STATUS", "Invalid grant status")
        self._validate_grant(values)
        concurrent, cpm = self.uow.routing.grant_capacity_sum(trunk.id, grant.id)
        if (
            concurrent + values["max_concurrent_calls"] > trunk.max_concurrent_calls
            or cpm + values["calls_per_minute"] > trunk.calls_per_minute
        ):
            raise RobotConfigError("TRUNK_CAPACITY_OVERALLOCATED", "Granted capacity exceeds Trunk")
        for key, value in values.items():
            setattr(grant, key, value)
        grant.state_version += 1
        grant.updated_at = self.clock()
        self.uow.commit()
        return self._grant_view(grant)

    @staticmethod
    def _validate_trunk(data):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", data.get("code", "")):
            raise RobotConfigError("INVALID_TRUNK_CODE", "Invalid Trunk code")
        if not re.fullmatch(r"[0-9]+", data.get("destination_prefix", "")):
            raise RobotConfigError("INVALID_DESTINATION_PREFIX", "Invalid destination prefix")
        if data.get("max_concurrent_calls", 0) < 1 or data.get("calls_per_minute", 0) < 1:
            raise RobotConfigError("INVALID_TRUNK_CAPACITY", "Invalid Trunk capacity")

    @staticmethod
    def _validate_grant(data):
        if data.get("max_concurrent_calls", 0) < 1 or data.get("calls_per_minute", 0) < 1:
            raise RobotConfigError("INVALID_GRANT_CAPACITY", "Invalid grant capacity")

    @staticmethod
    def _trunk_view(trunk, health=None):
        return {
            "trunk_id": trunk.id, "code": trunk.code,
            "display_name": trunk.display_name, "provider": trunk.provider,
            "destination_prefix": trunk.destination_prefix,
            "admin_status": trunk.admin_status,
            "max_concurrent_calls": trunk.max_concurrent_calls,
            "calls_per_minute": trunk.calls_per_minute,
            "state_version": trunk.state_version,
            "inventory_present": health.inventory_present if health else False,
            "health_state": health.health_state if health else "unknown",
            "registration_state": health.registration_state if health else "unknown",
            "observed_at": health.observed_at if health else None,
        }

    @staticmethod
    def _grant_view(grant):
        return {
            "grant_id": grant.id, "tenant_id": grant.tenant_id, "trunk_id": grant.trunk_id,
            "status": grant.status, "max_concurrent_calls": grant.max_concurrent_calls,
            "calls_per_minute": grant.calls_per_minute, "state_version": grant.state_version,
        }
