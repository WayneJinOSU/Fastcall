import re

from sqlalchemy import inspect, text

from fastcall_core.infrastructure.database import Database as CoreDatabase


REQUIRED_TABLES = {
    "organization",
    "tenant",
    "organization_membership",
    "tenant_membership",
    "api_credential",
    "webhook_credential",
    "sip_trunk",
    "tenant_trunk_grant",
    "sip_trunk_health",
    "robot_app",
    "robot_app_version",
    "robot_release",
    "robot_config_audit_log",
    "outbound_task",
    "task_contact",
    "outbound_call",
    "call_event",
    "call_blacklist",
    "webhook_delivery",
    "scheduler_state",
    "outbound_call_analysis",
    "console_user",
    "adapter_cell",
    "billing_rate",
    "call_charge",
    "billing_cost_entry",
    "billing_fx_rate",
    "supplier_cost_rate_version",
    "call_line_cost_estimate",
    "line_cost_estimation_state",
}
REQUIRED_NULLABLE_COLUMNS = {
    "robot_app": {"max_concurrent_calls", "calls_per_minute", "next_dial_at"},
    "outbound_task": {"max_concurrent_calls", "calls_per_minute"},
    "sip_trunk": {"outbound_proxy", "auth_realm", "from_domain"},
    "scheduler_state": {"max_concurrent_calls", "calls_per_minute", "next_dial_at", "updated_at"},
}
REQUIRED_NON_NULLABLE_COLUMNS = {
    "robot_app": {"quota_version"},
    "outbound_task": {"quota_mode"},
    "scheduler_state": {"quota_version"},
}
REQUIRED_CHECK_CONSTRAINTS = {
    "robot_app": {"ck_robot_app_quota"},
    "outbound_task": {"ck_outbound_task_quota"},
    "scheduler_state": {"ck_scheduler_state_quota"},
    "supplier_cost_rate_version": {
        "ck_supplier_cost_increment", "ck_supplier_cost_minimum_grid",
        "ck_supplier_cost_unit_nonnegative", "ck_supplier_cost_connection_nonnegative",
    },
    "call_line_cost_estimate": {"ck_line_cost_estimate_status"},
}
REQUIRED_COLUMNS = {
    "tenant": {"billing_enabled_at", "billing_policy_version", "billing_currency", "billing_timezone"},
    "billing_rate": {"organization_id", "tenant_id", "country_code", "number_type", "destination_prefix"},
    "call_charge": {"organization_id", "tenant_id", "billing_eligible", "destination_ciphertext", "status"},
    "billing_cost_entry": {"entry_key", "organization_id", "scope_type", "component", "basis", "amount", "currency"},
    "billing_fx_rate": {"organization_id", "billing_period", "base_currency", "quote_currency", "version", "rate"},
    "supplier_cost_rate_version": {
        "organization_id", "trunk_id", "country_code", "number_type", "destination_prefix",
        "unit_cost_per_minute", "minimum_billable_seconds", "billing_increment_seconds",
    },
    "call_line_cost_estimate": {"organization_id", "tenant_id", "status", "revision", "state_version"},
    "line_cost_estimation_state": {"enabled_at"},
    "robot_app": {
        "organization_id", "tenant_id", "max_concurrent_calls",
        "calls_per_minute", "next_dial_at", "quota_version",
    },
    "outbound_task": {"origin", "organization_id", "tenant_id", "quota_mode"},
    "task_contact": {"organization_id", "tenant_id", "pending_failover_from_call_id"},
    "outbound_call": {
        "mock_browser_uuid", "claim_generation", "dial_phase", "organization_id", "tenant_id",
        "trunk_id", "failover_from_call_id", "route_attempt_no", "failover_reason", "raw_sip_status",
        "adapter_owner_epoch", "adapter_owner_lease_until", "originate_deadline_at",
        "cell_id", "freeswitch_instance_id", "communication_started_at", "communication_ended_at",
        "communication_channel_uuid", "line_attempt_at", "unanswered_confirmed_at",
        "communication_fact_status", "communication_fact_version",
    },
    "webhook_delivery": {"organization_id", "tenant_id"},
    "call_blacklist": {"organization_id", "tenant_id"},
    "outbound_call_analysis": {"business_result"},
    "console_user": {"id", "email", "password_hash", "display_name", "role", "status", "auth_version", "created_at", "updated_at"},
    "adapter_cell": {"lifecycle_drain_epoch", "lifecycle_drain_boot_id"},
    "sip_trunk": {"outbound_proxy", "auth_realm", "from_domain"},
    "sip_trunk_health": {"cell_id", "freeswitch_instance_id", "registration_epoch"},
    "scheduler_state": {
        "max_concurrent_calls", "calls_per_minute", "quota_version", "updated_at",
    },
    "tenant_membership": {"active_user_id"},
    "api_credential": {"token_ciphertext", "token_key_version", "token_suffix", "active_main_tenant_id"},
}


