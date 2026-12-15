import datetime
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pymysql
from pymysql.constants import CLIENT
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DatabaseError, IntegrityError
from sqlalchemy.orm import sessionmaker

from fastcall.application.global_dial_quota import GlobalDialQuotaUseCase
from fastcall.application.publication import PublicationUseCase
from fastcall.application.robot_apps import RobotAppsUseCase
from fastcall.application.validation import ValidateConfigUseCase
from fastcall.capabilities.loader import load_catalog
from fastcall_core.application.dto import MIN_STORED_DATETIME, new_id
from fastcall_core.application.outbound_ports import CallEventRecord
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import TenantScope
from fastcall_core.infrastructure.orm import RobotAppVersionModel, RobotConfigAuditLogModel
from fastcall_core.infrastructure.routing_orm import SipTrunkHealthModel, SipTrunkModel
from fastcall_core.infrastructure.outbound_orm import (
    CallEventModel,
    OutboundCallModel,
    OutboundTaskModel,
    WebhookDeliveryModel,
    WebhookEndpointModel,
)
from fastcall.application.outbound_tasks import OutboundTasksUseCase
from fastcall_adapter.application.ownership import AdapterOwnershipService
from fastcall_adapter.infrastructure.uow import SqlAlchemyAdapterUnitOfWork
from fastcall.application.console_users import ConsoleUsersUseCase
from fastcall.application.credential_admin import CredentialAdminUseCase
from fastcall.application.tenancy import seed_default_tenancy
from fastcall.application.tenant_admin import TenantAdminUseCase
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from tests.unit.fastcall.fixtures import valid_config
from tests.unit.fastcall.test_outbound_repositories import (
    NOW,
    contact_record,
    task_record,
)


