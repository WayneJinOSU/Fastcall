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
}
REQUIRED_COLUMNS = {
    "outbound_task": {"origin", "organization_id", "tenant_id"},
    "task_contact": {"organization_id", "tenant_id", "pending_failover_from_call_id"},
    "outbound_call": {
        "mock_browser_uuid", "claim_generation", "dial_phase", "organization_id", "tenant_id",
        "trunk_id", "failover_from_call_id", "route_attempt_no", "failover_reason", "raw_sip_status",
    },
    "webhook_delivery": {"organization_id", "tenant_id"},
    "call_blacklist": {"organization_id", "tenant_id"},
    "outbound_call_analysis": {"business_result"},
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