class Database(CoreDatabase):
    def verify(self) -> None:
        if self.engine.dialect.name != "mysql":
            raise RuntimeError("Fast-Call only supports MySQL")
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            inspector = inspect(connection)
            missing = REQUIRED_TABLES - set(inspector.get_table_names())
            if missing:
                raise RuntimeError(f"Fast-Call schema is missing: {sorted(missing)}")
            for table, required in REQUIRED_COLUMNS.items():
                missing_columns = required - {
                    column["name"] for column in inspector.get_columns(table)
                }
                if missing_columns:
                    raise RuntimeError(
                        f"Fast-Call schema is missing columns in {table}: {sorted(missing_columns)}"
                    )
            for table, required in REQUIRED_NULLABLE_COLUMNS.items():
                non_nullable = {
                    column["name"] for column in inspector.get_columns(table)
                    if column["name"] in required and column.get("nullable") is False
                }
                if non_nullable:
                    raise RuntimeError(
                        f"Fast-Call columns must be nullable in {table}: {sorted(non_nullable)}"
                    )
            for table, required in REQUIRED_NON_NULLABLE_COLUMNS.items():
                nullable = {
                    column["name"] for column in inspector.get_columns(table)
                    if column["name"] in required and column.get("nullable") is True
                }
                if nullable:
                    raise RuntimeError(
                        f"Fast-Call columns must be non-null in {table}: {sorted(nullable)}"
                    )
            for table, required in REQUIRED_CHECK_CONSTRAINTS.items():
                present = {
                    constraint["name"]
                    for constraint in inspector.get_check_constraints(table)
                }
                if required - present:
                    raise RuntimeError(
                        f"Fast-Call schema is missing checks in {table}: {sorted(required - present)}"
                    )
            generated = connection.execute(text("""
                SELECT EXTRA FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'tenant_membership'
                  AND COLUMN_NAME = 'active_user_id'
            """)).scalar_one_or_none()
            if generated != "STORED GENERATED":
                raise RuntimeError("Tenant identity requires stored generated active_user_id")
            indexes = inspector.get_indexes("tenant_membership")
            if not any(
                index["name"] == "uq_tenant_membership_active_user" and index["unique"]
                and index.get("column_names") == ["active_user_id"]
                for index in indexes
            ):
                raise RuntimeError("Tenant identity requires unique active_user_id index")
            expression = connection.execute(text("""
                SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'tenant_membership'
                  AND COLUMN_NAME = 'active_user_id'
            """)).scalar_one_or_none()
            normalized = re.sub(r"[`\s()\\]", "", expression or "").lower()
            normalized = normalized.replace("_utf8mb4", "")
            if normalized != "casewhenstatus='active'thenuser_idelsenullend":
                raise RuntimeError("Tenant identity active_user_id expression is invalid")
            duplicate_active = connection.execute(text("""
                SELECT COUNT(*) FROM (
                    SELECT user_id FROM tenant_membership
                    WHERE status = 'active' GROUP BY user_id HAVING COUNT(*) > 1
                ) AS conflicts
            """)).scalar_one()
            if duplicate_active:
                raise RuntimeError("Multiple active Tenant memberships require manual review")
            owner_member_conflict = connection.execute(text("""
                SELECT COUNT(*) FROM organization_membership AS o
                JOIN tenant_membership AS t ON t.user_id = o.user_id
                WHERE o.status = 'active' AND o.role = 'owner' AND t.status = 'active'
            """)).scalar_one()
            if owner_member_conflict:
                raise RuntimeError("Organization owner and Tenant member conflict requires review")
            credential_generated = connection.execute(text("""
                SELECT EXTRA FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'api_credential'
                  AND COLUMN_NAME = 'active_main_tenant_id'
            """)).scalar_one_or_none()
            if credential_generated != "STORED GENERATED":
                raise RuntimeError("Primary credential requires stored generated active_main_tenant_id")
            credential_indexes = inspector.get_indexes("api_credential")
            if not any(
                index["name"] == "uq_api_credential_active_main" and index["unique"]
                and index.get("column_names") == ["active_main_tenant_id"]
                for index in credential_indexes
            ):
                raise RuntimeError("Primary credential requires unique active_main_tenant_id index")
