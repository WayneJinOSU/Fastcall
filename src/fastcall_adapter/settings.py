import os
import re
from dataclasses import dataclass

from fastcall_core.domain.calls import DEFAULT_CELL_ID
from fastcall_core.domain.cells import is_valid_cell_dispatch_url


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


@dataclass(frozen=True)
class Settings:
    app_env: str
    database_url: str
    collection_agent_ws_url: str = "ws://127.0.0.1:8765/ws-v2"
    collection_agent_http_url: str = "http://127.0.0.1:8765"
    admin_token: str = ""
    adapter_token: str = ""
    agent_token: str = ""
    media_token: str = ""
    freeswitch_dial_mode: str = "gateway"
    freeswitch_echo_cancel_tail_samples: int = 1600
    sip_enabled: bool = True
    cell_id: str = DEFAULT_CELL_ID
    cell_dispatch_url: str = "http://127.0.0.1:8767"
    cell_max_concurrent: int = 50
    cell_heartbeat_seconds: int = 5
    cell_drain_timeout_seconds: int = 240

    @classmethod
    def from_env(cls):
        return cls(
            app_env=os.getenv("APP_ENV", "").strip(),
            database_url=(
                os.getenv("FASTCALL_DATABASE_URL", "").strip()
                or os.getenv("DATABASE_URL", "").strip()
            ),
            collection_agent_ws_url=(
                os.getenv("COLLECTION_AGENT_WS_URL", "ws://127.0.0.1:8765/ws-v2").strip()
            ),
            collection_agent_http_url=(
                os.getenv("COLLECTION_AGENT_HTTP_URL", "http://127.0.0.1:8765").strip()
            ),
            admin_token=os.getenv("FASTCALL_ADMIN_TOKEN", "").strip(),
            adapter_token=os.getenv("FASTCALL_ADAPTER_TOKEN", "").strip(),
            agent_token=os.getenv("FASTCALL_AGENT_TOKEN", "").strip(),
            media_token=os.getenv("FASTCALL_MEDIA_TOKEN", "").strip(),
            freeswitch_dial_mode=os.getenv("FREESWITCH_DIAL_MODE", "gateway").strip(),
            freeswitch_echo_cancel_tail_samples=int(
                os.getenv("FREESWITCH_ECHO_CANCEL_TAIL_SAMPLES", "1600")
            ),
            sip_enabled=_env_bool("FASTCALL_SIP_ENABLED", True),
            cell_id=os.getenv("FASTCALL_CELL_ID", DEFAULT_CELL_ID).strip(),
            cell_dispatch_url=os.getenv(
                "FASTCALL_CELL_DISPATCH_URL", "http://127.0.0.1:8767"
            ).strip().rstrip("/"),
            cell_max_concurrent=int(os.getenv(
                "FASTCALL_CELL_MAX_CONCURRENT", os.getenv("FASTCALL_GLOBAL_MAX_CONCURRENT", "50")
            )),
            cell_heartbeat_seconds=int(os.getenv("FASTCALL_CELL_HEARTBEAT_SECONDS", "5")),
            cell_drain_timeout_seconds=int(os.getenv("FASTCALL_CELL_DRAIN_TIMEOUT_SECONDS", "240")),
        )

    def validate(self):
        if self.app_env not in SUPPORTED_ENVIRONMENTS:
            raise RuntimeError("APP_ENV must be one of: dev, test, prod")
        if not self.database_url.startswith("mysql+pymysql://"):
            raise RuntimeError("Fast-Call Adapter requires a MySQL PyMySQL database URL")
        tokens = [self.admin_token, self.adapter_token, self.agent_token, self.media_token]
        if any(not token for token in tokens):
            raise RuntimeError("All Fast-Call Adapter API tokens are required")
        if len(set(tokens)) != len(tokens):
            raise RuntimeError("All Fast-Call Adapter API tokens must be different")
        if not self.sip_enabled:
            raise RuntimeError("SIP must be enabled")
        if self.freeswitch_echo_cancel_tail_samples < 0:
            raise RuntimeError("FREESWITCH_ECHO_CANCEL_TAIL_SAMPLES must be non-negative")
        if self.app_env == "prod" and self.freeswitch_dial_mode != "gateway":
            raise RuntimeError("FREESWITCH_DIAL_MODE must be gateway when APP_ENV=prod")
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", self.cell_id):
            raise RuntimeError("FASTCALL_CELL_ID must be a stable lowercase Cell identifier")
        if not is_valid_cell_dispatch_url(self.cell_dispatch_url):
            raise RuntimeError("FASTCALL_CELL_DISPATCH_URL must be a valid HTTP URL")
        if self.cell_max_concurrent <= 0 or self.cell_heartbeat_seconds <= 0:
            raise RuntimeError("Cell capacity and heartbeat interval must be positive")
        if self.cell_drain_timeout_seconds <= 0:
            raise RuntimeError("FASTCALL_CELL_DRAIN_TIMEOUT_SECONDS must be positive")


def result_changed_events_enabled():
    value = os.getenv("FASTCALL_WEBHOOK_ENABLE_RESULT_CHANGED", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}