TEST_DATABASE_URL = os.getenv("FASTCALL_TEST_DATABASE_URL")


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "Requires a dedicated FASTCALL_TEST_DATABASE_URL MySQL database",
)
class MySQLIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.database_url = TEST_DATABASE_URL
        if not self.database_url.startswith("mysql+pymysql://"):
            raise RuntimeError("MySQL integration tests require a PyMySQL URL")
        self.engine = create_engine(self.database_url, isolation_level="READ COMMITTED")
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self._drop_schema()
        self._initialize_schema()
        self.uow = SqlAlchemyUnitOfWork(self.sessions())
        GlobalDialQuotaUseCase(self.uow).initialize(50, 600)
        self.validator = ValidateConfigUseCase(load_catalog())
        self.apps = RobotAppsUseCase(self.uow)
        self.app = self.apps.create(
            "example-standard-en", "Standard English", valid_config(), "integration"
        )

    def tearDown(self):
        if hasattr(self, "uow"):
            self.uow.close()
        if hasattr(self, "engine"):
            self._drop_schema()
            self.engine.dispose()

    def _initialize_schema(self):
        self._execute_sql_file("deploy/mysql/fastcall_current_schema.sql")
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO adapter_cell (
                    id, dispatch_url, admin_status, max_concurrent_calls,
                    adapter_boot_id, registration_epoch, freeswitch_instance_id,
                    last_heartbeat_at, created_at, updated_at
                ) VALUES (
                    'cell-default', 'http://adapter:8767', 'enabled', 50,
                    'test-boot', 1, 'fs-test', UTC_TIMESTAMP(6), UTC_TIMESTAMP(6), UTC_TIMESTAMP(6)
                )
            """))

    def _execute_sql_file(self, path):
        from tests.integration.fastcall_mysql.sql_snapshot import execute_sql_file

        parsed = urlsplit(self.database_url)
        connection = pymysql.connect(
            host=parsed.hostname, port=parsed.port or 3306,
            user=unquote(parsed.username or ""), password=unquote(parsed.password or ""),
            database=parsed.path.lstrip("/"), autocommit=True,
            client_flag=CLIENT.MULTI_STATEMENTS,
        )
        try:
            execute_sql_file(connection, path)
        finally:
            connection.close()

    def _drop_schema(self):
        with self.engine.begin() as connection:
            for table in ("robot_app_version", "robot_config_audit_log"):
                connection.execute(text(f"DROP TRIGGER IF EXISTS {table}_no_update"))
                connection.execute(text(f"DROP TRIGGER IF EXISTS {table}_no_delete"))
            for table in (
                "call_transcript", "call_record", "scheduler_state", "outbound_call_analysis", "call_analysis",
                "sip_trunk_health", "adapter_cell", "tenant_trunk_grant", "sip_trunk_secret", "sip_trunk",
                "webhook_delivery", "call_blacklist", "call_event",
                "outbound_call", "task_contact", "outbound_task",
                "robot_config_audit_log", "robot_release", "robot_app_version",
                "robot_app", "api_credential", "webhook_credential", "tenant_membership",
                "organization_membership", "tenant", "organization",
            ):
                connection.execute(text(f"DROP TABLE IF EXISTS {table}"))

    def test_concurrent_publish_creates_one_version(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)

        def publish():
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                return PublicationUseCase(uow, self.validator).publish(
                    self.app["app_id"], 1, report["config_hash"], "integration"
                )
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: publish(), range(2)))
        self.assertEqual(results[0]["robot_app_version_id"], results[1]["robot_app_version_id"])
        self.uow.session.rollback()
        self.assertEqual(self.uow.session.query(RobotAppVersionModel).count(), 1)

    def test_webhook_claim_skips_rows_locked_by_another_worker(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        task = task_record()
        task.id = "task_mysql"
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        self.uow.tasks.add(task)
        self.uow.session.add(WebhookEndpointModel(
            id="ep_mysql", tenant_id="tenant_default", url="https://crm.example/callback",
            status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.commit()
        self.uow.session.add(WebhookDeliveryModel(
            id="delivery_mysql", event_id="task:mysql", aggregate_type="task",
            aggregate_id="task_mysql", aggregate_revision=1, task_id="task_mysql",
            contact_id=None, call_id=None, event_type="task.completed", endpoint_id="ep_mysql",
            endpoint_url="https://crm.example/callback", payload_json={"status": "completed"},
            status="pending", delivery_owner=None, delivery_lease_until=None,
            attempt_count=0, next_delivery_at=NOW, last_http_status=None,
            last_error=None, delivered_at=None, created_at=NOW,
        ))
        self.uow.commit()
        first = SqlAlchemyUnitOfWork(self.sessions())
        second = SqlAlchemyUnitOfWork(self.sessions())
        claimed = first.webhook_worker.claim_due(NOW, "worker-a")
        self.assertEqual([item.id for item in claimed], ["delivery_mysql"])
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(second.webhook_worker.claim_due, NOW, "worker-b")
        try:
            self.assertEqual(future.result(timeout=2), [])
        finally:
            first.rollback()
            second.rollback()
            first.close()
            second.close()
            executor.shutdown(wait=True)
        third = SqlAlchemyUnitOfWork(self.sessions())
        fourth = SqlAlchemyUnitOfWork(self.sessions())
        try:
            self.assertEqual(
                [item.id for item in third.webhook_worker.claim_due(NOW, "worker-c")],
                ["delivery_mysql"],
            )
            third.commit()
            delivery = third.session.get(WebhookDeliveryModel, "delivery_mysql")
            delivery.delivery_lease_until = NOW - datetime.timedelta(seconds=1)
            third.commit()
            self.assertEqual(
                [item.id for item in fourth.webhook_worker.claim_due(NOW, "worker-d")],
                ["delivery_mysql"],
            )
            fourth.commit()
            with self.assertRaises(RobotConfigError):
                third.webhook_worker.mark_delivered("delivery_mysql", "worker-c", 204, NOW)
            third.rollback()
            self.assertEqual(
                fourth.session.get(WebhookDeliveryModel, "delivery_mysql").delivery_owner,
                "worker-d",
            )
            fourth.webhook_worker.mark_delivered("delivery_mysql", "worker-d", 204, NOW)
            fourth.commit()
        finally:
            third.close()
            fourth.close()

    def test_triggers_reject_version_and_audit_mutation(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        version = self.uow.session.get(RobotAppVersionModel, published["robot_app_version_id"])
        version.created_by = "other"
        with self.assertRaises(Exception):
            self.uow.session.commit()
        self.uow.session.rollback()
        audit = self.uow.session.execute(
            select(RobotConfigAuditLogModel).where(
                RobotConfigAuditLogModel.action == "version.publish"
            )
        ).scalar_one()
        with self.assertRaises(Exception):
            self.uow.session.delete(audit)
            self.uow.session.commit()
        self.uow.session.rollback()

    def test_real_schema_startup_check_and_resolve(self):
        from fastcall.application.resolve import ResolveUseCase
        from fastcall.infrastructure.database import Database

        Database(self.engine, self.sessions).verify()
        from fastcall_adapter.infrastructure.database import Database as AdapterDatabase
        AdapterDatabase(self.engine, self.sessions).verify()
        with self.assertRaises(DatabaseError):
            self.uow.session.execute(
                text("UPDATE robot_app SET max_concurrent_calls = 10 WHERE id = :app_id"),
                {"app_id": self.app["app_id"]},
            )
            self.uow.session.commit()
        self.uow.session.rollback()
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        resolved = ResolveUseCase(self.uow).execute("example-standard-en")
        self.assertEqual(resolved["robot_app_version_id"], published["robot_app_version_id"])
        self.assertEqual(resolved["config_hash"], report["config_hash"])
        self.assertEqual(resolved["app_config"], valid_config())

    def test_tenant_membership_and_webhook_ids_fit_real_schema(self):
        scope = TenantScope("org_default", "tenant_default")
        seed_default_tenancy(self.uow)
        created = ConsoleUsersUseCase(self.uow).create_user(
            f"{new_id('member')}@example.test", "Member", "viewer", "integration"
        )
        member = TenantAdminUseCase(self.uow, scope).add_member(
            created["user"]["user_id"], "admin", "integration"
        )["member"]
        webhook = CredentialAdminUseCase(self.uow, scope).bind_webhook_secret(
            "mysql-hook", ("mysql-hook",)
        )
        self.assertEqual(member["role"], "admin")
        self.assertLessEqual(len(webhook["credential_id"]), 40)
        self.assertEqual(webhook["secret_ref"], "mysql-hook")

    def test_concurrent_tenant_disable_preserves_last_active(self):
        scope = TenantScope("org_default", "tenant_default")
        seed_default_tenancy(self.uow)
        tenant = TenantAdminUseCase(self.uow, scope).create_tenant(
            "tenant-b", "Tenant B", "integration", "test", "test", ()
        )

        def disable(tenant_id):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                TenantAdminUseCase(uow, scope).set_tenant_status(
                    tenant_id, "disabled", "integration"
                )
                return "disabled"
            except RobotConfigError as error:
                uow.rollback()
                return error.code
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                disable, ["tenant_default", tenant["tenant_id"]]
            ))
        self.assertEqual(sorted(results), ["LAST_ACTIVE_TENANT", "disabled"])
        self.assertEqual(
            self.uow.tenants.count_active_organization_tenants("org_default"), 1
        )

    def test_single_identity_transfer_and_unique_constraint(self):
        scope = TenantScope("org_default", "tenant_default")
        seed_default_tenancy(self.uow)
        tenant = TenantAdminUseCase(self.uow, scope).create_tenant(
            "tenant-b", "Tenant B", "integration", "test", "test", ()
        )
        created = ConsoleUsersUseCase(self.uow).create_user(
            f"{new_id('member')}@example.test", "Member", "viewer", "integration"
        )
        user_id = created["user"]["user_id"]

        def add(tenant_id):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                TenantAdminUseCase(uow, TenantScope("org_default", tenant_id)).add_member(
                    user_id, "operator", "integration"
                )
                return "created"
            except RobotConfigError as error:
                uow.rollback()
                return error.code
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(add, ["tenant_default", tenant["tenant_id"]]))
        self.assertEqual(sorted(results), ["TENANT_IDENTITY_CONFLICT", "created"])
        active = self.uow.tenants.get_active_tenant_membership(user_id)
        self.assertIsNotNone(active)
        first_tenant = active.tenant_id
        second_tenant = (
            tenant["tenant_id"] if first_tenant == "tenant_default" else "tenant_default"
        )
        with self.engine.begin() as connection:
            with self.assertRaises(DatabaseError):
                connection.execute(text("""
                    INSERT INTO tenant_membership
                        (id, tenant_id, user_id, role, status, created_at, updated_at)
                    VALUES
                        ('manual-duplicate', :tenant_id, :user_id, 'viewer', 'active', NOW(), NOW())
                """), {"tenant_id": second_tenant, "user_id": user_id})
        original_version = self.uow.console_users.get(user_id).auth_version
        TenantAdminUseCase(self.uow, scope).transfer_membership(
            user_id, second_tenant, "admin", "integration"
        )
        TenantAdminUseCase(self.uow, scope).transfer_membership(
            user_id, first_tenant, "viewer", "integration"
        )
        memberships = self.uow.tenants.list_tenant_memberships_for_user(user_id)
        self.assertEqual(len(memberships), 2)
        self.assertEqual(sum(item.status == "active" for item in memberships), 1)
        current = next(item for item in memberships if item.status == "active")
        self.assertEqual(current.tenant_id, first_tenant)
        self.assertEqual(self.uow.console_users.get(user_id).auth_version, original_version + 2)
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_unique_identity_writes_map_to_business_errors(self):
        scope = TenantScope("org_default", "tenant_default")
        seed_default_tenancy(self.uow)
        email = f"{new_id('member')}@example.test"

        def create_user(_):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                ConsoleUsersUseCase(uow).create_user(email, "Member", "viewer", "integration")
                return "created"
            except RobotConfigError as error:
                uow.rollback()
                return error.code
            finally:
                uow.close()

        def create_tenant(_):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                TenantAdminUseCase(uow, scope).create_tenant(
                    "same-code", "Same", "integration", "test", "test", ()
                )
                return "created"
            except RobotConfigError as error:
                uow.rollback()
                return error.code
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            user_results = list(executor.map(create_user, range(2)))
            tenant_results = list(executor.map(create_tenant, range(2)))
        self.assertEqual(sorted(user_results), ["USER_EXISTS", "created"])
        self.assertEqual(sorted(tenant_results), ["TENANT_EXISTS", "created"])

    def test_single_identity_upgrade_precheck_and_metadata(self):
        scope = TenantScope("org_default", "tenant_default")
        seed_default_tenancy(self.uow)
        tenant = TenantAdminUseCase(self.uow, scope).create_tenant(
            "tenant-b", "Tenant B", "integration", "test", "test", ()
        )
        created = ConsoleUsersUseCase(self.uow).create_user(
            f"{new_id('member')}@example.test", "Member", "viewer", "integration"
        )
        user_id = created["user"]["user_id"]
        with self.engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE tenant_membership "
                "DROP INDEX uq_tenant_membership_active_user, DROP COLUMN active_user_id"
            ))
            connection.execute(text("""
                INSERT INTO tenant_membership
                    (id, tenant_id, user_id, role, status, created_at, updated_at)
                VALUES
                    ('membership-default', 'tenant_default', :user_id, 'admin', 'active', NOW(), NOW()),
                    ('membership-b', :tenant_id, :user_id, 'viewer', 'active', NOW(), NOW())
            """), {"tenant_id": tenant["tenant_id"], "user_id": user_id})
            connection.execute(text("""
                INSERT INTO organization_membership
                    (id, organization_id, user_id, role, status, created_at, updated_at)
                VALUES
                    ('owner-conflict', 'org_default', :user_id, 'owner', 'active', NOW(), NOW())
            """), {"user_id": user_id})
        with self.assertRaises(pymysql.err.OperationalError):
            self._execute_sql_file("deploy/mysql/fastcall_single_identity_upgrade.sql")
        with self.engine.begin() as connection:
            connection.execute(text("DELETE FROM tenant_membership WHERE id = 'membership-b'"))
        with self.assertRaises(pymysql.err.OperationalError):
            self._execute_sql_file("deploy/mysql/fastcall_single_identity_upgrade.sql")
        with self.engine.begin() as connection:
            connection.execute(text("DELETE FROM organization_membership WHERE id = 'owner-conflict'"))
        self._execute_sql_file("deploy/mysql/fastcall_single_identity_upgrade.sql")
        with self.engine.connect() as connection:
            extra = connection.execute(text("""
                SELECT EXTRA FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tenant_membership'
                  AND COLUMN_NAME = 'active_user_id'
            """)).scalar_one()
            unique = connection.execute(text("""
                SELECT NON_UNIQUE FROM information_schema.STATISTICS
                WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tenant_membership'
                  AND INDEX_NAME = 'uq_tenant_membership_active_user'
            """)).scalar_one()
        self.assertEqual(extra, "STORED GENERATED")
        self.assertEqual(unique, 0)
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_primary_credential_concurrent_create_copy_and_rotate(self):
        scope = TenantScope("org_default", "tenant_default")
        seed_default_tenancy(self.uow)
        codec = SecretCodec({"v1": b"k" * 32}, "v1")

        def create(_):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                result = CredentialAdminUseCase(uow, scope, secret_codec=codec).create_credential(
                    "tenant", "Primary", "integration"
                )
                return result
            except RobotConfigError as error:
                uow.rollback()
                return error.code
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(create, range(2)))
        errors = [item for item in results if isinstance(item, str)]
        created = next(item for item in results if isinstance(item, dict))
        self.assertEqual(errors, ["PRIMARY_CREDENTIAL_EXISTS"])
        credential_id = created["credential"]["credential_id"]
        copied = CredentialAdminUseCase(self.uow, scope, secret_codec=codec).reveal_credential(
            credential_id, "integration"
        )
        self.assertEqual(copied["token"], created["token"])
        rotated = CredentialAdminUseCase(self.uow, scope, secret_codec=codec).rotate_credential(
            credential_id, "integration"
        )
        self.assertNotEqual(rotated["token"], created["token"])
        with self.assertRaisesRegex(RobotConfigError, "not active"):
            CredentialAdminUseCase(self.uow, scope, secret_codec=codec).reveal_credential(
                credential_id, "integration"
            )
        self.assertEqual(self.uow.credentials.get_active_main("tenant_default") is not None, True)
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_credential_upgrade_adds_copyable_primary_token_schema(self):
        with self.engine.begin() as connection:
            connection.execute(text("""
                ALTER TABLE api_credential
                DROP INDEX uq_api_credential_active_main,
                DROP COLUMN active_main_tenant_id,
                DROP COLUMN token_suffix,
                DROP COLUMN token_key_version,
                DROP COLUMN token_ciphertext
            """))
        self._execute_sql_file("deploy/mysql/fastcall_credential_upgrade.sql")
        with self.engine.connect() as connection:
            unique = connection.execute(text("""
                SELECT NON_UNIQUE FROM information_schema.STATISTICS
                WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'api_credential'
                  AND INDEX_NAME = 'uq_api_credential_active_main'
            """)).scalar_one()
        self.assertEqual(unique, 0)
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_outbound_reservation_and_concurrent_event_deduplication(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        self.uow.commit()
        outbound = SqlAlchemyUnitOfWork(self.sessions())
        task = task_record()
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        outbound.tasks.add(task)
        outbound.contacts.add(contact_record())
        outbound.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        outbound.commit()

        def enqueue(index):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                inserted = uow.call_events.enqueue(CallEventRecord(
                    id=f"event_row_{index}", source="agent",
                    event_id="agent:call_1:1:ready", event_type="session.ready",
                    task_id="task_1", contact_id="contact_1", call_id="call_1",
                    occurred_at=NOW, received_at=NOW, payload_json={"ready": True},
                    payload_hash="a" * 64, process_status="pending", process_owner=None,
                    process_lease_until=None, process_attempts=0, next_process_at=NOW,
                    processed_at=None, last_error=None,
                ))
                uow.commit()
                return inserted
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(enqueue, range(2)))
        self.assertEqual(sorted(results), [False, True])
        outbound.session.rollback()
        self.assertEqual(outbound.session.query(CallEventModel).count(), 1)
        outbound.calls.release_unauthorized_reservation("call_1", 1, NOW)
        outbound.commit()
        self.assertEqual(outbound.contacts.get("contact_1").status, "pending")
        self.assertEqual(outbound.calls.count_active(), 0)
        outbound.close()

    def test_adapter_cell_upgrade_adds_default_cell_contract(self):
        with self.engine.begin() as connection:
            connection.execute(text("""
                ALTER TABLE outbound_call
                DROP INDEX ix_call_cell_status,
                DROP COLUMN freeswitch_instance_id,
                DROP COLUMN cell_id
            """))
            connection.execute(text("""
                ALTER TABLE sip_trunk_health
                DROP FOREIGN KEY health_trunk_fk,
                DROP FOREIGN KEY health_cell_fk,
                DROP INDEX ix_health_trunk,
                DROP INDEX ix_health_cell_writer,
                DROP PRIMARY KEY,
                DROP COLUMN cell_id,
                DROP COLUMN freeswitch_instance_id,
                DROP COLUMN registration_epoch
            """))
            connection.execute(text("""
                ALTER TABLE sip_trunk_health
                ADD PRIMARY KEY (trunk_id),
                ADD CONSTRAINT health_trunk_fk FOREIGN KEY (trunk_id)
                    REFERENCES sip_trunk (id)
            """))
            connection.execute(text("DROP TABLE adapter_cell"))
            self._execute_sql_file("deploy/mysql/adapter_cell_upgrade.sql")
            self._execute_sql_file("deploy/mysql/adapter_cell_trunk_upgrade.sql")
            self._execute_sql_file("deploy/mysql/adapter_cell_lifecycle_upgrade.sql")
        with self.engine.connect() as connection:
            columns = {
                row[0] for row in connection.execute(text("""
                    SELECT COLUMN_NAME FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'adapter_cell'
                """))
            }
        self.assertIn("registration_epoch", columns)
        self.assertIn("freeswitch_instance_id", columns)
        self.assertIn("lifecycle_drain_epoch", columns)
        self.assertIn("lifecycle_drain_boot_id", columns)
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_cell_trunk_upgrade_preserves_foreign_key_and_invalidates_evidence(self):
        trunk = SipTrunkModel(
            id="trunk-upgrade", organization_id="org_default", code="trunk-upgrade",
            display_name="Upgrade", provider="test", destination_prefix="1",
            admin_status="enabled", max_concurrent_calls=10, calls_per_minute=60,
            state_version=1, created_at=datetime.datetime.now(datetime.timezone.utc),
            updated_at=datetime.datetime.now(datetime.timezone.utc),
        )
        self.uow.session.add(trunk)
        self.uow.session.flush()
        self.uow.session.add(SipTrunkHealthModel(
            trunk_id=trunk.id, inventory_present=True, health_state="healthy",
            registration_state="reged", observed_at=datetime.datetime.now(datetime.timezone.utc),
            last_success_at=None, last_failure_at=None, consecutive_failures=0,
            consecutive_successes=1, last_error_code=None, unhealthy_reason="none",
            recent_window_started_at=None, recent_technical_failure_count=0,
            recent_distinct_failure_call_count=0, recovering_probe_call_id=None,
            probe_lease_until=None, apply_state="applied", applied_config_revision=1,
            health_observed_config_revision=1,
        ))
        self.uow.commit()
        with self.engine.begin() as connection:
            connection.execute(text("""
                ALTER TABLE adapter_cell
                DROP COLUMN lifecycle_drain_epoch,
                DROP COLUMN lifecycle_drain_boot_id
            """))
            connection.execute(text("""
                ALTER TABLE sip_trunk_health
                DROP FOREIGN KEY health_trunk_fk,
                DROP FOREIGN KEY health_cell_fk,
                DROP INDEX ix_health_trunk,
                DROP INDEX ix_health_cell_writer,
                DROP PRIMARY KEY,
                DROP COLUMN cell_id,
                DROP COLUMN freeswitch_instance_id,
                DROP COLUMN registration_epoch
            """))
            connection.execute(text("""
                ALTER TABLE sip_trunk_health
                ADD PRIMARY KEY (trunk_id),
                ADD CONSTRAINT health_trunk_fk FOREIGN KEY (trunk_id)
                    REFERENCES sip_trunk (id)
            """))
        invalidation, ddl = Path(
            "deploy/mysql/adapter_cell_trunk_upgrade.sql"
        ).read_text().split("ALTER TABLE", 1)
        invalidation, cell_seed = invalidation.split("INSERT INTO", 1)
        with self.engine.begin() as connection:
            connection.exec_driver_sql(invalidation)
            connection.exec_driver_sql("INSERT INTO" + cell_seed)
        with self.engine.connect() as connection:
            interrupted = connection.execute(text("""
                SELECT apply_state, health_state, observed_at
                FROM sip_trunk_health WHERE trunk_id = 'trunk-upgrade'
            """)).one()
        self.assertEqual(tuple(interrupted), ("pending", "unknown", None))
        with self.engine.begin() as connection:
            connection.exec_driver_sql("ALTER TABLE" + ddl)
        self._execute_sql_file("deploy/mysql/adapter_cell_lifecycle_upgrade.sql")
        self.uow.session.expire_all()
        health = self.uow.session.get(
            SipTrunkHealthModel, ("cell-default", "trunk-upgrade")
        )
        self.assertEqual(health.apply_state, "pending")
        self.assertEqual(health.health_state, "unknown")
        self.assertIsNone(health.observed_at)
        from sqlalchemy import inspect
        foreign_keys = inspect(self.engine).get_foreign_keys("sip_trunk_health")
        self.assertEqual(
            {tuple(item["constrained_columns"]) for item in foreign_keys},
            {("cell_id",), ("trunk_id",)},
        )
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_trunk_routing_upgrade_preserves_existing_default_route(self):
        self.uow.session.add(SipTrunkModel(
            id="trunk-routing-upgrade", organization_id="org_default", code="routing-upgrade",
            display_name="Routing upgrade", provider="test", destination_prefix="1",
            admin_status="disabled", max_concurrent_calls=2, calls_per_minute=30,
            host="sip.example.com", port=5060, transport="udp", register=False,
            sip_username="", from_user="", caller_id_in_from=False,
            outbound_plus_replacement="", config_revision=1, state_version=1,
            created_at=datetime.datetime.now(datetime.timezone.utc),
            updated_at=datetime.datetime.now(datetime.timezone.utc),
        ))
        self.uow.commit()
        with self.engine.begin() as connection:
            connection.execute(text("""
                ALTER TABLE sip_trunk
                DROP COLUMN outbound_proxy,
                DROP COLUMN auth_realm,
                DROP COLUMN from_domain
            """))

        self._execute_sql_file("deploy/mysql/fastcall_trunk_routing_upgrade.sql")

        self.uow.session.expire_all()
        trunk = self.uow.session.get(SipTrunkModel, "trunk-routing-upgrade")
        self.assertIsNone(trunk.outbound_proxy)
        self.assertIsNone(trunk.auth_realm)
        self.assertIsNone(trunk.from_domain)
        self.assertEqual(trunk.host, "sip.example.com")
        self.assertEqual(trunk.config_revision, 1)
        from fastcall.infrastructure.database import Database
        from fastcall_adapter.infrastructure.database import Database as AdapterDatabase
        Database(self.engine, self.sessions).verify()
        AdapterDatabase(self.engine, self.sessions).verify()

    def test_adapter_owner_uses_database_time_and_atomic_takeover(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        self.uow.commit()
        outbound = SqlAlchemyUnitOfWork(self.sessions())
        task = task_record()
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        outbound.tasks.add(task)
        outbound.contacts.add(contact_record())
        outbound.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        call = outbound.session.get(OutboundCallModel, "call_1")
        call.status = "talking"
        call.dial_requested_at = NOW
        call.adapter_boot_id = "old-boot"
        call.state_version = 7
        outbound.commit()

        service = AdapterOwnershipService(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), "new-boot"
        )
        self.assertEqual(service.initialize()["adopted"], ["call_1"])
        with self.engine.connect() as connection:
            epoch, valid_lease, state_version = connection.execute(text("""
                SELECT adapter_owner_epoch,
                       adapter_owner_lease_until > UTC_TIMESTAMP(6), state_version
                FROM outbound_call WHERE id = 'call_1'
            """)).one()
        self.assertEqual((epoch, valid_lease, state_version), (1, 1, 7))

        outbound.session.expire_all()
        call = outbound.session.get(OutboundCallModel, "call_1")
        call.adapter_owner_lease_until = datetime.datetime(2000, 1, 1)
        outbound.commit()
        self.assertEqual(service.run_once()["taken_over"], ["call_1"])
        self.assertEqual(service.run_once()["renewed"], 1)
        with self.engine.connect() as connection:
            epoch, valid_lease, state_version = connection.execute(text("""
                SELECT adapter_owner_epoch,
                       adapter_owner_lease_until > UTC_TIMESTAMP(6), state_version
                FROM outbound_call WHERE id = 'call_1'
            """)).one()
        self.assertEqual((epoch, valid_lease, state_version), (2, 1, 7))
        outbound.close()

    def test_failover_parent_unique_constraint_rejects_second_child(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        task = task_record()
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        self.uow.tasks.add(task)
        self.uow.contacts.add(contact_record())
        self.uow.calls.reserve("contact_1", "parent_call", "parent_origin", NOW, NOW)
        self.uow.commit()
        for index in (1, 2):
            self.uow.session.add(OutboundCallModel(
                id=f"child_call_{index}", task_id="task_1", contact_id="contact_1",
                call_no=index + 1, status="reserved", robot_version_id=published["robot_app_version_id"],
                config_hash=published["config_hash"], origination_uuid=f"child_origin_{index}",
                claim_generation=0, session_state="unclaimed", dial_phase="prepared",
                state_version=1, created_at=NOW, failover_from_call_id="parent_call",
                route_attempt_no=2,
            ))
            if index == 1:
                self.uow.commit()
        with self.assertRaises(IntegrityError):
            self.uow.commit()
        self.uow.rollback()
        self.assertEqual(self.uow.session.query(OutboundCallModel).count(), 2)

    def test_scheduler_state_lock_serializes_independent_transactions(self):
        intervals = [None, None]

        def worker(index):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                state = uow.scheduler_state.initialize()
                started_at = time.monotonic()
                time.sleep(0.1)
                state.next_dial_at = NOW
                uow.scheduler_state.save(state)
                ended_at = time.monotonic()
                uow.commit()
                intervals[index] = (started_at, ended_at)
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(worker, range(2)))
        first, second = sorted(intervals)
        self.assertLessEqual(first[1], second[0])

    def test_scheduler_keyset_scans_null_rows_beyond_page_size(self):
        for index in range(205):
            task = task_record(f"page_task_{index:03}", f"page_customer_{index:03}")
            task.robot_app_id = self.app["app_id"]
            task.robot_version_id = None
            task.config_hash = None
            self.uow.tasks.add(task)
            contact = contact_record(
                f"page_contact_{index:03}", task.id, f"{index:064x}"
            )
            contact.customer_contact_id = f"page-contact-{index:03}"
            contact.import_seq = index + 1
            contact.next_call_at = None
            self.uow.contacts.add(contact)
        for index in range(1, 205):
            contact = contact_record(
                f"page_extra_contact_{index:03}", "page_task_000", f"{index:064x}"
            )
            contact.customer_contact_id = f"page-extra-contact-{index:03}"
            contact.import_seq = index + 1
            contact.next_call_at = None
            self.uow.contacts.add(contact)
        self.uow.commit()

        tasks = []
        after = None
        while True:
            page = self.uow.scheduling.list_running_tasks(after=after)
            tasks.extend(page)
            if len(page) < 200:
                break
            last = page[-1]
            after = (
                last.last_dispatched_at or MIN_STORED_DATETIME,
                last.created_at,
                last.id,
            )
        self.assertEqual(len({task.id for task in tasks}), 205)

        contacts = []
        after = None
        while True:
            page = self.uow.contacts.list_due("page_task_000", NOW, after=after)
            contacts.extend(page)
            if len(page) < 200:
                break
            last = page[-1]
            after = (
                last.next_call_at or MIN_STORED_DATETIME,
                last.import_seq,
                last.id,
            )
        self.assertEqual(len({contact.id for contact in contacts}), 205)
        self.assertEqual(contacts[0].import_seq, 1)
        self.assertEqual(contacts[-1].import_seq, 205)

    def test_global_quota_check_rejects_null_values_with_initialized_version(self):
        for max_concurrent, calls_per_minute in ((None, None), (None, 60), (50, None)):
            with self.subTest(max_concurrent=max_concurrent, calls_per_minute=calls_per_minute):
                with self.assertRaises(DatabaseError):
                    with self.engine.begin() as connection:
                        connection.execute(
                            text("""
                                UPDATE scheduler_state
                                SET max_concurrent_calls = :max_concurrent,
                                    calls_per_minute = :calls_per_minute,
                                    quota_version = 1
                                WHERE id = 1
                            """),
                            {
                                "max_concurrent": max_concurrent,
                                "calls_per_minute": calls_per_minute,
                            },
                        )
                self.uow.session.rollback()

    def test_global_quota_upgrade_preserves_uninitialized_environment_handoff(self):
        with self.engine.begin() as connection:
            connection.execute(text("""
                ALTER TABLE scheduler_state
                DROP CHECK ck_scheduler_state_quota,
                DROP COLUMN max_concurrent_calls,
                DROP COLUMN calls_per_minute,
                DROP COLUMN quota_version,
                DROP COLUMN updated_at,
                MODIFY COLUMN next_dial_at datetime DEFAULT NULL
            """))
        self._execute_sql_file("deploy/mysql/fastcall_global_quota_upgrade.sql")
        state = self.uow.scheduler_state.initialize()
        self.assertEqual(state.quota_version, 0)
        self.assertIsNone(state.max_concurrent_calls)
        self.uow.rollback()
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()

    def test_global_quota_updates_apply_to_concurrent_reservations(self):
        from fastcall.application.trunk_admin import TrunkAdminUseCase
        from fastcall_core.domain.tenancy import TenantScope
        from fastcall.infrastructure.tenant_orm import TenantModel

        scope = TenantScope("org_default", "tenant_default")
        self.uow.tenants.add_tenant(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        task = task_record("global_quota_task", "global_quota_customer")
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        self.uow.tasks.add(task)
        for index in (1, 2):
            contact = contact_record(
                f"global_contact_{index}", "global_quota_task", chr(ord("a") + index) * 64
            )
            contact.customer_contact_id = f"global-customer-{index}"
            contact.import_seq = index
            self.uow.contacts.add(contact)
        trunk = TrunkAdminUseCase(self.uow, scope).create_trunk({
            "code": "global-quota-route", "display_name": "Global quota route", "provider": "test",
            "destination_prefix": "1", "max_concurrent_calls": 10, "calls_per_minute": 600,
            "host": "sip.example.com", "register": False,
        }, "integration")
        TrunkAdminUseCase(self.uow, scope).create_grant(
            trunk["trunk_id"], "tenant_default",
            {"max_concurrent_calls": 10, "calls_per_minute": 600}, "integration",
        )
        health = self.uow.session.get(
            SipTrunkHealthModel, ("cell-default", trunk["trunk_id"])
        )
        health.inventory_present = True
        health.health_state = "healthy"
        health.registration_state = "reged"
        health.observed_at = NOW
        health.apply_state = "applied"
        health.applied_config_revision = 1
        health.health_observed_config_revision = 1
        self.uow.commit()
        TrunkAdminUseCase(self.uow, scope, clock=lambda: NOW).update_trunk(
            trunk["trunk_id"], {"admin_status": "enabled"}, 1, "integration"
        )
        GlobalDialQuotaUseCase(self.uow).update(1, 600, 1, "integration")

        def reserve(index):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                reservation = uow.scheduling.reserve_dialable(
                    f"global_contact_{index}", f"global_call_{index}", f"global_origin_{index}",
                    NOW, NOW, [("a" * 64, "v1")],
                    auto_route=True, phone="+12025550101",
                )
                if reservation.call is not None:
                    uow.commit()
                return reservation
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, (1, 2)))
        self.assertEqual(sum(result.call is not None for result in results), 1)

        GlobalDialQuotaUseCase(self.uow).update(2, 600, 2, "integration")
        remaining = 2 if results[0].call is not None else 1
        reservation = reserve(remaining)
        self.assertIsNotNone(reservation.call)
        self.uow.session.rollback()
        self.assertEqual(
            self.uow.contacts.get(f"global_contact_{remaining}").status, "calling"
        )

    def test_concurrent_routed_reservations_respect_trunk_capacity(self):
        from fastcall.application.trunk_admin import TrunkAdminUseCase
        from fastcall_core.domain.tenancy import TenantScope
        from fastcall.infrastructure.tenant_orm import TenantModel
        scope = TenantScope("org_default", "tenant_default")
        self.uow.tenants.add_tenant(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        task = task_record("route_task", "route_customer")
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        self.uow.tasks.add(task)
        for index in (1, 2):
            contact = contact_record(
                f"route_contact_{index}", "route_task", chr(ord("a") + index) * 64
            )
            contact.customer_contact_id = f"customer-{index}"
            contact.import_seq = index
            self.uow.contacts.add(contact)
        trunk = TrunkAdminUseCase(self.uow, scope).create_trunk({
            "code": "route-mysql", "display_name": "Route MySQL", "provider": "test",
            "destination_prefix": "1", "max_concurrent_calls": 1, "calls_per_minute": 60,
            "host": "sip.example.com", "register": False,
        }, "integration")
        grant = TrunkAdminUseCase(self.uow, scope).create_grant(
            trunk["trunk_id"], "tenant_default",
            {"max_concurrent_calls": 1, "calls_per_minute": 60}, "integration",
        )
        health = self.uow.session.get(
            SipTrunkHealthModel, ("cell-default", trunk["trunk_id"])
        )
        health.inventory_present = True
        health.health_state = "healthy"
        health.registration_state = "reged"
        health.observed_at = NOW
        health.apply_state = "applied"
        health.applied_config_revision = 1
        health.health_observed_config_revision = 1
        self.uow.commit()
        TrunkAdminUseCase(self.uow, scope, clock=lambda: NOW).update_trunk(
            trunk["trunk_id"], {"admin_status": "enabled"}, 1, "integration"
        )
        selected = self.uow.routing.select_route_for_reservation(
            task, self.uow.contacts.get("route_contact_1"), "+12025550101", NOW
        )
        self.assertEqual(
            (selected[0].id, selected[1]), ("cell-default", trunk["trunk_id"])
        )
        self.uow.commit()

        def reserve(index):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                reservation = uow.scheduling.reserve_dialable(
                    f"route_contact_{index}", f"route_call_{index}", f"route_origin_{index}",
                    NOW, NOW, [("a" * 64, "v1")], auto_route=True, phone="+12025550101",
                )
                if reservation.call is not None:
                    uow.commit()
                return reservation
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, (1, 2)))
        self.assertEqual(sum(result.call is not None for result in results), 1)
        self.uow.session.rollback()
        statuses = sorted(
            self.uow.contacts.get(f"route_contact_{index}").status for index in (1, 2)
        )
        self.assertEqual(statuses, ["calling", "pending"])

    def test_concurrent_reservations_respect_cell_capacity_across_trunks(self):
        from fastcall.application.trunk_admin import TrunkAdminUseCase
        from fastcall.infrastructure.tenant_orm import TenantModel
        from fastcall_core.infrastructure.routing_orm import AdapterCellModel
        scope = TenantScope("org_default", "tenant_default")
        self.uow.tenants.add_tenant(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        self.uow.session.get(AdapterCellModel, "cell-default").max_concurrent_calls = 1
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        task = task_record("cell_capacity_task", "cell_capacity_customer")
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        self.uow.tasks.add(task)
        for index in (1, 2):
            contact = contact_record(
                f"cell_contact_{index}", "cell_capacity_task", chr(ord("a") + index) * 64
            )
            contact.customer_contact_id = f"cell-customer-{index}"
            contact.import_seq = index
            self.uow.contacts.add(contact)
        for code in ("cell-route-a", "cell-route-b"):
            trunk = TrunkAdminUseCase(self.uow, scope).create_trunk({
                "code": code, "display_name": code, "provider": "test",
                "destination_prefix": "1", "max_concurrent_calls": 10,
                "calls_per_minute": 60, "host": "sip.example.com", "register": False,
            }, "integration")
            TrunkAdminUseCase(self.uow, scope).create_grant(
                trunk["trunk_id"], "tenant_default",
                {"max_concurrent_calls": 10, "calls_per_minute": 60}, "integration",
            )
            health = self.uow.session.get(
                SipTrunkHealthModel, ("cell-default", trunk["trunk_id"])
            )
            health.inventory_present = True
            health.health_state = "healthy"
            health.registration_state = "reged"
            health.observed_at = NOW
            health.apply_state = "applied"
            health.applied_config_revision = 1
            health.health_observed_config_revision = 1
            self.uow.commit()
            TrunkAdminUseCase(self.uow, scope, clock=lambda: NOW).update_trunk(
                trunk["trunk_id"], {"admin_status": "enabled"}, 1, "integration"
            )

        def reserve(index):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                reservation = uow.scheduling.reserve_dialable(
                    f"cell_contact_{index}", f"cell_call_{index}", f"cell_origin_{index}",
                    NOW, NOW, [("a" * 64, "v1")],
                    auto_route=True, phone="+12025550101",
                )
                if reservation.call is not None:
                    uow.commit()
                return reservation
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, (1, 2)))
        self.assertEqual(sum(result.call is not None for result in results), 1)
        self.uow.session.rollback()
        statuses = sorted(
            self.uow.contacts.get(f"cell_contact_{index}").status for index in (1, 2)
        )
        self.assertEqual(statuses, ["calling", "pending"])

    def test_mysql_registration_fences_stale_apply_and_heartbeat(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from fastcall_adapter.application.cells import CellRegistrationError
        from fastcall_adapter.application.trunk_provisioning import TrunkProvisioner
        from fastcall.application.trunk_admin import TrunkAdminUseCase

        scope = TenantScope("org_default", "tenant_default")
        trunk = TrunkAdminUseCase(self.uow, scope).create_trunk({
            "code": "fenced-apply", "display_name": "Fenced apply", "provider": "test",
            "destination_prefix": "1", "max_concurrent_calls": 10,
            "calls_per_minute": 60, "host": "sip.example.com", "register": False,
        }, "integration")
        registration = SimpleNamespace(
            cell_id="cell-default", freeswitch_instance_id="fs-test", registration_epoch=1,
            adapter_boot_id="test-boot", assert_current=AsyncMock(),
        )
        provisioner = TrunkProvisioner(
            lambda: SqlAlchemyAdapterUnitOfWork(self.sessions()), None, None, "unused",
            cell_registration=registration,
        )
        replacement = SqlAlchemyAdapterUnitOfWork(self.sessions())
        self.assertEqual(replacement.cells.register(
            "cell-default", "http://adapter:8767", 50, "replacement-boot", "fs-test"
        ), 2)
        replacement.commit()
        replacement.close()

        with self.assertRaises(CellRegistrationError):
            asyncio.run(provisioner._record(
                self.uow.session.get(SipTrunkModel, trunk["trunk_id"]),
                applied=True, error_code=None,
            ))
        stale = SqlAlchemyAdapterUnitOfWork(self.sessions())
        self.assertFalse(stale.cells.heartbeat(
            "cell-default", "test-boot", 1, "fs-test"
        ))
        stale.close()
        health = self.uow.session.get(
            SipTrunkHealthModel, ("cell-default", trunk["trunk_id"])
        )
        self.uow.session.expire(health)
        self.assertEqual(health.registration_epoch, 2)
        self.assertEqual(health.apply_state, "pending")

    def test_concurrent_reservations_respect_shared_app_capacity(self):
        from fastcall.application.trunk_admin import TrunkAdminUseCase
        from fastcall.infrastructure.tenant_orm import TenantModel

        scope = TenantScope("org_default", "tenant_default")
        self.uow.tenants.add_tenant(TenantModel(
            id="tenant_default", organization_id="org_default", code="default",
            name="Default", status="active", created_at=NOW, updated_at=NOW,
        ))
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        self.apps.update_quota(self.app["app_id"], 1, 600, 1, "integration")
        for index in (1, 2):
            task = task_record(f"app_task_{index}", f"app_customer_{index}")
            task.robot_app_id = self.app["app_id"]
            task.robot_version_id = published["robot_app_version_id"]
            task.config_hash = published["config_hash"]
            self.uow.tasks.add(task)
            contact = contact_record(
                f"app_contact_{index}", f"app_task_{index}", chr(ord("a") + index) * 64
            )
            contact.customer_contact_id = f"customer-{index}"
            contact.import_seq = index
            self.uow.contacts.add(contact)
        trunk = TrunkAdminUseCase(self.uow, scope).create_trunk({
            "code": "app-quota-mysql", "display_name": "App quota", "provider": "test",
            "destination_prefix": "1", "max_concurrent_calls": 10, "calls_per_minute": 600,
            "host": "sip.example.com", "register": False,
        }, "integration")
        TrunkAdminUseCase(self.uow, scope).create_grant(
            trunk["trunk_id"], "tenant_default",
            {"max_concurrent_calls": 10, "calls_per_minute": 600}, "integration",
        )
        health = self.uow.session.get(
            SipTrunkHealthModel, ("cell-default", trunk["trunk_id"])
        )
        health.inventory_present = True
        health.health_state = "healthy"
        health.registration_state = "reged"
        health.observed_at = NOW
        health.apply_state = "applied"
        health.applied_config_revision = 1
        health.health_observed_config_revision = 1
        from fastcall_core.infrastructure.orm import RobotAppModel
        self.uow.session.get(RobotAppModel, self.app["app_id"]).next_dial_at = None
        self.uow.commit()
        TrunkAdminUseCase(self.uow, scope, clock=lambda: NOW).update_trunk(
            trunk["trunk_id"], {"admin_status": "enabled"}, 1, "integration"
        )

        def reserve(index):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                reservation = uow.scheduling.reserve_dialable(
                    f"app_contact_{index}", f"app_call_{index}", f"app_origin_{index}",
                    NOW, NOW, [("a" * 64, "v1")],
                    auto_route=True, phone="+12025550101",
                )
                if reservation.call is not None:
                    uow.commit()
                return reservation
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, (1, 2)))
        self.assertEqual(sum(result.call is not None for result in results), 1)
        self.assertIn("app_backpressure", {result.reason for result in results})
        self.uow.session.rollback()
        self.assertEqual(self.uow.calls.count_active_by_app(self.app["app_id"]), 1)

    def test_app_only_upgrade_preserves_legacy_task_and_creates_app_task(self):
        from fastcall.infrastructure.database import Database
        from fastcall_adapter.infrastructure.database import Database as AdapterDatabase

        self.apps.update_quota(self.app["app_id"], 10, 60, 1, "integration")
        tasks = OutboundTasksUseCase(self.uow, None, None)
        legacy = tasks.create("mysql-legacy-task", {
            "name": "Legacy", "robot_code": "example-standard-en",
            "timezone": "UTC", "default_country_code": "1",
            "max_concurrent_calls": 2, "calls_per_minute": 30,
            "retry_policy": {"max_retries": 0, "retry_intervals_sec": [], "retry_on": []},
        })
        with self.engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE outbound_task DROP CHECK ck_outbound_task_quota"
            ))
            connection.execute(text(
                "ALTER TABLE outbound_task DROP COLUMN quota_mode"
            ))
            connection.execute(text(
                "ALTER TABLE outbound_task MODIFY max_concurrent_calls INT NOT NULL, "
                "MODIFY calls_per_minute INT NOT NULL"
            ))
        self._execute_sql_file("deploy/mysql/fastcall_app_only_quota_upgrade.sql")
        Database(self.engine, self.sessions).verify()
        AdapterDatabase(self.engine, self.sessions).verify()
        self.uow.session.rollback()
        self.uow.session.expire_all()
        legacy_model = self.uow.session.get(OutboundTaskModel, legacy["task_id"])
        self.assertEqual(legacy_model.quota_mode, "task")
        self.assertEqual(legacy_model.max_concurrent_calls, 2)
        app_task = tasks.create("mysql-app-task", {
            "name": "App only", "robot_code": "example-standard-en",
            "timezone": "UTC", "default_country_code": "1", "quota_mode": "app",
            "retry_policy": {"max_retries": 0, "retry_intervals_sec": [], "retry_on": []},
        })
        self.assertEqual(app_task["quota_mode"], "app")
        self.assertIsNone(app_task["max_concurrent_calls"])
        self.assertEqual(app_task["effective_quota"]["max_concurrent_calls"], 10)
        with self.assertRaises(DatabaseError):
            self.uow.session.execute(
                text("UPDATE outbound_task SET max_concurrent_calls = 1 WHERE id = :task_id"),
                {"task_id": app_task["task_id"]},
            )
            self.uow.session.commit()
        self.uow.session.rollback()
        with self.engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE outbound_task DROP CHECK ck_outbound_task_quota"
            ))
        with self.assertRaisesRegex(RuntimeError, "missing checks"):
            Database(self.engine, self.sessions).verify()
        with self.assertRaisesRegex(RuntimeError, "missing checks"):
            AdapterDatabase(self.engine, self.sessions).verify()

    def test_app_task_creation_and_quota_disable_are_serialized(self):
        from threading import Barrier

        for index in (1, 2):
            code = f"quota-race-{index}"
            config = valid_config()
            config["app"] = {"code": code, "name": f"Quota race {index}"}
            setup = SqlAlchemyUnitOfWork(self.sessions())
            apps = RobotAppsUseCase(setup)
            app = apps.create(code, config["app"]["name"], config, "integration")
            apps.update_quota(app["app_id"], 10, 60, 1, "integration")
            setup.close()
            barrier = Barrier(2)

            def create_task():
                uow = SqlAlchemyUnitOfWork(self.sessions())
                try:
                    barrier.wait()
                    return OutboundTasksUseCase(uow, None, None).create(
                        f"quota-race-task-{index}", {
                            "name": "Race", "robot_code": code,
                            "timezone": "UTC", "default_country_code": "1",
                            "quota_mode": "app", "retry_policy": {
                                "max_retries": 0, "retry_intervals_sec": [], "retry_on": [],
                            },
                        }
                    )
                except RobotConfigError as error:
                    uow.rollback()
                    return error.code
                finally:
                    uow.close()

            def disable_quota():
                uow = SqlAlchemyUnitOfWork(self.sessions())
                try:
                    barrier.wait()
                    return RobotAppsUseCase(uow).update_quota(
                        app["app_id"], None, None, 2, "integration"
                    )
                except RobotConfigError as error:
                    uow.rollback()
                    return error.code
                finally:
                    uow.close()

            with ThreadPoolExecutor(max_workers=2) as executor:
                create_future = executor.submit(create_task)
                disable_future = executor.submit(disable_quota)
                created = create_future.result()
                disabled = disable_future.result()
            verify = SqlAlchemyUnitOfWork(self.sessions())
            try:
                has_app_task = verify.tasks.has_nonterminal_app_mode_tasks(app["app_id"])
                current = verify.apps.get(app["app_id"], "tenant_default")
                if isinstance(created, dict):
                    self.assertEqual(disabled, "APP_QUOTA_IN_USE")
                    self.assertTrue(has_app_task)
                    self.assertEqual(current.max_concurrent_calls, 10)
                else:
                    self.assertEqual(created, "APP_QUOTA_REQUIRED")
                    self.assertIsInstance(disabled, dict)
                    self.assertFalse(has_app_task)
                    self.assertIsNone(current.max_concurrent_calls)
            finally:
                verify.close()

    def test_concurrent_grants_cannot_overallocate_trunk(self):
        from fastcall.application.trunk_admin import TrunkAdminUseCase
        from fastcall_core.domain.tenancy import TenantScope
        from fastcall.infrastructure.tenant_orm import TenantModel
        scope = TenantScope("org_default", "tenant_default")
        now = NOW
        for tenant_id in ("tenant-a", "tenant-b"):
            self.uow.tenants.add_tenant(TenantModel(
                id=tenant_id, organization_id="org_default", code=tenant_id,
                name=tenant_id, status="active", created_at=now, updated_at=now,
            ))
        trunk = TrunkAdminUseCase(self.uow, scope).create_trunk({
            "code": "mysql-trunk", "display_name": "MySQL Trunk", "provider": "test",
            "destination_prefix": "1", "max_concurrent_calls": 10, "calls_per_minute": 100,
            "host": "sip.example.com", "register": False,
        }, "integration")

        def create_grant(tenant_id):
            uow = SqlAlchemyUnitOfWork(self.sessions())
            try:
                return TrunkAdminUseCase(uow, scope).create_grant(
                    trunk["trunk_id"], tenant_id,
                    {"max_concurrent_calls": 7, "calls_per_minute": 70}, "integration",
                )
            finally:
                uow.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(create_grant, tenant_id) for tenant_id in ("tenant-a", "tenant-b")]
            successes = []
            failures = []
            for future in futures:
                try:
                    successes.append(future.result())
                except Exception as error:
                    failures.append(error)
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.uow.session.rollback()
        concurrent, cpm = self.uow.routing.grant_capacity_sum(trunk["trunk_id"])
        self.assertEqual((concurrent, cpm), (7, 70))

    def test_agent_upgrade_and_reliable_call_backfill(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        task = task_record()
        task.robot_app_id = self.app["app_id"]
        task.robot_version_id = published["robot_app_version_id"]
        task.config_hash = published["config_hash"]
        self.uow.tasks.add(task)
        self.uow.contacts.add(contact_record())
        self.uow.calls.reserve("contact_1", "call_1", "origin_1", NOW, NOW)
        self.uow.commit()
        with self.engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE call_record (
                    id BIGINT PRIMARY KEY AUTO_INCREMENT,
                    call_uuid VARCHAR(128),
                    call_source VARCHAR(32),
                    claim_generation INT,
                    robot_version_id VARCHAR(128),
                    task_start_time BIGINT,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """))
            connection.execute(text("""
                INSERT INTO call_record
                    (call_uuid, call_source, claim_generation, robot_version_id)
                VALUES
                    ('call_1', 'fastcall_outbound', 1, :version_id),
                    ('unknown-call', 'fastcall_outbound', 1, :version_id)
            """), {"version_id": published["robot_app_version_id"]})
        self._execute_sql_file("deploy/mysql/agent_tenant_upgrade.sql")
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO call_record
                    (call_uuid, call_source, robot_version_id, organization_id,
                     tenant_id, robot_app_id, attribution_status)
                VALUES
                    ('call_1', 'fastcall_outbound', NULL, 'org-other',
                     'tenant-other', 'app-other', 'attributed')
            """))
        from scripts.backfill_agent_tenancy import backfill_agent_tenancy
        dry_run = backfill_agent_tenancy(self.engine, self.engine, apply=False)
        self.assertEqual(dry_run["matched_records"], 1)
        applied = backfill_agent_tenancy(self.engine, self.engine, apply=True)
        self.assertEqual(applied["matched_records"], 1)
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT call_uuid, organization_id, tenant_id, robot_app_id, attribution_status
                FROM call_record ORDER BY id
            """)).all()
            self.assertEqual(
                tuple(rows[0]),
                ("call_1", "org_default", "tenant_default", self.app["app_id"], "attributed"),
            )
            self.assertEqual(rows[1].attribution_status, "legacy_unassigned")
            self.assertEqual(
                tuple(rows[2]),
                ("call_1", "org-other", "tenant-other", "app-other", "attributed"),
            )
        with self.engine.begin() as connection:
            with self.assertRaises(DatabaseError):
                connection.execute(text("""
                    INSERT INTO call_record (call_uuid, call_source, attribution_status)
                    VALUES ('invalid-attribution', 'fastcall_outbound', 'attributed')
                """))

    def test_explicit_upgrade_converts_existing_pre_tenant_rows(self):
        with self.engine.begin() as connection:
            for statement in (
                "DROP TABLE sip_trunk_health",
                "DROP TABLE tenant_trunk_grant",
                "DROP TABLE sip_trunk_secret",
                "DROP TABLE sip_trunk",
                "ALTER TABLE adapter_cell DROP COLUMN lifecycle_drain_epoch, DROP COLUMN lifecycle_drain_boot_id",
                "DROP TABLE api_credential",
                "DROP TABLE webhook_credential",
                "DROP TABLE tenant_membership",
                "DROP TABLE organization_membership",
                "DROP TABLE tenant",
                "DROP TABLE organization",
                """ALTER TABLE robot_app
                   DROP INDEX uq_robot_app_tenant_code, ADD UNIQUE KEY app_code (app_code),
                   DROP COLUMN tenant_id, DROP COLUMN organization_id""",
                """ALTER TABLE outbound_task
                   DROP INDEX ix_task_tenant_status, DROP INDEX uq_task_tenant_customer_id,
                   ADD UNIQUE KEY customer_task_id (customer_task_id),
                   DROP COLUMN tenant_id, DROP COLUMN organization_id""",
                """ALTER TABLE task_contact
                   DROP COLUMN pending_failover_from_call_id,
                   DROP COLUMN tenant_id, DROP COLUMN organization_id""",
                """ALTER TABLE outbound_call
                   DROP INDEX uq_call_failover_parent, DROP INDEX ix_call_tenant_trunk_status,
                   DROP INDEX ix_call_trunk_status, DROP INDEX ix_call_tenant_status,
                   DROP CHECK ck_call_route_attempt,
                   DROP COLUMN raw_sip_status, DROP COLUMN failover_reason,
                   DROP COLUMN route_attempt_no, DROP COLUMN failover_from_call_id,
                   DROP COLUMN trunk_id, DROP COLUMN tenant_id, DROP COLUMN organization_id""",
                "ALTER TABLE call_blacklist DROP COLUMN tenant_id, DROP COLUMN organization_id",
                "ALTER TABLE webhook_delivery DROP COLUMN tenant_id, DROP COLUMN organization_id",
            ):
                connection.execute(text(statement))
        self.uow.session.expire_all()
        self._execute_sql_file("deploy/mysql/fastcall_tenant_upgrade.sql")
        self._execute_sql_file("deploy/mysql/fastcall_provider_upgrade.sql")
        self._execute_sql_file("deploy/mysql/adapter_cell_trunk_upgrade.sql")
        self._execute_sql_file("deploy/mysql/adapter_cell_lifecycle_upgrade.sql")
        from fastcall.infrastructure.database import Database
        Database(self.engine, self.sessions).verify()
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT organization_id, tenant_id FROM robot_app WHERE id = :app_id
            """), {"app_id": self.app["app_id"]}).one()
            self.assertEqual(tuple(row), ("org_default", "tenant_default"))

    def test_legacy_inserts_receive_default_ownership_through_webhook(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        published = PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO robot_app
                    (id, app_code, name, enabled, draft_json, draft_revision, created_at, updated_at)
                VALUES
                    ('legacy_app', 'legacy-app', 'Legacy', TRUE, '{}', 1, NOW(), NOW())
            """))
            connection.execute(text("""
                INSERT INTO outbound_task
                    (id, customer_task_id, name, robot_app_id, robot_version_id, config_hash,
                     status, health_status, timezone, default_country_code, calling_windows_json,
                     excluded_dates_json, max_concurrent_calls, calls_per_minute, retry_policy_json,
                     state_version, result_revision, created_at, created_by)
                VALUES
                    ('legacy_task', 'legacy-task', 'Legacy', :app_id, :version_id, :config_hash,
                     'running', 'healthy', 'UTC', '1', '[]', '[]', 1, 60,
                     :retry_policy, 1, 0, NOW(), 'legacy')
            """), {
                "app_id": self.app["app_id"],
                "version_id": published["robot_app_version_id"],
                "config_hash": published["config_hash"],
                "retry_policy": '{"max_retries":0,"retry_intervals_sec":[],"retry_on":[]}',
            })
            connection.execute(text("""
                INSERT INTO task_contact
                    (id, task_id, customer_contact_id, import_seq, phone_ciphertext, phone_last4,
                     phone_hmac, hmac_key_version, variables_ciphertext, encryption_key_version,
                     status, retry_count, result_revision, state_version, created_at, updated_at)
                VALUES
                    ('legacy_contact', 'legacy_task', 'contact-1', 1, x'00', '0101',
                     'legacy-hmac', 'v1', x'00', 'v1', 'calling', 0, 0, 2, NOW(), NOW())
            """))
            connection.execute(text("""
                INSERT INTO outbound_call
                    (id, task_id, contact_id, call_no, status, robot_version_id, config_hash,
                     origination_uuid, claim_generation, session_state, dial_phase,
                     state_version, created_at)
                VALUES
                    ('legacy_call', 'legacy_task', 'legacy_contact', 1, 'reserved', :version_id,
                     :config_hash, 'legacy-origination', 0, 'unclaimed', 'prepared', 1, NOW())
            """), {
                "version_id": published["robot_app_version_id"],
                "config_hash": published["config_hash"],
            })
            connection.execute(text("""
                INSERT INTO webhook_delivery
                    (id, event_id, aggregate_type, aggregate_id, aggregate_revision, task_id,
                     contact_id, call_id, event_type, endpoint_url, payload_json, status,
                     attempt_count, created_at)
                VALUES
                    ('legacy_webhook', 'legacy-event', 'contact', 'legacy_contact', 1, 'legacy_task',
                     'legacy_contact', 'legacy_call', 'contact.completed', 'https://example.com/hook',
                     '{}', 'pending', 0, NOW())
            """))
            for table in (
                "robot_app", "outbound_task", "task_contact", "outbound_call", "webhook_delivery"
            ):
                row = connection.execute(text(f"""
                    SELECT organization_id, tenant_id FROM {table}
                """)).first()
                self.assertEqual(row, ("org_default", "tenant_default"))

    def test_agent_transcript_scope_upgrade_backfills_only_unambiguous_history(self):
        self._execute_sql_file("deploy/mysql/agent_current_schema.sql")
        with self.engine.begin() as connection:
            connection.execute(text("""
                ALTER TABLE call_transcript
                DROP INDEX idx_call_transcript_scope,
                DROP COLUMN organization_id, DROP COLUMN tenant_id,
                DROP COLUMN claim_generation, DROP COLUMN call_source
            """))
            connection.execute(text("""
                INSERT INTO call_record (
                    id, call_uuid, call_source, claim_generation, robot_app_id,
                    organization_id, tenant_id, attribution_status
                ) VALUES
                    (1, 'history-mysql', 'fastcall_outbound', 1, 'app_1',
                     'org_default', 'tenant_default', 'attributed'),
                    (2, 'history-mysql', 'fastcall_outbound', 2, 'app_1',
                     'org_default', 'tenant_default', 'attributed')
            """))
            connection.execute(text("""
                INSERT INTO call_transcript (call_uuid, language, messages_json)
                VALUES ('history-mysql', 'zh', '[{"role":"user","content":"你好"}]')
            """))
        self._execute_sql_file("deploy/mysql/agent_transcript_scope_upgrade.sql")
        with self.engine.begin() as connection:
            row = connection.execute(text("""
                SELECT organization_id, tenant_id, claim_generation, call_source
                FROM call_transcript WHERE call_uuid = 'history-mysql'
            """)).one()
        self.assertEqual(row.organization_id, "org_default")
        self.assertEqual(row.tenant_id, "tenant_default")
        self.assertIsNone(row.claim_generation)
        self.assertEqual(row.call_source, "fastcall_outbound")

    def test_outbound_task_and_encrypted_contacts_on_mysql(self):
        report = self.apps.validate(self.app["app_id"], 1, self.validator)
        PublicationUseCase(self.uow, self.validator).publish(
            self.app["app_id"], 1, report["config_hash"], "integration"
        )
        use_case = OutboundTasksUseCase(
            self.uow, SecretCodec({"v1": b"k" * 32}, "v1"),
            PhoneHmac({"v1": b"h" * 32}, "v1"),
        )
        task = use_case.create("mysql-task", {
            "name": "MySQL", "robot_code": "example-standard-en", "timezone": "UTC",
            "default_country_code": "1", "scheduled_start_at": None,
            "scheduled_end_at": None, "calling_windows": [], "excluded_dates": [],
            "max_concurrent_calls": 2, "calls_per_minute": 30,
            "retry_policy": {"max_retries": 0, "retry_intervals_sec": [], "retry_on": []},
            "callback_url": None, "callback_secret_ref": None,
        })
        imported = use_case.import_contacts(task["task_id"], [{
            "customer_contact_id": "c1", "phone": "+12025550101",
            "variables": {"user_name": "Alice"},
        }])
        self.assertEqual(len(imported["accepted_contacts"]), 1)
        stored_task = self.uow.tasks.get(task["task_id"])
        stored_contact = self.uow.contacts.get_by_customer_id(task["task_id"], "c1")
        self.assertEqual((stored_task.organization_id, stored_task.tenant_id), ("org_default", "tenant_default"))
        self.assertEqual((stored_contact.organization_id, stored_contact.tenant_id), ("org_default", "tenant_default"))
        started = use_case.start(task["task_id"], 1)
        self.assertEqual(started["status"], "running")
        paused = use_case.pause(task["task_id"], started["state_version"])
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(use_case.resume(task["task_id"], paused["state_version"])["status"], "running")


if __name__ == "__main__":
    unittest.main()
