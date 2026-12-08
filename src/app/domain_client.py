"""HTTP client for the domain service. The identity token is always taken from
the trusted UserContext, never from model output."""

import httpx

from .config import settings
from .context import UserContext


class DomainError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail

    @property
    def retryable(self) -> bool:
        return self.status in {0, 429, 500, 502, 503, 504}


class DomainClient:
    def __init__(self, client: httpx.AsyncClient):
        self._client = client

    async def _request(self, method: str, path: str, ctx: UserContext, extra_headers: dict | None = None, **kwargs):
        headers = {"Authorization": f"Bearer {ctx.domain_token}"}
        if extra_headers:
            headers.update(extra_headers)
        try:
            resp = await self._client.request(
                method,
                f"{settings.domain_base_url}{path}",
                headers=headers,
                timeout=settings.domain_timeout_s,
                **kwargs,
            )
        except httpx.TimeoutException as exc:
            raise DomainError(0, f"domain timeout: {exc}") from exc
        except httpx.HTTPError as exc:
            raise DomainError(0, f"domain connection error: {exc}") from exc
        if resp.status_code >= 400:
            raise DomainError(resp.status_code, resp.text)
        return resp.json()

    async def account(self, ctx: UserContext) -> dict:
        return await self._request("GET", "/v1/account", ctx)

    async def service_status(self, ctx: UserContext, service_id: str, region: str | None = None) -> dict:
        params = {"service_id": service_id}
        if region:
            params["region"] = region
        return await self._request("GET", "/v1/service_status", ctx, params=params)

    async def get_ticket(self, ctx: UserContext, ticket_id: str) -> dict:
        return await self._request("GET", f"/v1/tickets/{ticket_id}", ctx)

    async def create_ticket(self, ctx: UserContext, payload: dict, idempotency_key: str) -> dict:
        return await self._request(
            "POST",
            "/v1/tickets",
            ctx,
            json=payload,
            extra_headers={
                "Idempotency-Key": idempotency_key,
                "Content-Type": "application/json",
            },
        )