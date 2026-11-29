
import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def load_environment(path):
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


@dataclass(frozen=True)
class Settings:
    private: Path
    bind: str
    port: int
    public_url: str
    password: str
    dispatch_token: str
    schedule: str
    daily_time: str
    timezone: str

    @classmethod
    def load(cls):
        private = Path(os.getenv("AGENT_PRIVATE_DIR", ROOT / ".private")).resolve()
        get = os.getenv
        port = int(get("AGENT_PORT", "8765"))
        bind = get("AGENT_BIND", "127.0.0.1")
        url = get("AGENT_PUBLIC_URL", f"http://localhost:{port}").rstrip("/")
        parsed = urlsplit(url)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        password = get("AGENT_PASSWORD", "")
        dispatch = get("AGENT_DISPATCH_TOKEN", "")
        schedule = get("AGENT_SCHEDULE", "local")
        if not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username:
            raise ValueError("AGENT_PUBLIC_URL must be the service origin, without a path.")
        if parsed.scheme not in {"http", "https"} or (not local and parsed.scheme != "https"):
            raise ValueError("A remotely reachable AGENT_PUBLIC_URL must use HTTPS.")
        if (not local or bind not in {"127.0.0.1", "::1", "localhost"}) and len(password) < 16:
            raise ValueError("Remote access requires AGENT_PASSWORD of at least 16 characters.")
        if schedule not in {"local", "github", "manual"}:
            raise ValueError("AGENT_SCHEDULE must be local, github or manual.")
        if schedule == "github" and (local or len(dispatch) < 24):
            raise ValueError("GitHub dispatch requires a remote HTTPS origin and a 24-character token.")
        return cls(private, bind, port, url, password, dispatch, schedule,
                   get("AGENT_DAILY_TIME", "19:15"), get("AGENT_TIMEZONE", "Asia/Kolkata"))
