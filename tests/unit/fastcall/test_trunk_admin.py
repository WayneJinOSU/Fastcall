import datetime
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.api.console.auth import hash_password
from fastcall.application.console_users import seed_console_owner
from fastcall.application.tenancy import seed_default_tenancy
from fastcall.infrastructure.routing_repository import SqlAlchemyRoutingRepository
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.main import create_app
from fastcall.settings import Settings
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import DEFAULT_TENANT_ID
from fastcall_core.infrastructure.orm import Base, RobotConfigAuditLogModel
from fastcall_core.infrastructure.routing_orm import AdapterCellModel, SipTrunkHealthModel


class TrunkAdminTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "management-token", "resolve-token", "admin",
            hash_password("correct-password"), "x" * 48,
            tenant_rbac_enabled=True, tenant_creation_mode="test",
        )
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.app = create_app(
            settings=self.settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
            secret_codec=self.codec,
            phone_hmac=PhoneHmac({"v1": b"h" * 32}, "v1"),
        )
        uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(self.settings, uow)
        seed_default_tenancy(uow, synchronize_legacy_roles=False, bootstrap_owner_id="admin")
        now = utcnow()
        uow.session.add(AdapterCellModel(
            id="cell-default", dispatch_url="http://adapter:8767", admin_status="enabled",
            max_concurrent_calls=50, adapter_boot_id="boot-a", registration_epoch=1,
            freeswitch_instance_id="fs-a", last_heartbeat_at=now,
            created_at=now, updated_at=now,
        ))
        uow.commit()
        uow.close()
        self.client = TestClient(self.app)
        login = self.client.post("/console/api/v1/login", json={
            "email": "admin", "password": "correct-password",
        })
        self.headers = {"X-CSRF-Token": login.json()["csrf_token"]}

    def tearDown(self):
        self.engine.dispose()

    def payload(self, **overrides):
        data = {
            "code": "voip12", "display_name": "12VoIP", "provider": "12voip",
            "destination_prefix": "86", "max_concurrent_calls": 2,
            "calls_per_minute": 30, "host": "sip.12voip.com",
            "sip_username": "account-a", "password": "secret-a",
            "outbound_plus_replacement": "00",
        }
        data.update(overrides)
        return data

    def create(self, **overrides):
        return self.client.post(
            "/console/api/v1/trunks", json=self.payload(**overrides), headers=self.headers
        )

    def mark_ready(self, trunk_id, revision=1):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        health_rows = uow.session.execute(
            select(SipTrunkHealthModel).where(SipTrunkHealthModel.trunk_id == trunk_id)
        ).scalars().all()
        for health in health_rows:
            health.apply_state = "applied"
            health.applied_config_revision = revision
            health.health_observed_config_revision = revision
            health.inventory_present = True
            health.health_state = "healthy"
            health.observed_at = utcnow()
        uow.commit()
        uow.close()

    def test_create_without_registered_cell_defers_health_materialization(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.delete(uow.session.get(AdapterCellModel, "cell-default"))
        uow.commit()
        uow.close()
        response = self.create(register=False, sip_username="", password=None)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["health_state"], "unknown")
        uow = SqlAlchemyUnitOfWork(self.sessions())
        self.assertEqual(uow.session.query(SipTrunkHealthModel).count(), 0)
        uow.close()

    def test_registering_trunk_requires_credentials(self):
        response = self.create(sip_username="", password=None)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["error"]["code"], "TRUNK_CREDENTIALS_REQUIRED")

    def test_ip_auth_trunk_needs_no_credentials(self):
        response = self.create(register=False, sip_username="", password=None)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertFalse(response.json()["password_configured"])
        self.assertIsNone(response.json()["outbound_proxy"])
        self.assertIsNone(response.json()["auth_realm"])
        self.assertIsNone(response.json()["from_domain"])

    def test_password_is_encrypted_with_aad_and_never_returned(self):
        response = self.create()
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("secret-a", response.text)
        self.assertNotIn("password", response.json())
        self.assertTrue(response.json()["password_configured"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        secret = uow.routing.get_secret(response.json()["trunk_id"])
        self.assertEqual(
            self.codec.decrypt(
                secret.password_ciphertext, "v1",
                aad=f"sip_trunk_secret:{secret.trunk_id}:password",
            ),
            "secret-a",
        )
        with self.assertRaises(RobotConfigError):
            self.codec.decrypt(secret.password_ciphertext, "v1", aad="wrong-aad")
        uow.close()

    def test_optional_gateway_route_can_be_updated_and_cleared(self):
        trunk = self.create(
            outbound_proxy="77.72.169.129", auth_realm="sip.12voip.com",
            from_domain="sip.12voip.com",
        ).json()
        self.assertEqual(trunk["outbound_proxy"], "77.72.169.129")
        self.assertEqual(trunk["auth_realm"], "sip.12voip.com")
        self.assertEqual(trunk["from_domain"], "sip.12voip.com")

        updated = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "outbound_proxy": "", "auth_realm": "  ", "from_domain": None,
            "expected_state_version": 1,
        }, headers=self.headers)

        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertIsNone(updated.json()["outbound_proxy"])
        self.assertIsNone(updated.json()["auth_realm"])
        self.assertEqual(updated.json()["from_domain"], "sip.12voip.com")
        self.assertEqual(updated.json()["config_revision"], 2)
        self.assertEqual(updated.json()["apply_state"], "pending")

    def test_each_optional_gateway_field_bumps_revision_and_can_be_cleared(self):
        for field, value in (
            ("outbound_proxy", "77.72.169.129"),
            ("auth_realm", "sip.12voip.com"),
            ("from_domain", "sip.12voip.com"),
        ):
            with self.subTest(field=field):
                trunk = self.create(code=f"route-{field.replace('_', '-')}").json()
                updated = self.client.put(
                    f"/console/api/v1/trunks/{trunk['trunk_id']}",
                    json={field: value, "expected_state_version": 1}, headers=self.headers,
                )
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(updated.json()[field], value)
                self.assertEqual(updated.json()["config_revision"], 2)
                self.assertEqual(updated.json()["apply_state"], "pending")

                cleared = self.client.put(
                    f"/console/api/v1/trunks/{trunk['trunk_id']}",
                    json={field: "", "expected_state_version": 2}, headers=self.headers,
                )
                self.assertEqual(cleared.status_code, 200, cleared.text)
                self.assertIsNone(cleared.json()[field])
                self.assertEqual(cleared.json()["config_revision"], 3)
                self.assertEqual(cleared.json()["apply_state"], "pending")

    def test_gateway_edit_bumps_config_revision_but_status_change_does_not(self):
        trunk = self.create().json()
        updated = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "host": "sip2.12voip.com", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["config_revision"], 2)
        self.assertEqual(updated.json()["apply_state"], "pending")
        self.mark_ready(trunk["trunk_id"], revision=2)
        enabled = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 2,
        }, headers=self.headers)
        self.assertEqual(enabled.status_code, 200, enabled.text)
        self.assertEqual(enabled.json()["config_revision"], 2)

    def test_enable_requires_applied_and_observed_config(self):
        trunk = self.create().json()
        premature = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(premature.status_code, 400, premature.text)
        self.assertEqual(premature.json()["error"]["code"], "TRUNK_NOT_READY")
        self.mark_ready(trunk["trunk_id"])
        enabled = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(enabled.status_code, 200, enabled.text)

    def test_password_reset_keeps_username_and_reencrypts(self):
        trunk = self.create().json()
        updated = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "password": "secret-b", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertNotIn("secret-b", updated.text)
        self.assertEqual(updated.json()["config_revision"], 2)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        secret = uow.routing.get_secret(trunk["trunk_id"])
        self.assertEqual(
            self.codec.decrypt(
                secret.password_ciphertext, "v1",
                aad=f"sip_trunk_secret:{secret.trunk_id}:password",
            ),
            "secret-b",
        )
        uow.close()

    def test_trunk_and_grant_changes_are_audited(self):
        trunk = self.create().json()
        self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "host": "sip2.12voip.com", "expected_state_version": 1,
        }, headers=self.headers)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        actions = uow.session.execute(
            select(RobotConfigAuditLogModel.action).where(
                RobotConfigAuditLogModel.object_id == trunk["trunk_id"]
            )
        ).scalars().all()
        uow.close()
        self.assertIn("trunk.create", actions)
        self.assertIn("trunk.update", actions)

    def test_code_is_generated_when_blank(self):
        response = self.create(code=None)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertRegex(response.json()["code"], r"^trunk-[0-9a-f]{12}$")

    def test_trunk_browse_filters_before_pagination_and_aggregates_disabled_grants(self):
        trunks = {}
        for code in ("a", "b", "c"):
            response = self.create(
                code=code, display_name=f"Trunk {code.upper()}", host=f"sip.{code}.example.com",
                register=False, sip_username="", password=None,
            )
            self.assertEqual(response.status_code, 201, response.text)
            trunks[code] = response.json()
        self.mark_ready(trunks["a"]["trunk_id"])
        enabled = self.client.put(f"/console/api/v1/trunks/{trunks['a']['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(enabled.status_code, 200, enabled.text)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        health_rows = uow.session.execute(
            select(SipTrunkHealthModel).where(
                SipTrunkHealthModel.trunk_id == trunks["b"]["trunk_id"]
            )
        ).scalars().all()
        for health in health_rows:
            health.health_state = "unhealthy"
        uow.commit()
        uow.close()
        grant = self.client.post(f"/console/api/v1/trunks/{trunks['a']['trunk_id']}/grants", json={
            "tenant_id": DEFAULT_TENANT_ID, "max_concurrent_calls": 1, "calls_per_minute": 5,
        }, headers=self.headers)
        self.assertEqual(grant.status_code, 201, grant.text)
        disabled_grant = self.client.put(f"/console/api/v1/grants/{grant.json()['grant_id']}", json={
            "status": "disabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(disabled_grant.status_code, 200, disabled_grant.text)

        legacy = self.client.get("/console/api/v1/trunks").json()
        self.assertEqual(len(legacy["items"]), 3)
        self.assertNotIn("allocated_concurrent_calls", legacy["items"][0])
        first = self.client.get("/console/api/v1/trunks?limit=2").json()
        self.assertEqual([item["code"] for item in first["items"]], ["a", "b"])
        self.assertEqual(first["total"], 3)
        self.assertEqual(first["items"][0]["allocated_concurrent_calls"], 1)
        self.assertEqual(first["items"][0]["allocated_calls_per_minute"], 5)
        second = self.client.get(f"/console/api/v1/trunks?limit=2&cursor={first['next_cursor']}").json()
        self.assertEqual([item["code"] for item in second["items"]], ["c"])
        healthy = self.client.get("/console/api/v1/trunks?health_state=healthy&limit=20").json()
        self.assertEqual([item["code"] for item in healthy["items"]], ["a"])
        disabled = self.client.get("/console/api/v1/trunks?admin_status=disabled&limit=20").json()
        self.assertEqual([item["code"] for item in disabled["items"]], ["b", "c"])
        searched = self.client.get("/console/api/v1/trunks?search=sip.b.example.com&limit=20").json()
        self.assertEqual([item["code"] for item in searched["items"]], ["b"])
        self.assertEqual(self.client.get("/console/api/v1/trunks?admin_status=&limit=20").status_code, 400)
        self.assertEqual(self.client.get("/console/api/v1/trunks?health_state=&limit=20").status_code, 400)

    def test_config_change_cannot_be_enabled_in_the_same_request(self):
        trunk = self.create().json()
        response = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "host": "sip2.12voip.com", "admin_status": "enabled",
            "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(
            response.json()["error"]["code"], "TRUNK_CONFIG_CONVERGENCE_REQUIRED"
        )
        current = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(current["admin_status"], "disabled")
        self.assertEqual(current["config_revision"], 1)

    def test_stale_cell_failure_does_not_pollute_current_projection(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        stale_time = utcnow() - datetime.timedelta(seconds=31)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.add(AdapterCellModel(
            id="cell-old", dispatch_url="http://cell-old:8767", admin_status="enabled",
            max_concurrent_calls=10, adapter_boot_id="boot-old", registration_epoch=2,
            freeswitch_instance_id="fs-old", last_heartbeat_at=stale_time,
            created_at=stale_time, updated_at=stale_time,
        ))
        uow.session.add(SipTrunkHealthModel(
            cell_id="cell-old", trunk_id=trunk["trunk_id"],
            freeswitch_instance_id="fs-old", registration_epoch=2,
            inventory_present=True, health_state="unhealthy", registration_state="failed",
            observed_at=stale_time, last_success_at=None, last_failure_at=stale_time,
            consecutive_failures=1, consecutive_successes=0, last_error_code="OLD",
            unhealthy_reason="apply", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
            apply_state="failed", applied_config_revision=None,
            health_observed_config_revision=None, apply_error="OLD_CONFIG",
            apply_failed_at=stale_time,
        ))
        uow.commit()
        uow.close()

        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["apply_state"], "applied")
        self.assertEqual(item["applied_config_revision"], 1)
        self.assertIsNone(item["apply_error"])
        self.assertEqual(item["health_state"], "healthy")

        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.get(AdapterCellModel, "cell-default").last_heartbeat_at = stale_time
        uow.commit()
        uow.close()
        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["apply_state"], "pending")
        self.assertEqual(item["health_state"], "unknown")
        self.assertIsNone(item["applied_config_revision"])

    def test_current_cell_without_health_row_is_pending_without_blocking_ready_path(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        now = utcnow()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.add(AdapterCellModel(
            id="cell-new", dispatch_url="http://cell-new:8767", admin_status="enabled",
            max_concurrent_calls=10, adapter_boot_id="boot-new", registration_epoch=1,
            freeswitch_instance_id="fs-new", last_heartbeat_at=now,
            created_at=now, updated_at=now,
        ))
        uow.commit()
        uow.close()

        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["apply_state"], "pending")
        self.assertEqual(item["health_state"], "healthy")
        enabled = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(enabled.status_code, 200, enabled.text)

    def test_current_failed_cell_is_visible_even_with_stale_observation(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        health = uow.session.get(
            SipTrunkHealthModel, ("cell-default", trunk["trunk_id"])
        )
        health.apply_state = "failed"
        health.applied_config_revision = None
        health.apply_error = "RENDER_FAILED"
        health.apply_failed_at = utcnow()
        health.observed_at = utcnow() - datetime.timedelta(seconds=31)
        uow.commit()
        uow.close()

        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["apply_state"], "failed")
        self.assertEqual(item["apply_error"], "RENDER_FAILED")
        self.assertEqual(item["health_state"], "unknown")
        self.assertIsNone(item["health_observed_config_revision"])

    def test_draining_cell_is_not_a_current_or_ready_target(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.get(AdapterCellModel, "cell-default").lifecycle_drain_epoch = 1
        uow.commit()
        uow.close()

        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["apply_state"], "pending")
        self.assertEqual(item["health_state"], "unknown")
        enabled = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(enabled.status_code, 400, enabled.text)
        self.assertEqual(enabled.json()["error"]["code"], "TRUNK_NOT_READY")

    def test_health_filter_and_enable_reject_invalid_dispatch_url(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.get(AdapterCellModel, "cell-default").dispatch_url = "not-a-url"
        uow.commit()
        uow.close()

        filtered = self.client.get("/console/api/v1/trunks?health_state=healthy").json()
        self.assertEqual(filtered["total"], 0)
        self.assertEqual(filtered["items"], [])
        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["health_state"], "unknown")
        enabled = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(enabled.status_code, 400, enabled.text)

    def test_projection_uses_configured_cell_stale_threshold(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        cell = uow.session.get(AdapterCellModel, "cell-default")
        cell.last_heartbeat_at = utcnow() - datetime.timedelta(seconds=10)
        uow.commit()
        try:
            repository = SqlAlchemyRoutingRepository(uow.session, cell_stale_seconds=5)
            trunk_model = uow.routing.get_trunk(trunk["trunk_id"])
            projection = repository.get_health(trunk["trunk_id"])
            self.assertEqual(projection.apply_state, "pending")
            self.assertFalse(repository.has_ready_health(trunk_model, utcnow()))
        finally:
            uow.close()

    def test_health_projection_does_not_hide_pending_cell(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.add(AdapterCellModel(
            id="cell-b", dispatch_url="http://cell-b:8767", admin_status="enabled",
            max_concurrent_calls=10, adapter_boot_id="boot-b", registration_epoch=2,
            freeswitch_instance_id="fs-b", last_heartbeat_at=utcnow(),
            created_at=utcnow(), updated_at=utcnow(),
        ))
        uow.session.add(SipTrunkHealthModel(
            cell_id="cell-b", trunk_id=trunk["trunk_id"],
            freeswitch_instance_id="fs-b", registration_epoch=2,
            inventory_present=True, health_state="healthy", registration_state="reged",
            observed_at=utcnow(), last_success_at=utcnow(), last_failure_at=None,
            consecutive_failures=0, consecutive_successes=1, last_error_code=None,
            unhealthy_reason="none", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
            apply_state="applied", applied_config_revision=1,
            health_observed_config_revision=1,
        ))
        uow.commit()
        uow.close()

        response = self.client.get("/console/api/v1/trunks?health_state=healthy")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 1)
        item = response.json()["items"][0]
        self.assertEqual(item["health_state"], "healthy")
        self.assertEqual(item["apply_state"], "pending")

    def test_disabled_cell_health_cannot_enable_trunk_or_project_availability(self):
        trunk = self.create(register=False, sip_username="", password=None).json()
        self.mark_ready(trunk["trunk_id"])
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.session.get(AdapterCellModel, "cell-default").admin_status = "disabled"
        uow.commit()
        uow.close()

        response = self.client.put(f"/console/api/v1/trunks/{trunk['trunk_id']}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=self.headers)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["error"]["code"], "TRUNK_NOT_READY")
        item = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(item["health_state"], "unknown")
        self.assertEqual(item["apply_state"], "pending")

    def test_update_rejects_invalid_optional_gateway_fields(self):
        trunk = self.create().json()
        for field, value in (
            ("outbound_proxy", "https://sip.12voip.com"),
            ("outbound_proxy", "sip.12voip.com:65536"),
            ("auth_realm", "sip.12voip.com:5060"),
            ("from_domain", "sip.12voip.com/path"),
        ):
            with self.subTest(field=field, value=value):
                response = self.client.put(
                    f"/console/api/v1/trunks/{trunk['trunk_id']}",
                    json={field: value, "expected_state_version": 1}, headers=self.headers,
                )
                self.assertEqual(response.status_code, 400, response.text)
        current = self.client.get("/console/api/v1/trunks").json()["items"][0]
        self.assertEqual(current["config_revision"], 1)
        self.assertEqual(current["state_version"], 1)

    def test_unsafe_identity_and_host_are_rejected(self):
        self.assertEqual(self.create(host="sip.12voip.com:5060").status_code, 400)
        self.assertEqual(self.create(sip_username="bad user").status_code, 400)
        self.assertEqual(self.create(code="BadCode").status_code, 400)
        self.assertEqual(self.create(outbound_plus_replacement="0a").status_code, 400)
        self.assertEqual(self.create(outbound_proxy="https://sip.12voip.com").status_code, 400)
        self.assertEqual(self.create(outbound_proxy="user@sip.12voip.com").status_code, 400)
        self.assertEqual(self.create(outbound_proxy="sip.12voip.com:0").status_code, 400)
        self.assertEqual(self.create(outbound_proxy="sip.12voip.com:65536").status_code, 400)
        self.assertEqual(self.create(auth_realm="sip.12voip.com:5060").status_code, 400)
        self.assertEqual(self.create(from_domain="sip.12voip.com/path").status_code, 400)


if __name__ == "__main__":
    unittest.main()
