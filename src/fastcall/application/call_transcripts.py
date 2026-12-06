from fastcall_core.application.dto import new_id, utcnow
from fastcall_core.application.records import AuditEntry
from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE


class CallTranscriptUseCase:
    def __init__(self, uow, agent_client, scope=DEFAULT_TENANT_SCOPE):
        self.uow = uow
        self.agent_client = agent_client
        self.scope = scope

    async def execute(self, call_id, actor, role):
        try:
            call = self.uow.calls.get(call_id, self.scope.tenant_id)
            if call is None:
                raise RobotConfigError("OUTBOUND_CALL_NOT_FOUND", "Call not found")
            if role not in {"owner", "admin", "operator"}:
                raise RobotConfigError(
                    "CONSOLE_FORBIDDEN", "The current role cannot read call transcripts"
                )
            result = await self.agent_client.list_transcript_messages(call.id, self.scope)
            self.uow.audits.append(AuditEntry(
                id=new_id("audit"), actor=actor, action="call.transcript.read",
                object_type="outbound_call", object_id=call.id,
                app_version_id=None, config_hash=None,
                detail_json={
                    "message_count": result.get("message_count", 0),
                    "transcript_count": result.get("transcript_count", 0),
                    "truncated": bool(result.get("truncated")),
                },
                created_at=utcnow(),
            ))
            self.uow.commit()
            return result
        except Exception:
            self.uow.rollback()
            raise
