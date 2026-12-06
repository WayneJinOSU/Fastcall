import httpx

from fastcall_core.domain.errors import RobotConfigError
from fastcall_core.domain.tenancy import DEFAULT_TENANT_SCOPE


class AgentReportClient:
    def __init__(self, base_url, agent_token):
        self.base_url = base_url.rstrip("/")
        self.agent_token = agent_token

    async def list_records(self, filters, scope=DEFAULT_TENANT_SCOPE):
        return await self._get(
            "/internal/v1/call-records", params=self._scoped(filters, scope)
        )

    async def get_summary(self, filters, scope=DEFAULT_TENANT_SCOPE):
        return await self._get(
            "/internal/v1/call-records/summary", params=self._scoped(filters, scope)
        )

    async def get_daily(self, filters, scope=DEFAULT_TENANT_SCOPE):
        return await self._get(
            "/internal/v1/call-records/daily", params=self._scoped(filters, scope)
        )

    async def get_facets(self, scope=DEFAULT_TENANT_SCOPE):
        return await self._get(
            "/internal/v1/call-records/facets", params=self._scoped({}, scope)
        )

    async def list_unassigned(self, filters):
        return await self._get("/internal/v1/unassigned-call-records", params=filters)

    async def list_transcript_messages(self, call_uuid, scope=DEFAULT_TENANT_SCOPE):
        return await self._get(
            "/internal/v1/call-transcripts",
            params=self._scoped({"call_uuid": call_uuid}, scope),
        )

    async def get_record(self, record_id, scope=DEFAULT_TENANT_SCOPE):
        return await self._get(
            f"/internal/v1/call-records/{record_id}", params=self._scoped({}, scope)
        )

    @staticmethod
    def _scoped(filters, scope):
        return {
            **filters,
            "organization_id": scope.organization_id,
            "tenant_id": scope.tenant_id,
        }

    async def _get(self, path, params=None):
        try:
            async with httpx.AsyncClient(
                trust_env=False, timeout=10, follow_redirects=False
            ) as client:
                response = await client.get(
                    f"{self.base_url}{path}",
                    params={
                        key: value for key, value in (params or {}).items()
                        if value not in (None, "")
                    },
                    headers={"Authorization": f"Bearer {self.agent_token}"},
                )
        except httpx.TimeoutException as error:
            raise RobotConfigError(
                "AGENT_REPORT_TIMEOUT", "Agent report request timed out"
            ) from error
        except httpx.HTTPError as error:
            raise RobotConfigError(
                "AGENT_REPORT_UNAVAILABLE", "Agent report request failed"
            ) from error
        if response.status_code == 404:
            raise RobotConfigError("AGENT_CALL_NOT_FOUND", "Agent call record not found")
        if response.status_code != 200:
            raise RobotConfigError(
                "AGENT_REPORT_UNAVAILABLE", "Agent report request failed"
            )
        return response.json()
