from sqlalchemy import inspect, text

from fastcall_core.infrastructure.database import Database as CoreDatabase


REQUIRED_TABLES = {
    "robot_app",
    "robot_app_version",
    "outbound_task",
    "task_contact",
    "outbound_call",
    "call_event",
    "call_blacklist",
    "webhook_delivery",
    "sip_trunk",
    "tenant_trunk_grant",
    "sip_trunk_health",
    "scheduler_state",
    "outbound_call_analysis",
    "adapter_cell",
    "tenant",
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
}
REQUIRED_COLUMNS = {
    "robot_app": {
        "max_concurrent_calls", "calls_per_minute", "next_dial_at", "quota_version",
    },
    "outbound_task": {"origin", "organization_id", "tenant_id", "quota_mode"},
    "task_contact": {"organization_id", "tenant_id", "pending_failover_from_call_id"},
    "outbound_call": {
        "mock_browser_uuid", "claim_generation", "dial_phase", "organization_id", "tenant_id",
        "trunk_id", "failover_from_call_id", "route_attempt_no", "failover_reason", "raw_sip_status",
        "adapter_owner_epoch", "adapter_owner_lease_until", "originate_deadline_at",
        "cell_id", "freeswitch_instance_id", "communication_started_at", "communication_ended_at",
        "communication_channel_uuid", "communication_fact_status", "communication_fact_version",
    },
    "webhook_delivery": {"organization_id", "tenant_id"},
    "call_blacklist": {"organization_id", "tenant_id"},
    "outbound_call_analysis": {"business_result"},
    "adapter_cell": {"lifecycle_drain_epoch", "lifecycle_drain_boot_id"},
    "tenant": {"billing_started_at", "billing_currency", "billing_timezone"},
    "sip_trunk": {"outbound_proxy", "auth_realm", "from_domain"},
    "sip_trunk_health": {"cell_id", "freeswitch_instance_id", "registration_epoch"},
    "scheduler_state": {
        "max_concurrent_calls", "calls_per_minute", "quota_version", "updated_at",
    },
}


class Database(CoreDatabase):
    def verify(self):
        if self.engine.dialect.name != "mysql":
            raise RuntimeError("Fast-Call Adapter only supports MySQL")
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            inspector = inspect(connection)
            missing = REQUIRED_TABLES - set(inspector.get_table_names())
            if missing:
                raise RuntimeError(f"Fast-Call Adapter schema is missing: {sorted(missing)}")
            for table, required in REQUIRED_COLUMNS.items():
                missing_columns = required - {
                    column["name"] for column in inspector.get_columns(table)
                }
                if missing_columns:
                    raise RuntimeError(
                        f"Fast-Call Adapter schema is missing columns in {table}: {sorted(missing_columns)}"
                    )
            for table, required in REQUIRED_NULLABLE_COLUMNS.items():
                non_nullable = {
                    column["name"] for column in inspector.get_columns(table)
                    if column["name"] in required and column.get("nullable") is False
                }
                if non_nullable:
                    raise RuntimeError(
                        f"Fast-Call Adapter columns must be nullable in {table}: {sorted(non_nullable)}"
                    )
            for table, required in REQUIRED_NON_NULLABLE_COLUMNS.items():
                nullable = {
                    column["name"] for column in inspector.get_columns(table)
                    if column["name"] in required and column.get("nullable") is True
                }
                if nullable:
                    raise RuntimeError(
                        f"Fast-Call Adapter columns must be non-null in {table}: {sorted(nullable)}"
                    )
            for table, required in REQUIRED_CHECK_CONSTRAINTS.items():
                present = {
                    constraint["name"]
                    for constraint in inspector.get_check_constraints(table)
                }
                if required - present:
                    raise RuntimeError(
                        f"Fast-Call Adapter schema is missing checks in {table}: {sorted(required - present)}"
                    )
