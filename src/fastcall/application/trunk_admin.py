import datetime
import re
import uuid

from fastcall.application.pagination import decode_cursor, encode_cursor
from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.records import AuditEntry
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.outbound_repositories import SqlAlchemySchedulerStateRepository
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel,
    SipTrunkModel,
    SipTrunkSecretModel,
    TenantTrunkGrantModel,
    trunk_password_aad,
)


GATEWAY_CONFIG_FIELDS = {
    "host", "port", "transport", "outbound_proxy", "auth_realm", "from_domain",
    "register", "sip_username", "from_user", "caller_id_in_from",
}
OPTIONAL_GATEWAY_FIELDS = ("outbound_proxy", "auth_realm", "from_domain")
SAFE_SIP_USER = r"[A-Za-z0-9_.!~*'()&=+$,?-]+"


class TrunkAdminUseCase:
    def __init__(self, uow, scope, clock=utcnow, secret_codec=None):
        self.uow = uow
        self.scope = scope
        self.clock = clock
        self.secret_codec = secret_codec

    def list_trunks(self):
        return [
            self._trunk_view(
                trunk,
                self.uow.routing.get_health(trunk.id),
                self.uow.routing.get_secret(trunk.id),
            )
            for trunk in self.uow.routing.list_trunks(self.scope.organization_id)
        ]

    def browse_trunks(
        self, search="", admin_status="all", health_state="all", cursor=None, limit=20
    ):
        search = (search or "").strip()
        admin_status = "all" if admin_status is None else admin_status
        health_state = "all" if health_state is None else health_state
        if admin_status not in {"all", "enabled", "draining", "disabled"}:
            raise RobotConfigError("INVALID_TRUNK_FILTER", "Trunk admin status filter is invalid")
        if health_state not in {"all", "healthy", "unhealthy", "unknown"}:
            raise RobotConfigError("INVALID_TRUNK_FILTER", "Trunk health filter is invalid")
        filters = {
            "resource": "trunks", "scope": f"organization:{self.scope.organization_id}",
            "search": search, "admin_status": admin_status, "health_state": health_state,
        }
        after = decode_cursor(cursor, filters)
        if after is not None and (
            not isinstance(after, list) or len(after) != 1
            or not isinstance(after[0], str) or not after[0]
        ):
            raise RobotConfigError("INVALID_CURSOR", "Cursor position is invalid")
        trunks = self.uow.routing.browse_trunks(
            self.scope.organization_id, search, admin_status, health_state, after, limit
        )
        page = trunks[:limit]
        trunk_ids = [trunk.id for trunk in page]
        health = self.uow.routing.list_health_by_trunks(trunk_ids)
        secrets = self.uow.routing.list_secrets_by_trunks(trunk_ids)
        allocations = self.uow.routing.grant_capacity_by_trunks(trunk_ids)
        items = []
        for trunk in page:
            item = self._trunk_view(trunk, health.get(trunk.id), secrets.get(trunk.id))
            allocated_capacity, allocated_cpm = allocations.get(trunk.id, (0, 0))
            item["allocated_concurrent_calls"] = allocated_capacity
            item["allocated_calls_per_minute"] = allocated_cpm
            items.append(item)
        next_cursor = None
        if len(trunks) > limit and page:
            next_cursor = encode_cursor(filters, [page[-1].code])
        return {
            "items": items,
            "total": self.uow.routing.count_trunks(
                self.scope.organization_id, search, admin_status, health_state
            ),
            "next_cursor": next_cursor,
        }

    def create_trunk(self, data, actor):
        code = (data.get("code") or "").strip() or f"trunk-{uuid.uuid4().hex[:12]}"
        data = {**data, "code": code}
        for field in OPTIONAL_GATEWAY_FIELDS:
            data[field] = (data.get(field) or "").strip() or None
        self._validate_trunk(data)
        self._require_credentials(data, secret=None, creating=True)
        SqlAlchemySchedulerStateRepository(self.uow.session).initialize()
        now = self.clock()
        trunk = SipTrunkModel(
            id=new_id("trunk"), organization_id=self.scope.organization_id,
            code=data["code"], display_name=data["display_name"],
            provider=data.get("provider") or "unspecified",
            destination_prefix=data["destination_prefix"], admin_status="disabled",
            max_concurrent_calls=data["max_concurrent_calls"],
            calls_per_minute=data["calls_per_minute"],
            host=data["host"], port=data.get("port", 5060),
            transport=data.get("transport", "udp"), register=data.get("register", True),
            outbound_proxy=data["outbound_proxy"], auth_realm=data["auth_realm"],
            from_domain=data["from_domain"], sip_username=data.get("sip_username", ""),
            from_user=data.get("from_user", ""),
            caller_id_in_from=data.get("caller_id_in_from", False),
            outbound_plus_replacement=data.get("outbound_plus_replacement", ""),
            config_revision=1,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=now, updated_at=now,
        )
        secret = (
            self._encrypt_secret(trunk.id, data["password"], now)
            if data.get("password") else None
        )
        try:
            self.uow.routing.add_trunk(trunk)
            for cell in self.uow.routing.list_cells():
                self.uow.routing.add_health(SipTrunkHealthModel(
                    cell_id=cell.id,
                    freeswitch_instance_id=cell.freeswitch_instance_id,
                    registration_epoch=cell.registration_epoch,
                    trunk_id=trunk.id, inventory_present=False, health_state="unknown",
                    registration_state="unknown", observed_at=None, last_success_at=None,
                    last_failure_at=None, consecutive_failures=0, consecutive_successes=0,
                    last_error_code=None, unhealthy_reason="none",
                    recent_window_started_at=None, recent_technical_failure_count=0,
                    recent_distinct_failure_call_count=0, recovering_probe_call_id=None,
                    probe_lease_until=None, apply_state="pending",
                    applied_config_revision=None, health_observed_config_revision=None,
                    apply_error=None, apply_failed_at=None,
                ))
            if secret is not None:
                self.uow.routing.add_secret(secret)
            self._audit(actor, "trunk.create", trunk.id, {
                "code": trunk.code, "host": trunk.host, "register": trunk.register,
            })
            self.uow.commit()
        except Exception:
            self.uow.rollback()
            raise
        return self._trunk_view(trunk, self.uow.routing.get_health(trunk.id), secret)

    def update_trunk(self, trunk_id, data, expected_state_version, actor):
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
            "host": data.get("host", trunk.host),
            "port": data.get("port", trunk.port),
            "transport": data.get("transport", trunk.transport),
            "outbound_proxy": data.get("outbound_proxy", trunk.outbound_proxy),
            "auth_realm": data.get("auth_realm", trunk.auth_realm),
            "from_domain": data.get("from_domain", trunk.from_domain),
            "register": data.get("register", trunk.register),
            "sip_username": data.get("sip_username", trunk.sip_username),
            "from_user": data.get("from_user", trunk.from_user),
            "caller_id_in_from": data.get("caller_id_in_from", trunk.caller_id_in_from),
            "outbound_plus_replacement": data.get(
                "outbound_plus_replacement", trunk.outbound_plus_replacement
            ),
        }
        for field in OPTIONAL_GATEWAY_FIELDS:
            if field in data:
                values[field] = (values[field] or "").strip() or None
        self._validate_trunk({**self._trunk_view(trunk), **values})
        if values["admin_status"] not in {"enabled", "draining", "disabled"}:
            raise RobotConfigError("INVALID_TRUNK_STATUS", "Invalid Trunk status")
        existing_secret = self.uow.routing.get_secret(trunk.id)
        self._require_credentials(
            {**values, "password": data.get("password")},
            secret=existing_secret, creating=False,
        )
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
        enabling = values["admin_status"] == "enabled" and trunk.admin_status != "enabled"
        config_changing = bool(
            GATEWAY_CONFIG_FIELDS.intersection(
                key for key, value in values.items() if getattr(trunk, key) != value
            ) or data.get("password")
        )
        if enabling and config_changing:
            raise RobotConfigError(
                "TRUNK_CONFIG_CONVERGENCE_REQUIRED",
                "Apply Gateway changes before enabling the Trunk",
            )
        if enabling:
            self._require_ready(trunk)
        changed = sorted(
            key for key, value in values.items() if getattr(trunk, key) != value
        )
        for key, value in values.items():
            setattr(trunk, key, value)
        now = self.clock()
        if data.get("password"):
            secret = self._encrypt_secret(trunk.id, data["password"], now)
            if existing_secret is None:
                self.uow.routing.add_secret(secret)
            else:
                existing_secret.password_ciphertext = secret.password_ciphertext
                existing_secret.password_key_version = secret.password_key_version
                existing_secret.password_set_at = now
            changed.append("password")
        trunk.state_version += 1
        trunk.updated_at = now
        if GATEWAY_CONFIG_FIELDS.intersection(changed) or "password" in changed:
            trunk.config_revision += 1
            self.uow.routing.mark_health_pending(trunk.id)
        self._audit(actor, "trunk.update", trunk.id, {
            "changed": changed, "state_version": trunk.state_version,
            "config_revision": trunk.config_revision,
        })
        self.uow.commit()
        return self._trunk_view(
            trunk, self.uow.routing.get_health(trunk.id),
            self.uow.routing.get_secret(trunk.id),
        )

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
        self._audit(actor, "grant.create", grant.id, {
            "trunk_id": trunk_id, "tenant_id": tenant_id,
        }, object_type="tenant_trunk_grant")
        self.uow.commit()
        return self._grant_view(grant)

    def update_grant(self, grant_id, data, expected_state_version, actor):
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
        changed = sorted(key for key, value in values.items() if getattr(grant, key) != value)
        for key, value in values.items():
            setattr(grant, key, value)
        grant.state_version += 1
        grant.updated_at = self.clock()
        self._audit(actor, "grant.update", grant.id, {
            "changed": changed, "state_version": grant.state_version,
        }, object_type="tenant_trunk_grant")
        self.uow.commit()
        return self._grant_view(grant)

    def _require_credentials(self, data, secret, creating):
        username = data.get("sip_username", "")
        password = data.get("password")
        if data.get("register", True) and not username:
            raise RobotConfigError(
                "TRUNK_CREDENTIALS_REQUIRED", "Registering Trunk requires a SIP username"
            )
        if data.get("register", True) and secret is None and not password:
            raise RobotConfigError(
                "TRUNK_CREDENTIALS_REQUIRED", "Registering Trunk requires a SIP password"
            )
        if username and secret is None and not password:
            raise RobotConfigError(
                "TRUNK_CREDENTIALS_REQUIRED", "SIP username and password must be set together"
            )
        if creating and password and not username:
            raise RobotConfigError(
                "TRUNK_CREDENTIALS_REQUIRED", "SIP username and password must be set together"
            )

    def _require_ready(self, trunk):
        if not self.uow.routing.has_ready_health(trunk, self.clock()):
            raise RobotConfigError(
                "TRUNK_NOT_READY", "Trunk config is not applied and healthy yet"
            )

    def _encrypt_secret(self, trunk_id, password, now):
        if self.secret_codec is None:
            raise RuntimeError("SecretCodec is required for SIP Trunk credentials")
        return SipTrunkSecretModel(
            trunk_id=trunk_id,
            password_ciphertext=self.secret_codec.encrypt(
                password, aad=trunk_password_aad(trunk_id)
            ),
            password_key_version=self.secret_codec.active_version,
            password_set_at=now,
        )

    @staticmethod
    def _validate_trunk(data):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", data.get("code", "")):
            raise RobotConfigError("INVALID_TRUNK_CODE", "Invalid Trunk code")
        if not re.fullmatch(r"[0-9]{1,15}", data.get("destination_prefix", "")):
            raise RobotConfigError("INVALID_DESTINATION_PREFIX", "Invalid destination prefix")
        if data.get("max_concurrent_calls", 0) < 1 or data.get("calls_per_minute", 0) < 1:
            raise RobotConfigError("INVALID_TRUNK_CAPACITY", "Invalid Trunk capacity")
        if not re.fullmatch(r"[A-Za-z0-9.-]+", data.get("host", "")):
            raise RobotConfigError("INVALID_TRUNK_HOST", "SIP host must be a DNS name or IPv4 address")
        port = data.get("port", 5060)
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise RobotConfigError("INVALID_TRUNK_PORT", "Invalid SIP port")
        if data.get("transport", "udp") not in {"udp", "tcp"}:
            raise RobotConfigError("INVALID_TRUNK_TRANSPORT", "Transport must be udp or tcp")
        proxy = data.get("outbound_proxy")
        if proxy and not re.fullmatch(
            r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", proxy
        ):
            raise RobotConfigError(
                "INVALID_TRUNK_PROXY", "Outbound proxy must be a DNS name or IPv4 address"
            )
        if proxy and ":" in proxy:
            proxy_port = int(proxy.rsplit(":", 1)[1])
            if not 1 <= proxy_port <= 65535:
                raise RobotConfigError("INVALID_TRUNK_PROXY", "Invalid outbound proxy port")
        for field in ("auth_realm", "from_domain"):
            value = data.get(field)
            if value and not re.fullmatch(r"[A-Za-z0-9.-]+", value):
                raise RobotConfigError(
                    "INVALID_TRUNK_DOMAIN", f"{field} must be a DNS name or IPv4 address"
                )
        for field in ("sip_username", "from_user"):
            value = data.get(field, "")
            if value and not re.fullmatch(SAFE_SIP_USER, value):
                raise RobotConfigError(
                    "INVALID_TRUNK_IDENTITY", f"{field} contains unsafe characters"
                )
        replacement = data.get("outbound_plus_replacement", "")
        if replacement and not re.fullmatch(r"[0-9]{1,4}", replacement):
            raise RobotConfigError(
                "INVALID_PLUS_REPLACEMENT", "Plus replacement must be 1-4 digits"
            )

    @staticmethod
    def _validate_grant(data):
        if data.get("max_concurrent_calls", 0) < 1 or data.get("calls_per_minute", 0) < 1:
            raise RobotConfigError("INVALID_GRANT_CAPACITY", "Invalid grant capacity")

    @staticmethod
    def _trunk_view(trunk, health=None, secret=None):
        return {
            "trunk_id": trunk.id, "code": trunk.code,
            "display_name": trunk.display_name, "provider": trunk.provider,
            "destination_prefix": trunk.destination_prefix,
            "admin_status": trunk.admin_status,
            "max_concurrent_calls": trunk.max_concurrent_calls,
            "calls_per_minute": trunk.calls_per_minute,
            "host": trunk.host, "port": trunk.port, "transport": trunk.transport,
            "outbound_proxy": trunk.outbound_proxy, "auth_realm": trunk.auth_realm,
            "from_domain": trunk.from_domain,
            "register": trunk.register, "sip_username": trunk.sip_username,
            "from_user": trunk.from_user, "caller_id_in_from": trunk.caller_id_in_from,
            "outbound_plus_replacement": trunk.outbound_plus_replacement,
            "password_configured": secret is not None,
            "password_set_at": secret.password_set_at if secret else None,
            "state_version": trunk.state_version,
            "config_revision": trunk.config_revision,
            "inventory_present": health.inventory_present if health else False,
            "health_state": health.health_state if health else "unknown",
            "registration_state": health.registration_state if health else "unknown",
            "observed_at": health.observed_at if health else None,
            "apply_state": health.apply_state if health else "pending",
            "applied_config_revision": health.applied_config_revision if health else None,
            "health_observed_config_revision": (
                health.health_observed_config_revision if health else None
            ),
            "apply_error": health.apply_error if health else None,
            "apply_failed_at": health.apply_failed_at if health else None,
        }

    @staticmethod
    def _grant_view(grant):
        return {
            "grant_id": grant.id, "tenant_id": grant.tenant_id, "trunk_id": grant.trunk_id,
            "status": grant.status, "max_concurrent_calls": grant.max_concurrent_calls,
            "calls_per_minute": grant.calls_per_minute, "state_version": grant.state_version,
        }

    def _audit(self, actor, action, object_id, detail, object_type="sip_trunk"):
        self.uow.audits.append(AuditEntry(
            id=new_id("audit"), actor=actor, action=action,
            object_type=object_type, object_id=object_id,
            app_version_id=None, config_hash=None, detail_json=detail,
            created_at=self.clock(),
        ))
