"""Shared bootstrap for host-run scripts: load .env, set defaults, add src to path."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass

user = os.environ.get("POSTGRES_USER", "nimbus")
password = os.environ.get("POSTGRES_PASSWORD", "nimbus")
os.environ.setdefault(
    "APP_DATABASE_URL",
    f"postgresql://{user}:{password}@127.0.0.1:55432/nimbus_app",
)
os.environ.setdefault("DOMAIN_BASE_URL", "http://127.0.0.1:18001")
# Host-run scripts always talk to the host Ollama instance, regardless of .env
# (the .env value points at the docker-compose Ollama service instead).
os.environ["EMBEDDING_BASE_URL"] = os.environ.get(
    "EMBEDDING_BASE_URL_HOST", "http://127.0.0.1:11435"
)
os.environ.setdefault(
    "APP_CONFIG",
    str(ROOT / "config" / f"{os.environ.get('APP_CONFIG_NAME', 'baseline')}.yaml"),
)
os.environ.setdefault(
    "DOMAIN_TOKENS",
    "token-alice=alice,token-anton=anton,token-olga=olga,token-boris=boris",
)

if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
