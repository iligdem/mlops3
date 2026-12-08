import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("APP_DATABASE_URL", "postgresql://nimbus:nimbus@127.0.0.1:1/nimbus_app")
os.environ.setdefault("APP_CONFIG", str(ROOT / "config" / "baseline.yaml"))
os.environ.setdefault("DOMAIN_TOKENS", "token-alice=alice,token-anton=anton,token-olga=olga,token-boris=boris")
