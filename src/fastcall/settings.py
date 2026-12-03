import os
import json
from dataclasses import dataclass


SUPPORTED_ENVIRONMENTS = {"dev", "test", "prod"}


def _env_bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be a boolean")


def _webhook_secret_refs():
    raw = os.getenv("FASTCALL_WEBHOOK_SECRETS_JSON", "").strip()
    if not raw:
        return ()
    values = json.loads(raw)
    if not isinstance(values, dict):
        raise RuntimeError("FASTCALL_WEBHOOK_SECRETS_JSON must be a JSON object")
    return tuple(values)


@dataclass(frozen=True)
class Settings:
    app_env: str
    database_url: str
    management_token: str
    resolve_token: str
    console_admin_actor_id: str = ""
    console_admin_password_hash: str = ""
    console_session_secret: str = ""
    console_origin: str = ""
    collection_agent_ws_url: str = "ws://127.0.0.1:8765/ws-v2"
    collection_agent_http_url: str = "http://127.0.0.1:8765"
    adapter_internal_url: str = "http://127.0.0.1:8767"
    openapi_token: str = ""
    admin_token: str = ""
    adapter_token: str = ""
    agent_token: str = ""
    media_token: str = ""
    sip_enabled: bool = True
    tenant_rbac_enabled: bool = False
    tenant_creation_mode: str = "disabled"
    tenant_allowlist: tuple[str, ...] = ()
    webhook_secret_refs: tuple[str, ...] = ()
    auto_routing_enabled: bool = False

    @classmethod
    def from_env(cls):
        return cls(
            app_env=os.getenv("APP_ENV", "").strip(),
            database_url=(
                os.getenv("FASTCALL_DATABASE_URL", "").strip()
                or os.getenv("DATABASE_URL", "").strip()
            ),
            management_token=os.getenv("FASTCALL_MANAGEMENT_TOKEN", "").strip(),
            resolve_token=os.getenv("FASTCALL_RESOLVE_TOKEN", "").strip(),
            console_admin_actor_id=os.getenv("FASTCALL_CONSOLE_ADMIN_ACTOR_ID", "").strip(),
            console_admin_password_hash=os.getenv("FASTCALL_CONSOLE_ADMIN_PASSWORD_HASH", "").strip(),
            console_session_secret=os.getenv("FASTCALL_CONSOLE_SESSION_SECRET", "").strip(),
            console_origin=os.getenv("FASTCALL_CONSOLE_ORIGIN", "").strip(),
            collection_agent_ws_url=(
                os.getenv("COLLECTION_AGENT_WS_URL", "ws://127.0.0.1:8765/ws-v2").strip()
            ),
            collection_agent_http_url=(
                os.getenv("COLLECTION_AGENT_HTTP_URL", "http://127.0.0.1:8765").strip()
            ),
            adapter_internal_url=(
                os.getenv("FASTCALL_ADAPTER_INTERNAL_URL", "http://127.0.0.1:8767").strip()
            ),
            openapi_token=os.getenv("FASTCALL_OPENAPI_TOKEN", "").strip(),
            admin_token=os.getenv("FASTCALL_ADMIN_TOKEN", "").strip(),
            adapter_token=os.getenv("FASTCALL_ADAPTER_TOKEN", "").strip(),
            agent_token=os.getenv("FASTCALL_AGENT_TOKEN", "").strip(),
            media_token=os.getenv("FASTCALL_MEDIA_TOKEN", "").strip(),
            sip_enabled=_env_bool("FASTCALL_SIP_ENABLED", True),
            tenant_rbac_enabled=_env_bool("FASTCALL_TENANT_RBAC_ENABLED", False),
            tenant_creation_mode=os.getenv("FASTCALL_TENANT_CREATION_MODE", "disabled").strip(),
            tenant_allowlist=tuple(filter(None, (
                value.strip() for value in os.getenv("FASTCALL_TENANT_ALLOWLIST", "").split(",")
            ))),
            webhook_secret_refs=_webhook_secret_refs(),
            auto_routing_enabled=_env_bool("FASTCALL_AUTO_ROUTING_ENABLED", False),
        )

    def validate(self):
        if self.app_env not in SUPPORTED_ENVIRONMENTS:
            raise RuntimeError("APP_ENV must be one of: dev, test, prod")
        if not self.database_url.startswith("mysql+pymysql://"):
            raise RuntimeError("Fast-Call requires a MySQL PyMySQL database URL")
        tokens = [
            self.management_token, self.resolve_token, self.openapi_token,
            self.admin_token, self.adapter_token, self.agent_token, self.media_token,
        ]
        if any(not token for token in tokens):
            raise RuntimeError("All Fast-Call API tokens are required")
        if len(set(tokens)) != len(tokens):
            raise RuntimeError("All Fast-Call API tokens must be different")
        # console_admin_actor_id/password_hash 仅在 console_user 空表初始化时需要，
        # 由 lifespan 的 seed_console_owner 强制；表非空后这两个环境变量被忽略。
        if len(self.console_session_secret) < 32:
            raise RuntimeError("Console session secret must be at least 32 characters")
        if not self.sip_enabled:
            raise RuntimeError("SIP must be enabled")
        if self.tenant_creation_mode not in {"disabled", "test", "allowlist", "ga"}:
            raise RuntimeError("FASTCALL_TENANT_CREATION_MODE must be disabled, test, allowlist or ga")
        if self.tenant_creation_mode == "ga" and not self.tenant_rbac_enabled:
            raise RuntimeError("Tenant GA requires FASTCALL_TENANT_RBAC_ENABLED=true")
        if self.auto_routing_enabled and not self.tenant_rbac_enabled:
            raise RuntimeError("Automatic Trunk routing requires Tenant RBAC")
