import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from fastcall.infrastructure.database import Database
from fastcall.settings import Settings


class StartupTests(unittest.TestCase):
    def test_invalid_settings_reject_startup(self):
        cases = (
            Settings("local", "mysql+pymysql://u:p@host/db", "a", "b"),
            Settings("test", "sqlite://", "a", "b"),
            Settings("test", "mysql+pymysql://u:p@host/db", "same", "same"),
            Settings("test", "mysql+pymysql://u:p@host/db", "", "b"),
        )
        for settings in cases:
            with self.subTest(settings=settings):
                with self.assertRaises(RuntimeError):
                    settings.validate()

    def test_non_mysql_is_rejected(self):
        engine = create_engine("sqlite://")
        database = Database(engine, sessionmaker(engine))
        with self.assertRaisesRegex(RuntimeError, "only supports MySQL"):
            database.verify()

    def test_only_fastcall_environment_names_are_accepted(self):
        from fastcall_adapter.settings import Settings as AdapterSettings

        values = {
            "APP_ENV": "test",
            "FASTCALL_DATABASE_URL": "mysql+pymysql://new/db",
            "FASTCALL_MANAGEMENT_TOKEN": "new-management",
            "FASTCALL_RESOLVE_TOKEN": "new-resolve",
        }
        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_env()
            adapter_settings = AdapterSettings.from_env()
        self.assertEqual(settings.database_url, "mysql+pymysql://new/db")
        self.assertEqual(settings.management_token, "new-management")
        self.assertEqual(settings.resolve_token, "new-resolve")
        self.assertEqual(adapter_settings.database_url, "mysql+pymysql://new/db")

        with patch.dict("os.environ", {
            "APP_ENV": "test",
            "ROBOT_CONFIG_DATABASE_URL": "mysql+pymysql://old/db",
            "ROBOT_CONFIG_MANAGEMENT_TOKEN": "old-management",
            "ROBOT_CONFIG_RESOLVE_TOKEN": "old-resolve",
        }, clear=True):
            settings = Settings.from_env()
            adapter_settings = AdapterSettings.from_env()
        self.assertEqual(settings.database_url, "")
        self.assertEqual(settings.management_token, "")
        self.assertEqual(settings.resolve_token, "")
        self.assertEqual(adapter_settings.database_url, "")

    def test_production_component_settings_enforce_only_their_own_sip_contract(self):
        from fastcall_adapter.settings import Settings as AdapterSettings

        fastcall = Settings(
            app_env="prod",
            database_url="mysql+pymysql://u:p@host/db",
            management_token="management",
            resolve_token="resolve",
            console_admin_actor_id="admin",
            console_admin_password_hash="hash",
            console_session_secret="x" * 48,
            openapi_token="openapi",
            admin_token="admin-api",
            adapter_token="adapter-api",
            agent_token="agent",
            media_token="media",
        )
        fastcall.validate()
        with self.assertRaisesRegex(RuntimeError, "SIP must be enabled"):
            Settings(**{**fastcall.__dict__, "sip_enabled": False}).validate()

        adapter_values = {
            "app_env": "prod",
            "database_url": "mysql+pymysql://u:p@host/db",
            "admin_token": "admin",
            "adapter_token": "adapter",
            "agent_token": "agent",
            "media_token": "media",
        }
        AdapterSettings(**adapter_values).validate()
        for values in (
            {"freeswitch_dial_mode": "user"},
            {"freeswitch_dial_mode": "loopback"},
            {"sip_enabled": False},
        ):
            with self.subTest(values=values):
                with self.assertRaises(RuntimeError):
                    AdapterSettings(**{**adapter_values, **values}).validate()


class FakeDialect:
    name = "mysql"


class FakeResult:
    def __init__(self, statement):
        self.statement = str(statement)

    def scalar_one_or_none(self):
        if "GENERATION_EXPRESSION" in self.statement:
            return "case when `status` = 'active' then `user_id` else NULL end"
        return "STORED GENERATED"

    def scalar_one(self):
        return 0


class FakeConnection:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def execute(self, statement):
        return FakeResult(statement)


class FakeEngine:
    dialect = FakeDialect()

    def connect(self):
        return FakeConnection()


