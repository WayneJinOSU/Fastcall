import unittest
from pathlib import Path
import tempfile

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from fastcall_adapter.application.trunk_provisioning import (
    TrunkProvisioner,
    render_gateway_xml,
)
from fastcall_core.application.dto import utcnow
from fastcall_core.infrastructure.orm import Base
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel,
    SipTrunkModel,
    SipTrunkSecretModel,
    trunk_password_aad,
)
from fastcall_core.infrastructure.crypto import SecretCodec


class FakeUow:
    def __init__(self, session):
        self.session = session

    def commit(self):
        self.session.commit()

    def rollback(self):
        self.session.rollback()

    def close(self):
        self.session.close()


class FakeGateway:
    def __init__(self, fail_probe=False):
        self.calls = []
        self.fail_probe = fail_probe

    async def kill_gateway(self, code):
        self.calls.append(("killgw", code))

    async def rescan_external(self):
        self.calls.append(("rescan",))

    async def probe_gateway(self, code, sip_register=True):
        self.calls.append(("probe", code))
        if self.fail_probe:
            raise RuntimeError("gateway unavailable")
        return {"registration_state": "reged"}


class TrunkProvisionerTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.codec = SecretCodec({"v1": b"k" * 32}, "v1")
        self.directory = tempfile.TemporaryDirectory()
        now = utcnow()
        session = self.sessions()
        self.trunk = SipTrunkModel(
            id="trunk-1", organization_id="org_default", code="voip12",
            display_name="12VoIP", provider="12voip", destination_prefix="86",
            admin_status="disabled", max_concurrent_calls=2, calls_per_minute=30,
            host="sip.12voip.com", port=5060, transport="udp", register=True,
            sip_username="account-a", from_user="", caller_id_in_from=False,
            outbound_plus_replacement="00", config_revision=1,
            next_dial_at=None, last_dispatched_at=None, state_version=1,
            created_at=now, updated_at=now,
        )
        session.add(self.trunk)
        session.add(SipTrunkHealthModel(
            trunk_id="trunk-1", inventory_present=False, health_state="unknown",
            registration_state="unknown", observed_at=None, last_success_at=None,
            last_failure_at=None, consecutive_failures=0, consecutive_successes=0,
            last_error_code=None, unhealthy_reason="none", recent_window_started_at=None,
            recent_technical_failure_count=0, recent_distinct_failure_call_count=0,
            recovering_probe_call_id=None, probe_lease_until=None,
        ))
        session.add(SipTrunkSecretModel(
            trunk_id="trunk-1",
            password_ciphertext=self.codec.encrypt(
                "secret-a", aad=trunk_password_aad("trunk-1")
            ),
            password_key_version="v1", password_set_at=now,
        ))
        session.commit()
        session.close()

    def tearDown(self):
        self.directory.cleanup()
        self.engine.dispose()

    def provisioner(self, gateway):
        return TrunkProvisioner(
            lambda: FakeUow(self.sessions()), gateway, self.codec, self.directory.name
        )

    def health(self):
        session = self.sessions()
        value = session.get(SipTrunkHealthModel, "trunk-1")
        session.close()
        return value

    def test_renderer_covers_registering_and_ip_auth_gateways(self):
        content = render_gateway_xml(self.trunk, "secret-a")
        self.assertIn('<gateway name="voip12">', content)
        self.assertIn('value="sip.12voip.com:5060"', content)
        self.assertIn('<param name="from-user" value="account-a"/>', content)
        self.assertIn('<param name="password" value="secret-a"/>', content)
        self.trunk.register = False
        self.trunk.sip_username = ""
        content = render_gateway_xml(self.trunk)
        self.assertNotIn("username", content)
        self.assertNotIn("password", content)
        self.assertNotIn("from-user", content)
        self.assertIn('<param name="register" value="false"/>', content)

    def test_apply_writes_gateway_and_marks_applied_once(self):
        gateway = FakeGateway()
        import asyncio
        asyncio.run(self.provisioner(gateway).run_once())
        content = (Path(self.directory.name) / "voip12.xml").read_text()
        self.assertIn('value="secret-a"', content)
        self.assertEqual(self.health().apply_state, "applied")
        self.assertEqual(self.health().applied_config_revision, 1)
        self.assertIn(("rescan",), gateway.calls)
        self.assertNotIn(("killgw", "voip12"), gateway.calls)
        gateway.calls.clear()
        asyncio.run(self.provisioner(gateway).run_once())
        self.assertEqual(gateway.calls, [])

    def test_failed_esl_apply_marks_error_after_write(self):
        path = Path(self.directory.name) / "voip12.xml"
        path.write_text("previous")
        gateway = FakeGateway(fail_probe=True)
        import asyncio
        asyncio.run(self.provisioner(gateway).run_once())
        self.assertEqual(self.health().apply_state, "failed")
        self.assertEqual(self.health().apply_error, "ESL_APPLY_FAILED")
        self.assertNotEqual(path.read_text(), "previous")

    def test_missing_secret_keeps_previous_file(self):
        session = self.sessions()
        session.delete(session.get(SipTrunkSecretModel, "trunk-1"))
        session.commit()
        session.close()
        path = Path(self.directory.name) / "voip12.xml"
        path.write_text("previous")
        import asyncio
        asyncio.run(self.provisioner(FakeGateway()).run_once())
        self.assertEqual(self.health().apply_state, "failed")
        self.assertEqual(self.health().apply_error, "TRUNK_CREDENTIALS_REQUIRED")
        self.assertEqual(path.read_text(), "previous")


if __name__ == "__main__":
    unittest.main()
