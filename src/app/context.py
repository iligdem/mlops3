"""Trusted caller context.

Identity (user_id, tenant_id, role) is resolved by the domain service from the
bearer token. Nothing here is hardcoded and nothing can be supplied by the model.
"""

from dataclasses import dataclass

import httpx
from fastapi import HTTPException

from .config import settings


@dataclass(frozen=True)
class UserContext:
    user_id: str
    tenant_id: str
    role: str
    domain_token: str


async def resolve_context(client: httpx.AsyncClient, authorization: str | None) -> UserContext:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        resp = await client.get(
            f"{settings.domain_base_url}/v1/me",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"identity service unavailable: {exc}") from exc
    if resp.status_code in (401, 403):
        raise HTTPException(401, "unknown token")
    if resp.status_code != 200:
        raise HTTPException(503, f"identity service error: {resp.status_code}")
    data = resp.json()
    return UserContext(
        user_id=data["user_id"],
        tenant_id=data["tenant_id"],
        role=data["role"],
        domain_token=token,
    )