class SchemaStartupTests(unittest.TestCase):
    def test_missing_schema_is_rejected(self):
        database = Database(FakeEngine(), None)
        with patch("fastcall.infrastructure.database.inspect") as inspector:
            inspector.return_value.get_table_names.return_value = []
            with self.assertRaisesRegex(RuntimeError, "schema is missing"):
                database.verify()

    def test_missing_required_columns_are_rejected(self):
        database = Database(FakeEngine(), None)
        tables = [
            "organization", "tenant", "organization_membership", "tenant_membership",
            "api_credential", "webhook_credential", "sip_trunk", "tenant_trunk_grant",
            "sip_trunk_health", "robot_app", "robot_app_version", "robot_release",
            "robot_config_audit_log", "outbound_task", "task_contact",
            "outbound_call", "call_event", "call_blacklist", "webhook_delivery",
            "scheduler_state", "outbound_call_analysis", "console_user", "adapter_cell",
            "billing_rate", "call_charge", "billing_cost_entry", "billing_fx_rate",
            "supplier_cost_rate_version", "call_line_cost_estimate", "line_cost_estimation_state",
        ]
        with patch("fastcall.infrastructure.database.inspect") as inspector:
            inspector.return_value.get_table_names.return_value = tables
            inspector.return_value.get_columns.return_value = []
            with self.assertRaisesRegex(RuntimeError, "missing columns"):
                database.verify()

    def test_complete_mysql_schema_is_accepted(self):
        database = Database(FakeEngine(), None)
        tables = [
            "organization", "tenant", "organization_membership", "tenant_membership",
            "api_credential", "webhook_credential", "sip_trunk", "tenant_trunk_grant",
            "sip_trunk_health", "robot_app", "robot_app_version", "robot_release",
            "robot_config_audit_log", "outbound_task", "task_contact",
            "outbound_call", "call_event", "call_blacklist", "webhook_delivery",
            "scheduler_state", "outbound_call_analysis", "console_user", "adapter_cell",
            "billing_rate", "call_charge", "billing_cost_entry", "billing_fx_rate",
            "supplier_cost_rate_version", "call_line_cost_estimate", "line_cost_estimation_state",
        ]
        columns = {
            "origin", "mock_browser_uuid", "claim_generation", "dial_phase",
            "organization_id", "tenant_id", "trunk_id", "failover_from_call_id",
            "route_attempt_no", "failover_reason", "raw_sip_status",
            "adapter_owner_epoch", "adapter_owner_lease_until", "originate_deadline_at",
            "cell_id", "freeswitch_instance_id", "registration_epoch",
            "lifecycle_drain_epoch", "lifecycle_drain_boot_id",
            "pending_failover_from_call_id", "business_result", "active_user_id",
            "token_ciphertext", "token_key_version", "token_suffix", "active_main_tenant_id",
            "email", "password_hash", "display_name", "role", "status", "auth_version", "id", "created_at", "updated_at",
            "max_concurrent_calls", "calls_per_minute", "next_dial_at", "quota_version", "quota_mode",
            "outbound_proxy", "auth_realm", "from_domain",
            "communication_started_at", "communication_ended_at", "communication_channel_uuid",
            "communication_fact_status", "communication_fact_version",
            "line_attempt_at", "unanswered_confirmed_at", "rate_version_id", "state_version", "revision",
            "unit_cost_per_minute", "minimum_billable_seconds", "billing_increment_seconds", "enabled_at",
            "billing_enabled_at", "billing_policy_version", "billing_currency", "billing_timezone",
            "country_code", "number_type", "destination_prefix", "billing_eligible",
            "destination_ciphertext", "status", "entry_key", "scope_type", "component", "basis",
            "amount", "currency", "base_currency", "quote_currency", "version", "rate", "billing_period",
        }
        with patch("fastcall.infrastructure.database.inspect") as inspector:
            inspector.return_value.get_table_names.return_value = tables
            inspector.return_value.get_columns.side_effect = lambda table: [
                {"name": name} for name in columns
            ]
            inspector.return_value.get_indexes.return_value = [
                {"name": "uq_tenant_membership_active_user", "unique": True, "column_names": ["active_user_id"]},
                {"name": "uq_api_credential_active_main", "unique": True, "column_names": ["active_main_tenant_id"]},
            ]
            inspector.return_value.get_check_constraints.side_effect = lambda table: [
                {"name": name} for name in {
                    "supplier_cost_rate_version": {
                        "ck_supplier_cost_increment", "ck_supplier_cost_minimum_grid",
                        "ck_supplier_cost_unit_nonnegative", "ck_supplier_cost_connection_nonnegative",
                    },
                    "call_line_cost_estimate": {"ck_line_cost_estimate_status"},
                }.get(table, {f"ck_{table}_quota"})
            ]
            database.verify()
            inspector.return_value.get_columns.side_effect = lambda table: [
                {"name": name, "nullable": not (
                    table == "outbound_task" and name == "max_concurrent_calls"
                )}
                for name in columns
            ]
            with self.assertRaisesRegex(RuntimeError, "must be nullable"):
                database.verify()
            inspector.return_value.get_columns.side_effect = lambda table: [
                {"name": name, "nullable": True} for name in columns
            ]
            with self.assertRaisesRegex(RuntimeError, "must be non-null"):
                database.verify()
            inspector.return_value.get_columns.side_effect = lambda table: [
                {
                    "name": name,
                    "nullable": name in {
                        "max_concurrent_calls", "calls_per_minute", "next_dial_at", "updated_at",
                        "outbound_proxy", "auth_realm", "from_domain",
            "communication_started_at", "communication_ended_at", "communication_channel_uuid",
            "communication_fact_status", "communication_fact_version",
            "line_attempt_at", "unanswered_confirmed_at", "rate_version_id", "state_version", "revision",
            "unit_cost_per_minute", "minimum_billable_seconds", "billing_increment_seconds", "enabled_at",
            "billing_enabled_at", "billing_policy_version", "billing_currency", "billing_timezone",
            "country_code", "number_type", "destination_prefix", "billing_eligible",
            "destination_ciphertext", "status", "entry_key", "scope_type", "component", "basis",
            "amount", "currency", "base_currency", "quote_currency", "version", "rate", "billing_period",
                    },
                }
                for name in columns
            ]
            inspector.return_value.get_check_constraints.side_effect = None
            inspector.return_value.get_check_constraints.return_value = []
            with self.assertRaisesRegex(RuntimeError, "missing checks"):
                database.verify()


if __name__ == "__main__":
    unittest.main()
