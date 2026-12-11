import httpx

from fastcall_core.domain.errors import RobotConfigError


class AdapterHangupClient:
    def __init__(self, base_url, token, cell_router=None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.cell_router = cell_router

    async def hangup(self, call_id):
        base_url = self.cell_router.url_for_call(call_id) if self.cell_router else self.base_url
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            response = await client.post(
                f"{base_url}/internal/v1/calls/{call_id}/hangup",
                headers={"Authorization": f"Bearer {self.token}"},
            )
        if response.status_code != 200:
            raise RobotConfigError("ADAPTER_HANGUP_FAILED", "Adapter hangup request failed")
        return response.json()
