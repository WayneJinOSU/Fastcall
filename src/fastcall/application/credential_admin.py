import secrets

from sqlalchemy.exc import IntegrityError

from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.records import AuditEntry
from fastcall_core.domain.errors import RobotConfigError
from fastcall.infrastructure.tenant_orm import ApiCredentialModel, WebhookCredentialModel
from fastcall.application.credentials import hash_token


class CredentialAdminUseCase:
    def __init__(self, uow, scope, clock=utcnow, secret_codec=None):
        self.uow = uow
        self.scope = scope
        self.clock = clock
        self.secret_codec = secret_codec

    def list_credentials(self):
        return [self._view(item) for item in self.uow.credentials.list_api(self.scope.tenant_id)]

    def create_credential(self, kind, name, actor):
        self._validate_kind(kind)
        name = name.strip()
        if not name:
            raise RobotConfigError("INVALID_CREDENTIAL_NAME", "Credential name is required")
        self._lock_tenant()
        if self.uow.credentials.get_active_main(self.scope.tenant_id) is not None:
            raise RobotConfigError("PRIMARY_CREDENTIAL_EXISTS", "主 Token 已存在，请使用轮换")
        credential, token = self._new_credential(name, actor)
        try:
            self.uow.credentials.add_api(credential)
            self._audit(actor, "credential.create", credential.id)
            self.uow.commit()
        except IntegrityError as error:
            self.uow.rollback()
            raise RobotConfigError(
                "PRIMARY_CREDENTIAL_EXISTS", "主 Token 已存在，请使用轮换"
            ) from error
        return {"credential": self._view(credential), "token": token}

    def revoke_credential(self, credential_id, actor):
        self._lock_tenant()
        credential = self.uow.credentials.get_api_for_update(credential_id, self.scope.tenant_id)
        if credential is None:
            raise RobotConfigError("CREDENTIAL_NOT_FOUND", "Credential not found")
        credential.status = "revoked"
        self._audit(actor, "credential.revoke", credential.id)
        self.uow.commit()
        return self._view(credential)

    def rotate_credential(self, credential_id, actor):
        self._lock_tenant()
        credential = self.uow.credentials.get_api_for_update(credential_id, self.scope.tenant_id)
        if credential is None:
            raise RobotConfigError("CREDENTIAL_NOT_FOUND", "Credential not found")
        if credential.status != "active":
            raise RobotConfigError("CREDENTIAL_NOT_ACTIVE", "Only active credentials can rotate")
        if credential.kind != "tenant":
            raise RobotConfigError("PRIMARY_CREDENTIAL_REQUIRED", "请先签发 Tenant 主 Token")
        replacement, token = self._new_credential(credential.name, actor)
        try:
            credential.status = "revoked"
            self.uow.session.flush()
            self.uow.credentials.add_api(replacement)
            self._audit(actor, "credential.rotate", replacement.id)
            self.uow.commit()
        except IntegrityError as error:
            self.uow.rollback()
            raise RobotConfigError(
                "PRIMARY_CREDENTIAL_EXISTS", "主 Token 已存在，请使用轮换"
            ) from error
        return {"credential": self._view(replacement), "token": token}

    def reveal_credential(self, credential_id, actor):
        self._lock_tenant()
        credential = self.uow.credentials.get_api_for_update(credential_id, self.scope.tenant_id)
        if credential is None:
            raise RobotConfigError("CREDENTIAL_NOT_FOUND", "Credential not found")
        if credential.status != "active":
            raise RobotConfigError("CREDENTIAL_NOT_ACTIVE", "Credential is not active")
        if credential.token_ciphertext is None or credential.token_key_version is None:
            raise RobotConfigError("TOKEN_ROTATION_REQUIRED", "旧 Token 不可恢复，请先轮换")
        token = self.secret_codec.decrypt(
            credential.token_ciphertext, credential.token_key_version
        )
        self._audit(actor, "credential.copy", credential.id)
        self.uow.commit()
        return {"token": token}

    def bind_webhook_secret(self, secret_ref, allowed_refs):
        if secret_ref not in allowed_refs:
            raise RobotConfigError(
                "WEBHOOK_SECRET_UNAVAILABLE", "Webhook secret reference is not deployed"
            )
        existing = self.uow.credentials.get_webhook_by_ref(secret_ref)
        if existing is not None:
            if existing.tenant_id != self.scope.tenant_id:
                raise RobotConfigError("WEBHOOK_SECRET_NOT_FOUND", "Webhook secret reference not found")
            return self._webhook_view(existing)
        now = self.clock()
        credential = WebhookCredentialModel(
            id=new_id("whcred"), tenant_id=self.scope.tenant_id,
            secret_ref=secret_ref, status="active", created_at=now, updated_at=now,
        )
        self.uow.credentials.add_webhook(credential)
        self.uow.commit()
        return self._webhook_view(credential)

    def list_webhook_secrets(self):
        return [
            self._webhook_view(item)
            for item in self.uow.credentials.list_webhook(self.scope.tenant_id)
        ]

    def _lock_tenant(self):
        tenant = self.uow.tenants.get_tenant_for_update(self.scope.tenant_id)
        if tenant is None:
            raise RobotConfigError("TENANT_NOT_FOUND", "Tenant not found")
        return tenant

    def _new_credential(self, name, actor):
        if self.secret_codec is None:
            raise RuntimeError("SecretCodec is required for copyable credentials")
        token = secrets.token_urlsafe(32)
        credential = ApiCredentialModel(
            id=new_id("cred"), tenant_id=self.scope.tenant_id, kind="tenant", name=name,
            token_hash=hash_token(token), lookup_prefix=token[:16], status="active",
            created_at=self.clock(), expires_at=None, last_used_at=None, created_by=actor,
            token_ciphertext=self.secret_codec.encrypt(token),
            token_key_version=self.secret_codec.active_version,
            token_suffix=token[-4:],
        )
        return credential, token

    @staticmethod
    def _validate_kind(kind):
        if kind != "tenant":
            raise RobotConfigError(
                "INVALID_CREDENTIAL_KIND", "请使用 Tenant 主 Token；旧类型仅用于兼容"
            )

    @staticmethod
    def _view(credential):
        suffix = credential.token_suffix or ""
        return {
            "credential_id": credential.id,
            "kind": credential.kind,
            "name": credential.name,
            "lookup_prefix": credential.lookup_prefix,
            "masked_value": f"••••••••{suffix}" if suffix else f"{credential.lookup_prefix[:4]}…",
            "status": credential.status,
            "expires_at": credential.expires_at,
            "last_used_at": credential.last_used_at,
            "created_at": credential.created_at,
            "copyable": credential.token_ciphertext is not None,
        }

    @staticmethod
    def _webhook_view(credential):
        return {
            "credential_id": credential.id,
            "secret_ref": credential.secret_ref,
            "status": credential.status,
            "created_at": credential.created_at,
        }

    def _audit(self, actor, action, credential_id):
        self.uow.audits.append(AuditEntry(
            id=new_id("audit"), actor=actor, action=action,
            object_type="api_credential", object_id=credential_id,
            app_version_id=None, config_hash=None,
            detail_json={"tenant_id": self.scope.tenant_id},
            created_at=self.clock(),
        ))
