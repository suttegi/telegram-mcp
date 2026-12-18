"""Settings, read only from environment variables (.env on the server)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, default)
    if value is not None:
        value = value.strip()
    return value or None


def _fail(message: str) -> None:
    print(f"[config] {message}", file=sys.stderr)
    raise SystemExit(2)


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    data_dir: Path
    public_url: str
    connect_password: str
    static_token: str | None
    display_tz: ZoneInfo
    exclude_chats: frozenset[int] = field(default_factory=frozenset)
    extra_redirect_uris: frozenset[str] = field(default_factory=frozenset)
    max_download_bytes: int = 20 * 1024 * 1024
    max_upload_bytes: int = 20 * 1024 * 1024
    host: str = "0.0.0.0"
    port: int = 8000

    @property
    def resource_url(self) -> str:
        return f"{self.public_url}/mcp"

    @property
    def session_path(self) -> Path:
        # Telethon adds ".session" to this name.
        return self.data_dir / "telegram"

    @property
    def oauth_db_path(self) -> Path:
        return self.data_dir / "oauth.sqlite3"

    @property
    def public_host(self) -> str:
        return self.public_url.split("://", 1)[1].split("/", 1)[0]


def load_telegram_only() -> tuple[int, str, Path]:
    """What login.py needs: Telegram app keys and where to keep the session."""
    api_id = _env("TG_API_ID")
    api_hash = _env("TG_API_HASH")
    if not api_id or not api_id.isdigit():
        _fail("TG_API_ID is missing or not a number. Put it in .env (from my.telegram.org).")
    if not api_hash or len(api_hash) < 16:
        _fail("TG_API_HASH is missing. Put it in .env (from my.telegram.org).")
    data_dir = Path(_env("DATA_DIR", "/data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return int(api_id), api_hash, data_dir


def load_settings() -> Settings:
    api_id, api_hash, data_dir = load_telegram_only()

    public_url = _env("PUBLIC_URL")
    if not public_url or not public_url.startswith("https://"):
        _fail("PUBLIC_URL must be the https address of this server, e.g. https://tg.example.com")
    public_url = public_url.rstrip("/")
    if public_url.endswith("/mcp"):
        public_url = public_url[: -len("/mcp")]

    password = _env("CONNECT_PASSWORD")
    if not password or len(password) < 12:
        _fail("CONNECT_PASSWORD must be at least 12 characters.")

    static_token = _env("STATIC_TOKEN")
    if static_token and len(static_token) < 32:
        _fail("STATIC_TOKEN, if set, must be at least 32 characters.")

    tz_name = _env("DISPLAY_TZ", "Asia/Almaty")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        _fail(f"DISPLAY_TZ '{tz_name}' is not a known time zone.")

    exclude: set[int] = set()
    for part in (_env("TG_EXCLUDE_CHATS") or "").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.lstrip("-").isdigit():
            _fail(f"TG_EXCLUDE_CHATS: '{part}' is not a numeric chat id.")
        exclude.add(int(part))

    extra_redirects = {
        u.strip() for u in (_env("EXTRA_REDIRECT_URIS") or "").split(",") if u.strip()
    }

    max_mb_raw = _env("MAX_DOWNLOAD_MB", "20")
    try:
        max_mb = float(max_mb_raw)
    except ValueError:
        max_mb = -1
    if not 0 < max_mb <= 2000:
        _fail(f"MAX_DOWNLOAD_MB '{max_mb_raw}' must be a number of megabytes between 0 and 2000.")

    max_up_raw = _env("MAX_UPLOAD_MB", "20")
    try:
        max_up = float(max_up_raw)
    except ValueError:
        max_up = -1
    if not 0 < max_up <= 2000:
        _fail(f"MAX_UPLOAD_MB '{max_up_raw}' must be a number of megabytes between 0 and 2000.")

    port = _env("PORT", "8000")
    return Settings(
        api_id=api_id,
        api_hash=api_hash,
        data_dir=data_dir,
        public_url=public_url,
        connect_password=password,
        static_token=static_token,
        display_tz=tz,
        exclude_chats=frozenset(exclude),
        extra_redirect_uris=frozenset(extra_redirects),
        max_download_bytes=int(max_mb * 1024 * 1024),
        max_upload_bytes=int(max_up * 1024 * 1024),
        host=_env("HOST", "0.0.0.0"),
        port=int(port),
    )
