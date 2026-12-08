import os


def parse_tokens(raw: str | None) -> dict[str, str]:
    """Parse 'token=user_id,token2=user_id2' into a mapping."""
    if not raw:
        return {
            "token-alice": "alice",
            "token-anton": "anton",
            "token-olga": "olga",
            "token-boris": "boris",
        }
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        token, user = part.split("=", 1)
        out[token.strip()] = user.strip()
    return out
