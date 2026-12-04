import logging
import os
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from sqlalchemy import select

from fastcall_core.application.dto import utcnow
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.infrastructure.routing_orm import (
    SipTrunkHealthModel,
    SipTrunkModel,
    SipTrunkSecretModel,
    trunk_password_aad,
)


logger = logging.getLogger(__name__)


def _escape(value):
    return xml_escape(str(value), {'"': "&quot;"})


def render_gateway_xml(trunk, password=None):
    from_user = trunk.from_user or (trunk.sip_username if trunk.register else "")
    lines = [
        f'<gateway name="{_escape(trunk.code)}">',
        f'  <param name="proxy" value="{_escape(trunk.host)}:{trunk.port}"/>',
        f'  <param name="realm" value="{_escape(trunk.host)}"/>',
        f'  <param name="from-domain" value="{_escape(trunk.host)}"/>',
    ]
    if from_user:
        lines.append(f'  <param name="from-user" value="{_escape(from_user)}"/>')
    if trunk.sip_username and password is not None:
        lines.append(f'  <param name="username" value="{_escape(trunk.sip_username)}"/>')
        lines.append(f'  <param name="password" value="{_escape(password)}"/>')
    lines.extend([
        f'  <param name="caller-id-in-from" value="{str(trunk.caller_id_in_from).lower()}"/>',
        f'  <param name="register" value="{str(trunk.register).lower()}"/>',
        f'  <param name="register-transport" value="{_escape(trunk.transport)}"/>',
        '  <param name="expire-seconds" value="300"/>',
        '</gateway>',
    ])
    return "\n".join(lines) + "\n"


class TrunkProvisioner:
    def __init__(self, uow_factory, gateway, secret_codec, config_dir, clock=utcnow):
        self.uow_factory = uow_factory
        self.gateway = gateway
        self.secret_codec = secret_codec
        self.config_dir = Path(config_dir)
        self.clock = clock

    async def run_once(self):
        uow = self.uow_factory()
        try:
            rows = uow.session.execute(
                select(SipTrunkModel, SipTrunkHealthModel).join(
                    SipTrunkHealthModel, SipTrunkHealthModel.trunk_id == SipTrunkModel.id
                )
            ).all()
            pending = [
                trunk for trunk, health in rows
                if health.apply_state != "applied"
                or health.applied_config_revision != trunk.config_revision
            ]
        finally:
            uow.close()
        for trunk in pending:
            await self._apply(trunk)

    async def _apply(self, trunk):
        try:
            password = self._password(trunk)
            content = render_gateway_xml(trunk, password)
            existed = self._write(trunk.code, content)
            if existed:
                await self.gateway.kill_gateway(trunk.code)
            await self.gateway.rescan_external()
            await self.gateway.probe_gateway(trunk.code, sip_register=False)
        except Exception as error:
            code = getattr(error, "code", None) or {
                OSError: "CONFIG_WRITE_FAILED",
            }.get(type(error), "ESL_APPLY_FAILED")
            logger.warning("Trunk %s apply failed: %s", trunk.code, type(error).__name__)
            self._record(trunk, applied=False, error_code=code)
        else:
            self._record(trunk, applied=True, error_code=None)

    def _password(self, trunk):
        uow = self.uow_factory()
        try:
            secret = uow.session.get(SipTrunkSecretModel, trunk.id)
            if secret is None:
                if trunk.register or trunk.sip_username:
                    raise RobotConfigError(
                        "TRUNK_CREDENTIALS_REQUIRED", "SIP Trunk password is not configured"
                    )
                return None
            return self.secret_codec.decrypt(
                secret.password_ciphertext, secret.password_key_version,
                aad=trunk_password_aad(trunk.id),
            )
        finally:
            uow.close()

    def _write(self, code, content):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        stat = self.config_dir.stat()
        path = self.config_dir / f"{code}.xml"
        existed = path.exists()
        temporary = self.config_dir / f".{code}.xml.tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o640)
        try:
            os.chown(temporary, stat.st_uid, stat.st_gid)
        except PermissionError:
            pass
        os.replace(temporary, path)
        return existed

    def _record(self, trunk, applied, error_code):
        now = self.clock()
        uow = self.uow_factory()
        try:
            health = uow.session.get(SipTrunkHealthModel, trunk.id)
            if health is None:
                return
            if applied:
                health.apply_state = "applied"
                health.applied_config_revision = trunk.config_revision
                health.apply_error = None
                health.apply_failed_at = None
                health.inventory_present = True
            else:
                health.apply_state = "failed"
                health.apply_error = error_code
                health.apply_failed_at = now
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            uow.close()
