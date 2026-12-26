"""Private runtime parameters; the bundled fixture is only for offline tests."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).parent
ENV = "HBT_RUNTIME_CONFIG"


def private_path(relative):
    config = os.environ.get(ENV)
    return (Path(config).resolve().parent if config else ROOT / "fixtures") / relative


def require_private_config():
    if (not os.environ.get(ENV) or not Path(os.environ[ENV]).is_file() or
            Path(os.environ[ENV]).resolve().is_relative_to(ROOT / "fixtures")):
        raise SystemExit("Private runtime configuration required; no requests")


def load():
    path = Path(os.environ[ENV]) if os.environ.get(ENV) else ROOT / "fixtures/synthetic-config.json"
    return json.loads(path.read_text(encoding="utf-8"))


CONFIG = load()
