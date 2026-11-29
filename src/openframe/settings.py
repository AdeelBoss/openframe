"""Configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_DIR = PACKAGE_DIR.parent.parent

DEFAULT_DATABASE_URL = "postgresql+psycopg://openframe:openframe@127.0.0.1:15432/openframe"


def is_production() -> bool:
    """OPENFRAME_ENV=production: secrets come only from the platform (Modal secrets), never from a
    .env file, and the development defaults for tokens are refused."""
    return os.environ.get("OPENFRAME_ENV", "").strip().lower() == "production"


#: Development defaults. Fine on a laptop, never on the internet.
DEV_SECRETS = frozenset({"dev-token", "dev-browser-token"})


def require_secret(name: str, value: str) -> str:
    """In production, refuses a missing, default or short secret so the service won't start open."""
    if is_production() and (not value or value in DEV_SECRETS or len(value) < 24):
        raise RuntimeError(f"{name} must be set to a long random value (24+ characters) in production")
    return value


def load_dotenv(path: Path | None = None) -> None:
    """Reads KEY=value lines from the repository's .env into the environment, for local runs
    (``uv run ...``). Variables already set always win. Docker Compose reads .env by itself.
    Never in production: there, secrets come only from the platform."""
    if is_production():
        return
    path = path or REPO_DIR / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


load_dotenv()


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get("OPENFRAME_DATABASE_URL", DEFAULT_DATABASE_URL))
    admin_token: str = field(default_factory=lambda: os.environ.get("OPENFRAME_ADMIN_TOKEN", "dev-token"))
    public_url: str = field(default_factory=lambda: os.environ.get("OPENFRAME_PUBLIC_URL", "http://localhost:4000"))
    seed_demo: bool = field(default_factory=lambda: os.environ.get("OPENFRAME_SEED_DEMO", "0") == "1")
    snippet_path: Path = field(
        default_factory=lambda: Path(os.environ.get("OPENFRAME_SNIPPET_PATH", REPO_DIR / "snippet" / "of.js"))
    )
    #: Screenshots and other files. In Docker this is a volume.
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("OPENFRAME_DATA_DIR", REPO_DIR / "data")))
    #: Browser channel for local crawling, e.g. "msedge" on Windows. Empty means bundled Chromium.
    browser_channel: str | None = field(default_factory=lambda: os.environ.get("OPENFRAME_BROWSER_CHANNEL") or None)
    #: An exposure counts if its config version was live when it arrived, or ended at most this long
    #: before. Covers the snippet's 60 s config cache plus event flush delay.
    exposure_grace_seconds: int = 120
    #: Event batches per client IP per minute. Filtering, not security: see the blueprint.
    collect_rate_limit_per_minute: int = field(
        default_factory=lambda: int(os.environ.get("OPENFRAME_COLLECT_RATE_LIMIT", "600"))
    )
