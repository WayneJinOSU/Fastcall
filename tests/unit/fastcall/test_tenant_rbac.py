import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall.api.console.auth import create_session_token, hash_password
from fastcall.application.console_users import seed_console_owner
from fastcall.application.credentials import hash_token
from fastcall.application.tenancy import seed_default_tenancy
from fastcall.infrastructure.tenant_orm import (
    ApiCredentialModel, TenantMembershipModel, TenantModel,
)
from fastcall.infrastructure.unit_of_work import SqlAlchemyUnitOfWork
from fastcall.infrastructure.security import PhoneHmac, SecretCodec
from fastcall.main import create_app
from fastcall.settings import Settings
from fastcall_core.application.dto import utcnow
from fastcall_core.domain.tenancy import DEFAULT_ORGANIZATION_ID, DEFAULT_TENANT_ID
from fastcall_core.infrastructure.orm import Base, ConsoleUserModel, RobotConfigAuditLogModel
from fastcall_core.infrastructure.routing_orm import AdapterCellModel, SipTrunkHealthModel


class TenantSessionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = Settings(
            "test", "mysql+pymysql://unused:unused@localhost/unused",
            "test-tenant-token", "resolve-token", "admin",
            hash_password("correct-password"), "x" * 48,
            tenant_rbac_enabled=True,
            openapi_token="test-tenant-token",
            tenant_creation_mode="test",
        )
        self.app = create_app(
            settings=self.settings,
            uow_factory=lambda: SqlAlchemyUnitOfWork(self.sessions()),
            validate_startup=False,
            secret_codec=SecretCodec({"v1": b"k" * 32}, "v1"),
            phone_hmac=PhoneHmac({"v1": b"h" * 32}, "v1"),
        )
        uow = SqlAlchemyUnitOfWork(self.sessions())
        seed_console_owner(self.settings, uow)
        seed_default_tenancy(
            uow, synchronize_legacy_roles=False, bootstrap_owner_id="admin"
        )
        now = utcnow()
        uow.credentials.add_api(ApiCredentialModel(
            id="credential-default", tenant_id=DEFAULT_TENANT_ID, kind="tenant",
            name="Test Tenant", token_hash=hash_token("test-tenant-token"),
            lookup_prefix="test-tenant-token"[:16], status="active",
            created_at=now, expires_at=None, last_used_at=None, created_by="test",
        ))
        uow.console_users.add(ConsoleUserModel(
            id="user-1", email="user@example.com",
            password_hash=hash_password("user-password"), display_name="User",
            role="operator", status="active", auth_version=0,
            created_at=now, updated_at=now,
        ))
        uow.tenants.add_tenant(TenantModel(
            id="tenant-b", organization_id=DEFAULT_ORGANIZATION_ID,
            code="b", name="Tenant B", status="active", created_at=now, updated_at=now,
        ))
        uow.tenants.add_tenant_membership(TenantMembershipModel(
            id="membership-default", tenant_id=DEFAULT_TENANT_ID, user_id="user-1",
            role="operator", status="active", created_at=now, updated_at=now,
        ))
        uow.commit()
        uow.close()
        self.client = TestClient(self.app)

    def tearDown(self):
        self.engine.dispose()

    def login(self, email="admin", password="correct-password"):
        response = self.client.post("/console/api/v1/login", json={
            "email": email, "password": password,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_membership_role_is_rechecked_and_removal_invalidates_session(self):
        login = self.login("user@example.com", "user-password")
        self.assertEqual(login["tenant_id"], DEFAULT_TENANT_ID)
        self.assertEqual(login["role"], "operator")
        switched = self.client.post("/console/api/v1/tenant-switch", json={"tenant_id": "tenant-b"}, headers={
            "X-CSRF-Token": login["csrf_token"],
        })
        self.assertEqual(switched.status_code, 401)

        uow = SqlAlchemyUnitOfWork(self.sessions())
        membership = uow.tenants.get_tenant_membership(DEFAULT_TENANT_ID, "user-1")
        membership.role = "admin"
        uow.commit()
        uow.close()
        self.assertEqual(self.client.get("/console/api/v1/session").json()["role"], "admin")

        uow = SqlAlchemyUnitOfWork(self.sessions())
        membership = uow.tenants.get_tenant_membership(DEFAULT_TENANT_ID, "user-1")
        membership.status = "disabled"
        uow.commit()
        uow.close()
        self.assertEqual(self.client.get("/console/api/v1/session").status_code, 401)

    def test_single_identity_create_assign_and_transfer_revokes_all_old_sessions(self):
        owner = self.login()
        headers = {"X-CSRF-Token": owner["csrf_token"]}
        existing = self.client.post("/console/api/v1/users", json={
            "email": "unassigned@example.com", "display_name": "Unassigned",
        }, headers=headers)
        self.assertEqual(existing.status_code, 201, existing.text)
        self.assertEqual(self.client.post("/console/api/v1/tenant-members", json={
            "user_id": "user-1", "role": "viewer",
        }, headers=headers).status_code, 409)
        candidates = self.client.get("/console/api/v1/tenant-member-candidates").json()["items"]
        self.assertIn("unassigned@example.com", {item["email"] for item in candidates})
        self.assertNotIn("user@example.com", {item["email"] for item in candidates})
        users = self.client.get("/console/api/v1/users").json()["items"]
        self.assertIsNone(next(item for item in users if item["email"] == "admin")["membership"])

        created = self.client.post("/console/api/v1/tenants/tenant-b/accounts", json={
            "email": "single@example.com", "display_name": "Single", "role": "admin",
        }, headers=headers)
        self.assertEqual(created.status_code, 201, created.text)
        user_id = created.json()["user"]["user_id"]
        member_client = TestClient(self.app)
        first_login = member_client.post("/console/api/v1/login", json={
            "email": "single@example.com", "password": created.json()["initial_password"],
        })
        self.assertEqual(first_login.status_code, 200, first_login.text)
        self.assertEqual(first_login.json()["tenant_id"], "tenant-b")
        original_cookie = member_client.cookies.get("fastcall_console_session")
        self.assertEqual(self.client.post(
            f"/console/api/v1/organization-owners/{user_id}", headers=headers,
        ).status_code, 409)

        transferred = self.client.put(f"/console/api/v1/users/{user_id}/tenant-membership", json={
            "tenant_id": DEFAULT_TENANT_ID, "role": "operator",
        }, headers=headers)
        self.assertEqual(transferred.status_code, 200, transferred.text)
        self.assertEqual(member_client.get("/console/api/v1/session").status_code, 401)
        second_login = member_client.post("/console/api/v1/login", json={
            "email": "single@example.com", "password": created.json()["initial_password"],
        })
        self.assertEqual(second_login.json()["tenant_id"], DEFAULT_TENANT_ID)
        transferred_back = self.client.put(f"/console/api/v1/users/{user_id}/tenant-membership", json={
            "tenant_id": "tenant-b", "role": "viewer",
        }, headers=headers)
        self.assertEqual(transferred_back.status_code, 200, transferred_back.text)
        member_client.cookies.set("fastcall_console_session", original_cookie)
        self.assertEqual(member_client.get("/console/api/v1/session").status_code, 401)
        final_login = member_client.post("/console/api/v1/login", json={
            "email": "single@example.com", "password": created.json()["initial_password"],
        })
        self.assertEqual(final_login.json()["role"], "viewer")
        memberships = self.client.get("/console/api/v1/users").json()["items"]
        current = next(item for item in memberships if item["user_id"] == user_id)
        self.assertEqual(current["membership"]["tenant_id"], "tenant-b")

    def test_same_tenant_role_transfer_is_audited_and_revokes_old_session(self):
        owner = self.login()
        member_client = TestClient(self.app)
        member_client.post("/console/api/v1/login", json={
            "email": "user@example.com", "password": "user-password",
        })
        original_cookie = member_client.cookies.get("fastcall_console_session")
        changed = self.client.put("/console/api/v1/users/user-1/tenant-membership", json={
            "tenant_id": DEFAULT_TENANT_ID, "role": "admin",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(member_client.get("/console/api/v1/session").status_code, 401)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        self.assertEqual(uow.console_users.get("user-1").auth_version, 1)
        audits = uow.session.query(RobotConfigAuditLogModel).filter_by(
            action="tenant_membership.transfer", object_id="membership-default"
        ).all()
        self.assertEqual(len(audits), 1)
        uow.close()
        self.assertIsNotNone(original_cookie)

    def test_explicit_role_change_route_also_revokes_old_session(self):
        owner = self.login()
        member_client = TestClient(self.app)
        member_client.post("/console/api/v1/login", json={
            "email": "user@example.com", "password": "user-password",
        })
        changed = self.client.put("/console/api/v1/tenant-members/user-1/role", json={
            "role": "admin",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(member_client.get("/console/api/v1/session").status_code, 401)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        self.assertEqual(uow.console_users.get("user-1").auth_version, 1)
        audits = uow.session.query(RobotConfigAuditLogModel).filter_by(
            action="tenant_membership.role_change", object_id="membership-default"
        ).all()
        self.assertEqual(len(audits), 1)
        uow.close()

    def test_owner_can_switch_but_requires_active_organization_membership(self):
        login = self.login()
        response = self.client.post("/console/api/v1/tenant-switch", json={"tenant_id": "tenant-b"}, headers={
            "X-CSRF-Token": login["csrf_token"],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["role"], "owner")
        uow = SqlAlchemyUnitOfWork(self.sessions())
        membership = uow.tenants.get_organization_membership(DEFAULT_ORGANIZATION_ID, "admin")
        membership.status = "disabled"
        uow.commit()
        uow.close()
        self.assertEqual(self.client.get("/console/api/v1/session").status_code, 401)

    def test_tenant_and_user_browse_preserve_scope_and_batch_membership_views(self):
        self.login()
        legacy = self.client.get("/console/api/v1/tenants").json()["items"]
        first = self.client.get("/console/api/v1/tenants?limit=1").json()
        self.assertEqual(first["total"], 2)
        self.assertEqual(first["items"][0]["code"], legacy[0]["code"])
        second = self.client.get(f"/console/api/v1/tenants?limit=1&cursor={first['next_cursor']}").json()
        self.assertEqual(second["items"][0]["code"], legacy[1]["code"])
        self.assertIsNone(second["next_cursor"])
        searched = self.client.get("/console/api/v1/tenants?search=Tenant%20B&limit=20").json()
        self.assertEqual([item["code"] for item in searched["items"]], ["b"])
        self.assertEqual(self.client.get("/console/api/v1/tenants?status=&limit=20").status_code, 400)

        users = self.client.get("/console/api/v1/users?limit=20").json()
        admin = next(item for item in users["items"] if item["email"] == "admin")
        member = next(item for item in users["items"] if item["email"] == "user@example.com")
        self.assertEqual(admin["organization_role"], "owner")
        self.assertEqual(member["membership"]["tenant_id"], DEFAULT_TENANT_ID)

        self.client.cookies.clear()
        self.login("user@example.com", "user-password")
        scoped = self.client.get("/console/api/v1/tenants?limit=20").json()
        self.assertEqual(scoped["total"], 1)
        self.assertEqual([item["tenant_id"] for item in scoped["items"]], [DEFAULT_TENANT_ID])
        self.assertEqual(self.client.get("/console/api/v1/tenants?status=disabled&limit=20").status_code, 400)

    def test_owner_can_disable_and_reenable_tenant_without_disabling_last_active(self):
        owner = self.login()
        headers = {"X-CSRF-Token": owner["csrf_token"]}
        disabled = self.client.put(
            "/console/api/v1/tenants/tenant-b/status",
            json={"status": "disabled"}, headers=headers,
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(disabled.json()["status"], "disabled")
        owner_tenants = self.client.get("/console/api/v1/tenants").json()["items"]
        self.assertIn("disabled", {
            item["tenant_id"]: item["status"] for item in owner_tenants
        }["tenant-b"])
        last = self.client.put(
            f"/console/api/v1/tenants/{DEFAULT_TENANT_ID}/status",
            json={"status": "disabled"}, headers=headers,
        )
        self.assertEqual(last.status_code, 409)
        self.assertEqual(last.json()["error"]["code"], "LAST_ACTIVE_TENANT")
        user_client = TestClient(self.app)
        user = user_client.post("/console/api/v1/login", json={
            "email": "user@example.com", "password": "user-password",
        }).json()
        denied = user_client.post(
            "/console/api/v1/tenant-switch", json={"tenant_id": "tenant-b"},
            headers={"X-CSRF-Token": user["csrf_token"]},
        )
        self.assertEqual(denied.status_code, 401)
        enabled = self.client.put(
            "/console/api/v1/tenants/tenant-b/status",
            json={"status": "active"}, headers=headers,
        )
        self.assertEqual(enabled.status_code, 200, enabled.text)
        allowed = user_client.post(
            "/console/api/v1/tenant-switch", json={"tenant_id": "tenant-b"},
            headers={"X-CSRF-Token": user["csrf_token"]},
        )
        self.assertEqual(allowed.status_code, 401)

    def test_management_credentials_isolate_same_app_code_and_known_ids(self):
        now = utcnow()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.credentials.add_api(ApiCredentialModel(
            id="credential-b", tenant_id="tenant-b", kind="tenant", name="Tenant B",
            token_hash=hash_token("tenant-b-token"), lookup_prefix="management-b",
            status="active", created_at=now, expires_at=None,
            last_used_at=None, created_by="test",
        ))
        uow.commit()
        uow.close()
        headers_a = {"Authorization": "Bearer test-tenant-token", "X-Actor-Id": "admin"}
        headers_b = {"Authorization": "Bearer tenant-b-token", "X-Actor-Id": "admin-b"}
        created_a = self.client.post("/api/v1/robot-apps", json={
            "app_code": "shared-code", "name": "Robot A",
        }, headers=headers_a)
        created_b = self.client.post("/api/v1/robot-apps", json={
            "app_code": "shared-code", "name": "Robot B",
        }, headers=headers_b)
        self.assertEqual(created_a.status_code, 201, created_a.text)
        self.assertEqual(created_b.status_code, 201, created_b.text)
        app_a = created_a.json()["app_id"]
        app_b = created_b.json()["app_id"]
        self.assertNotEqual(app_a, app_b)
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers_a).json()["items"][0]["app_id"], app_a)
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers_b).json()["items"][0]["app_id"], app_b)
        self.assertEqual(self.client.get(f"/api/v1/robot-apps/{app_b}", headers=headers_a).status_code, 404)
        self.assertEqual(self.client.get(f"/api/v1/robot-apps/{app_a}/versions", headers=headers_b).status_code, 404)

    def test_tenant_admin_manages_only_current_membership(self):
        owner = self.login()
        created = self.client.post("/console/api/v1/tenants", json={
            "name": "Tenant C",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        self.assertEqual(created.status_code, 201, created.text)
        accounts = {}
        for key, email, name in (
            ("admin", "admin-b@example.com", "Admin B"),
            ("operator", "operator-b@example.com", "Operator B"),
        ):
            account = self.client.post("/console/api/v1/users", json={
                "email": email, "display_name": name, "role": "viewer",
            }, headers={"X-CSRF-Token": owner["csrf_token"]})
            self.assertEqual(account.status_code, 201, account.text)
            accounts[key] = account.json()
        switched = self.client.post("/console/api/v1/tenant-switch", json={"tenant_id": "tenant-b"}, headers={
            "X-CSRF-Token": owner["csrf_token"],
        })
        added = self.client.post("/console/api/v1/tenant-members", json={
            "user_id": accounts["admin"]["user"]["user_id"], "role": "admin",
        }, headers={"X-CSRF-Token": switched.json()["csrf_token"]})
        self.assertEqual(added.status_code, 201, added.text)
        admin_client = TestClient(self.app)
        admin_login = admin_client.post("/console/api/v1/login", json={
            "email": "admin-b@example.com", "password": accounts["admin"]["initial_password"],
        })
        self.assertEqual(admin_login.status_code, 200, admin_login.text)
        self.assertEqual(admin_login.json()["tenant_id"], "tenant-b")
        operator = admin_client.post("/console/api/v1/tenant-members", json={
            "user_id": accounts["operator"]["user"]["user_id"], "role": "operator",
        }, headers={"X-CSRF-Token": admin_login.json()["csrf_token"]})
        self.assertEqual(operator.status_code, 201, operator.text)
        operator_id = accounts["operator"]["user"]["user_id"]
        self.assertEqual(admin_client.post(
            f"/console/api/v1/users/{operator_id}/password-reset",
            headers={"X-CSRF-Token": admin_login.json()["csrf_token"]},
        ).status_code, 403)
        self.assertEqual(admin_client.post("/console/api/v1/tenants", json={
            "name": "Tenant D",
        }, headers={"X-CSRF-Token": admin_login.json()["csrf_token"]}).status_code, 403)
        operator_client = TestClient(self.app)
        operator_login = operator_client.post("/console/api/v1/login", json={
            "email": "operator-b@example.com", "password": accounts["operator"]["initial_password"],
        })
        self.assertEqual(operator_client.get("/console/api/v1/tenant-members").status_code, 403)
        disabled = admin_client.put(f"/console/api/v1/tenant-members/{operator_id}/status", json={
            "status": "disabled",
        }, headers={"X-CSRF-Token": admin_login.json()["csrf_token"]})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertEqual(operator_client.get("/console/api/v1/session").status_code, 401)

    def test_create_tenant_always_generates_code(self):
        owner = self.login()
        created = self.client.post("/console/api/v1/tenants", json={
            "name": "自动生成",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertRegex(created.json()["code"], r"^tenant-[0-9a-f]{32}$")
        again = self.client.post("/console/api/v1/tenants", json={
            "name": "再来一个",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        self.assertEqual(again.status_code, 201, again.text)
        self.assertNotEqual(again.json()["code"], created.json()["code"])
        rejected = self.client.post("/console/api/v1/tenants", json={
            "code": "manual", "name": "手动编码",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        self.assertEqual(rejected.status_code, 422, rejected.text)

    def test_organization_owner_assignment_is_explicit_and_protects_last_owner(self):
        owner = self.login()
        account = self.client.post("/console/api/v1/users", json={
            "email": "second-owner@example.com", "display_name": "Second Owner", "role": "viewer",
        }, headers={"X-CSRF-Token": owner["csrf_token"]})
        user_id = account.json()["user"]["user_id"]
        second_client = TestClient(self.app)
        credentials = {
            "email": "second-owner@example.com", "password": account.json()["initial_password"],
        }
        self.assertEqual(second_client.post("/console/api/v1/login", json=credentials).status_code, 403)
        assigned = self.client.post(
            f"/console/api/v1/organization-owners/{user_id}",
            headers={"X-CSRF-Token": owner["csrf_token"]},
        )
        self.assertEqual(assigned.status_code, 200, assigned.text)
        second_login = second_client.post("/console/api/v1/login", json=credentials)
        self.assertEqual(second_login.status_code, 200, second_login.text)
        self.assertEqual(second_login.json()["role"], "owner")
        removed = second_client.delete(
            "/console/api/v1/organization-owners/admin",
            headers={"X-CSRF-Token": second_login.json()["csrf_token"]},
        )
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(self.client.get("/console/api/v1/session").status_code, 401)
        last = second_client.delete(
            f"/console/api/v1/organization-owners/{user_id}",
            headers={"X-CSRF-Token": second_login.json()["csrf_token"]},
        )
        self.assertEqual(last.status_code, 409, last.text)

    def test_trunk_grants_respect_capacity_and_tenant_read_scope(self):
        owner = self.login()
        headers = {"X-CSRF-Token": owner["csrf_token"]}
        with self.sessions() as session:
            session.add(AdapterCellModel(
                id="cell-default", dispatch_url="http://adapter:8767", admin_status="enabled",
                max_concurrent_calls=50, adapter_boot_id="boot-a", registration_epoch=1,
                freeswitch_instance_id="fs-a", last_heartbeat_at=utcnow(),
                created_at=utcnow(), updated_at=utcnow(),
            ))
            session.commit()
        trunk = self.client.post("/console/api/v1/trunks", json={
            "code": "gateway-a", "display_name": "Gateway A", "provider": "provider-a",
            "destination_prefix": "1", "max_concurrent_calls": 10, "calls_per_minute": 100,
            "host": "sip.example.com", "register": False,
        }, headers=headers)
        self.assertEqual(trunk.status_code, 201, trunk.text)
        self.assertEqual(trunk.json()["admin_status"], "disabled")
        self.assertEqual(trunk.json()["health_state"], "unknown")
        trunk_id = trunk.json()["trunk_id"]
        grant = self.client.post(f"/console/api/v1/trunks/{trunk_id}/grants", json={
            "tenant_id": "tenant-b", "max_concurrent_calls": 6, "calls_per_minute": 60,
        }, headers=headers)
        self.assertEqual(grant.status_code, 201, grant.text)
        excessive = self.client.post(f"/console/api/v1/trunks/{trunk_id}/grants", json={
            "tenant_id": DEFAULT_TENANT_ID, "max_concurrent_calls": 5, "calls_per_minute": 50,
        }, headers=headers)
        self.assertEqual(excessive.status_code, 409, excessive.text)
        conflict = self.client.put(f"/console/api/v1/grants/{grant.json()['grant_id']}", json={
            "max_concurrent_calls": 7, "expected_state_version": 2,
        }, headers=headers)
        self.assertEqual(conflict.status_code, 409, conflict.text)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        health_rows = uow.session.execute(
            select(SipTrunkHealthModel).where(SipTrunkHealthModel.trunk_id == trunk_id)
        ).scalars().all()
        for health in health_rows:
            health.freeswitch_instance_id = "fs-a"
            health.registration_epoch = 1
            health.apply_state = "applied"
            health.applied_config_revision = 1
            health.health_observed_config_revision = 1
            health.inventory_present = True
            health.health_state = "healthy"
            health.observed_at = utcnow()
        uow.commit()
        uow.close()
        enabled = self.client.put(f"/console/api/v1/trunks/{trunk_id}", json={
            "admin_status": "enabled", "expected_state_version": 1,
        }, headers=headers)
        self.assertEqual(enabled.status_code, 200, enabled.text)
        transferred = self.client.put("/console/api/v1/users/user-1/tenant-membership", json={
            "tenant_id": "tenant-b", "role": "viewer",
        }, headers=headers)
        self.assertEqual(transferred.status_code, 200, transferred.text)
        user = self.login("user@example.com", "user-password")
        self.assertEqual(user["tenant_id"], "tenant-b")
        grants = self.client.get("/console/api/v1/tenant-grants")
        self.assertEqual([item["grant_id"] for item in grants.json()["items"]], [grant.json()["grant_id"]])
        self.assertEqual(self.client.get("/console/api/v1/trunks").status_code, 403)

    def test_credential_rotation_revocation_and_callback_management(self):
        login = self.login()
        existing = next(item for item in self.client.get(
            "/console/api/v1/credentials"
        ).json()["items"] if item["kind"] == "tenant" and item["status"] == "active")
        self.client.post(
            f"/console/api/v1/credentials/{existing['credential_id']}/revoke",
            headers={"X-CSRF-Token": login["csrf_token"]},
        )
        created = self.client.post("/console/api/v1/credentials", json={
            "name": "Automation",
        }, headers={"X-CSRF-Token": login["csrf_token"]})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.headers["cache-control"], "no-store")
        token = created.json()["token"]
        credential_id = created.json()["credential"]["credential_id"]
        headers = {"Authorization": f"Bearer {token}", "X-Actor-Id": "automation"}
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers).status_code, 200)
        listed = self.client.get("/console/api/v1/credentials")
        self.assertNotIn(token, listed.text)
        copied = self.client.post(
            f"/console/api/v1/credentials/{credential_id}/token",
            headers={"X-CSRF-Token": login["csrf_token"]},
        )
        self.assertEqual(copied.status_code, 200, copied.text)
        self.assertEqual(copied.json()["token"], token)
        self.assertEqual(copied.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get(
            "/openapi/v1/outbound-tasks/not-found", headers={"Authorization": f"Bearer {token}"}
        ).status_code, 404)
        operator_client = TestClient(self.app)
        operator_login = operator_client.post("/console/api/v1/login", json={
            "email": "user@example.com", "password": "user-password",
        })
        self.assertEqual(operator_client.post(
            f"/console/api/v1/credentials/{credential_id}/token",
            headers={"X-CSRF-Token": operator_login.json()["csrf_token"]},
        ).status_code, 403)
        rotated = self.client.post(
            f"/console/api/v1/credentials/{credential_id}/rotate",
            headers={"X-CSRF-Token": login["csrf_token"]},
        )
        self.assertEqual(rotated.status_code, 200, rotated.text)
        self.assertEqual(rotated.headers["cache-control"], "no-store")
        new_token = rotated.json()["token"]
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers).status_code, 401)
        headers["Authorization"] = f"Bearer {new_token}"
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers).status_code, 200)
        replacement_id = rotated.json()["credential"]["credential_id"]
        revoked = self.client.post(
            f"/console/api/v1/credentials/{replacement_id}/revoke",
            headers={"X-CSRF-Token": login["csrf_token"]},
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers).status_code, 401)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        actions = {
            row.action for row in uow.session.query(RobotConfigAuditLogModel).filter(
                RobotConfigAuditLogModel.object_type == "api_credential"
            ).all()
        }
        uow.close()
        self.assertEqual(actions, {
            "credential.create", "credential.copy", "credential.rotate", "credential.revoke",
        })
        secret = self.client.post("/console/api/v1/callback/secret", headers={
            "X-CSRF-Token": login["csrf_token"],
        })
        self.assertEqual(secret.status_code, 200, secret.text)
        self.assertTrue(secret.json()["secret"])
        endpoint = self.client.post("/console/api/v1/callback/endpoints", json={
            "url": "https://crm.example/callback",
        }, headers={"X-CSRF-Token": login["csrf_token"]})
        self.assertEqual(endpoint.status_code, 201, endpoint.text)
        overview = self.client.get("/console/api/v1/callback/overview")
        self.assertTrue(overview.json()["secret"]["configured"])
        self.assertEqual(len(overview.json()["endpoints"]), 1)
        switched = self.client.post("/console/api/v1/tenant-switch", json={"tenant_id": "tenant-b"}, headers={
            "X-CSRF-Token": login["csrf_token"],
        })
        other = self.client.get("/console/api/v1/callback/overview")
        self.assertFalse(other.json()["secret"]["configured"])
        self.assertEqual(other.json()["endpoints"], [])

    def test_openapi_tasks_contacts_and_parent_lists_are_tenant_scoped(self):
        now = utcnow()
        uow = SqlAlchemyUnitOfWork(self.sessions())
        uow.credentials.add_api(ApiCredentialModel(
            id="credential-b", tenant_id="tenant-b", kind="tenant", name="Tenant B",
            token_hash=hash_token("tenant-b-token"), lookup_prefix="tenant-b-token"[:16], status="active",
            created_at=now, expires_at=None, last_used_at=None, created_by="test",
        ))
        uow.commit()
        uow.close()
        for headers in (
            {"Authorization": "Bearer test-tenant-token", "X-Actor-Id": "admin"},
            {"Authorization": "Bearer tenant-b-token", "X-Actor-Id": "admin-b"},
        ):
            response = self.client.post("/api/v1/robot-apps", json={
                "app_code": "shared-outbound", "name": "Shared Outbound",
            }, headers=headers)
            self.assertEqual(response.status_code, 201, response.text)
        payload = {
            "name": "Shared Task", "robot_code": "shared-outbound", "timezone": "UTC",
            "default_country_code": "1", "max_concurrent_calls": 1, "calls_per_minute": 60,
            "retry_policy": {"max_retries": 0, "retry_intervals_sec": [], "retry_on": []},
        }
        tasks = []
        contacts = []
        for token in ("test-tenant-token", "tenant-b-token"):
            headers = {"Authorization": f"Bearer {token}"}
            created = self.client.put("/openapi/v1/outbound-tasks/shared-task", json=payload, headers=headers)
            self.assertEqual(created.status_code, 200, created.text)
            tasks.append(created.json()["task_id"])
            imported = self.client.post(
                f"/openapi/v1/outbound-tasks/{created.json()['task_id']}/contacts",
                json={"contacts": [{"customer_contact_id": "c1", "phone": "+12025550101", "variables": {}}]},
                headers=headers,
            )
            self.assertEqual(imported.status_code, 200, imported.text)
            contacts.append(imported.json()["accepted_contacts"][0]["contact_id"])
        headers_a = {"Authorization": "Bearer test-tenant-token"}
        headers_b = {"Authorization": "Bearer tenant-b-token"}
        self.assertNotEqual(tasks[0], tasks[1])
        self.assertEqual(self.client.get(f"/openapi/v1/outbound-tasks/{tasks[1]}", headers=headers_a).status_code, 404)
        self.assertEqual(self.client.get(f"/openapi/v1/task-contacts/{contacts[1]}", headers=headers_a).status_code, 404)
        self.assertEqual(self.client.get(f"/openapi/v1/outbound-tasks/{tasks[1]}/contacts", headers=headers_a).status_code, 404)
        self.assertEqual(self.client.get(f"/openapi/v1/outbound-tasks/{tasks[0]}/calls", headers=headers_b).status_code, 404)
        self.assertEqual(self.client.get(f"/openapi/v1/task-contacts/{contacts[0]}", headers=headers_b).status_code, 404)

    def test_environment_token_uses_database_credential_and_revocation(self):
        headers = {
            "Authorization": "Bearer test-tenant-token",
            "X-Actor-Id": "admin",
        }
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers).status_code, 200)
        uow = SqlAlchemyUnitOfWork(self.sessions())
        credential = uow.credentials.get_api_by_hash(hash_token("test-tenant-token"), "tenant")
        credential.status = "revoked"
        uow.commit()
        uow.close()
        self.assertEqual(self.client.get("/api/v1/robot-apps", headers=headers).status_code, 401)

    def test_environment_tokens_are_not_auto_accepted_in_tenant_mode(self):
        response = self.client.get("/api/v1/robot-apps", headers={
            "Authorization": "Bearer legacy-management-token", "X-Actor-Id": "admin",
        })
        self.assertEqual(response.status_code, 401)

    def test_v2_session_is_rejected_when_tenant_rbac_is_enabled(self):
        uow = SqlAlchemyUnitOfWork(self.sessions())
        user = uow.console_users.get("admin")
        token, _ = create_session_token(user, self.settings.console_session_secret)
        uow.close()
        self.client.cookies.set("fastcall_console_session", token)
        self.assertEqual(self.client.get("/console/api/v1/session").status_code, 401)


if __name__ == "__main__":
    unittest.main()
