import httpx

from fastcall_core.domain.errors import RobotConfigError


class AdapterReviewClient:
    def __init__(self, base_url, admin_token, cell_router=None):
        self.base_url = base_url.rstrip("/")
        self.admin_token = admin_token
        self.cell_router = cell_router

    async def review(self, call_id, payload, actor):
        base_url = self.cell_router.url_for_call(call_id) if self.cell_router else self.base_url
        try:
            async with httpx.AsyncClient(
                trust_env=False, timeout=15, follow_redirects=False
            ) as client:
                return await client.post(
                    f"{base_url}/adminapi/v1/calls/{call_id}/review",
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {self.admin_token}",
                        "X-Actor-Id": actor,
                    },
                )
        except httpx.TimeoutException as error:
            raise RobotConfigError(
                "ADMIN_REVIEW_TIMEOUT", "Adapter review request timed out"
            ) from error
        except httpx.HTTPError as error:
            raise RobotConfigError(
                "ADMIN_REVIEW_UNAVAILABLE", "Adapter review request failed"
            ) from error
