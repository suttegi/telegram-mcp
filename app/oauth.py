"""A tiny single-user OAuth 2.1 authorization server for Claude's custom connector.

Claude registers itself (Dynamic Client Registration), sends you to /connect,
and you type CONNECT_PASSWORD there. Only then does Claude get a token.
Tokens are stored hashed in SQLite under DATA_DIR, so a restart keeps you connected.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import secrets
import sqlite3
import time
from urllib.parse import urlparse

from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .config import Settings

SCOPE = "telegram.read"
ACCESS_TTL = 60 * 60  # 1 hour
REFRESH_TTL = 60 * 60 * 24 * 30  # 30 days, rotated on every use
CODE_TTL = 5 * 60
PENDING_TTL = 10 * 60
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60

CLAUDE_CALLBACKS = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
}


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _redirect_allowed(uri: str, extra: frozenset[str]) -> bool:
    if uri in CLAUDE_CALLBACKS or uri in extra:
        return True
    parsed = urlparse(uri)
    # Claude Code uses a loopback redirect on a random port.
    return parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}


class Store:
    def __init__(self, path) -> None:
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        for table in ("clients", "pending", "codes", "access", "refresh"):
            self.db.execute(
                f"CREATE TABLE IF NOT EXISTS {table} (k TEXT PRIMARY KEY, v TEXT NOT NULL, exp REAL)"
            )
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def put(self, table: str, key: str, value: dict, exp: float | None) -> None:
        self.db.execute(
            f"INSERT OR REPLACE INTO {table} (k, v, exp) VALUES (?, ?, ?)", (key, json.dumps(value), exp)
        )

    def get(self, table: str, key: str) -> dict | None:
        row = self.db.execute(f"SELECT v, exp FROM {table} WHERE k = ?", (key,)).fetchone()
        if row is None:
            return None
        if row[1] is not None and row[1] < time.time():
            self.delete(table, key)
            return None
        return json.loads(row[0])

    def delete(self, table: str, key: str) -> None:
        self.db.execute(f"DELETE FROM {table} WHERE k = ?", (key,))

    def purge(self) -> None:
        now = time.time()
        for table in ("pending", "codes", "access", "refresh"):
            self.db.execute(f"DELETE FROM {table} WHERE exp IS NOT NULL AND exp < ?", (now,))


class PasswordOAuthProvider:
    """Implements mcp.server.auth.provider.OAuthAuthorizationServerProvider."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.store = Store(settings.oauth_db_path)
        self.store.purge()
        self._failures: list[float] = []

    # ---- clients (Dynamic Client Registration) ----
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = self.store.get("clients", client_id)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not _redirect_allowed(str(uri), self.s.extra_redirect_uris):
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description=f"Redirect URI not allowed on this server: {uri}",
                )
        self.store.put("clients", client_info.client_id, client_info.model_dump(mode="json"), None)

    # ---- authorization: send the browser to our password page ----
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not _redirect_allowed(str(params.redirect_uri), self.s.extra_redirect_uris):
            raise AuthorizeError(error="invalid_request", error_description="Redirect URI not allowed")
        req_id = secrets.token_urlsafe(24)
        self.store.put(
            "pending",
            req_id,
            {"client_id": client.client_id, "params": params.model_dump(mode="json")},
            time.time() + PENDING_TTL,
        )
        return f"{self.s.public_url}/connect?req={req_id}"

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        data = self.store.get("codes", _h(authorization_code))
        if not data or data["client_id"] != client.client_id:
            return None
        return AuthorizationCode.model_validate(data)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        self.store.delete("codes", _h(authorization_code.code))
        return self._issue(client.client_id)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        data = self.store.get("refresh", _h(refresh_token))
        if not data or data["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=data["client_id"], scopes=data["scopes"],
                            expires_at=data["expires_at"], resource=self.s.resource_url, subject="owner")

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        old = self.store.get("refresh", _h(refresh_token.token))
        if not old:
            raise TokenError(error="invalid_grant", error_description="Refresh token is no longer valid")
        self.store.delete("refresh", _h(refresh_token.token))
        if old.get("access_hash"):
            self.store.delete("access", old["access_hash"])
        return self._issue(client.client_id)

    async def load_access_token(self, token: str) -> AccessToken | None:
        if self.s.static_token and hmac.compare_digest(token.encode(), self.s.static_token.encode()):
            return AccessToken(token=token, client_id="static-token", scopes=[SCOPE],
                               resource=self.s.resource_url, subject="owner")
        data = self.store.get("access", _h(token))
        if not data:
            return None
        return AccessToken(token=token, client_id=data["client_id"], scopes=data["scopes"],
                           expires_at=data["expires_at"], resource=self.s.resource_url, subject="owner")

    async def revoke_token(self, token) -> None:
        for table in ("access", "refresh"):
            data = self.store.get(table, _h(token.token))
            if data:
                self.store.delete(table, _h(token.token))
                other = data.get("refresh_hash") or data.get("access_hash")
                if other:
                    self.store.delete("refresh" if table == "access" else "access", other)

    def _issue(self, client_id: str) -> OAuthToken:
        now = int(time.time())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        a_hash, r_hash = _h(access), _h(refresh)
        self.store.put("access", a_hash, {"client_id": client_id, "scopes": [SCOPE],
                                          "expires_at": now + ACCESS_TTL, "refresh_hash": r_hash},
                       now + ACCESS_TTL)
        self.store.put("refresh", r_hash, {"client_id": client_id, "scopes": [SCOPE],
                                           "expires_at": now + REFRESH_TTL, "access_hash": a_hash},
                       now + REFRESH_TTL)
        return OAuthToken(access_token=access, expires_in=ACCESS_TTL, scope=SCOPE, refresh_token=refresh)

    # ---- the /connect page ----
    def _locked(self) -> bool:
        cutoff = time.time() - LOCKOUT_SECONDS
        self._failures = [t for t in self._failures if t > cutoff]
        return len(self._failures) >= MAX_FAILURES

    async def connect_page(self, request: Request) -> Response:
        if request.method == "GET":
            req_id = request.query_params.get("req", "")
            pending = self.store.get("pending", req_id)
            if not pending:
                return _page("Ссылка устарела", "<p>Начните подключение в Claude заново.</p>", 400)
            return _page("Подключение Claude к Telegram", _form(req_id, pending, None))

        form = await request.form()
        req_id = str(form.get("req", ""))
        pending = self.store.get("pending", req_id)
        if not pending:
            return _page("Ссылка устарела", "<p>Начните подключение в Claude заново.</p>", 400)
        params = AuthorizationParams.model_validate(pending["params"])

        if form.get("action") == "deny":
            self.store.delete("pending", req_id)
            return RedirectResponse(
                construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state),
                status_code=302,
            )

        if self._locked():
            return _page("Слишком много попыток", "<p>Подождите 15 минут и попробуйте снова.</p>", 429)

        password = str(form.get("password", ""))
        if not hmac.compare_digest(password.encode(), self.s.connect_password.encode()):
            self._failures.append(time.time())
            await asyncio.sleep(1.0)
            return _page("Подключение Claude к Telegram", _form(req_id, pending, "Неверный пароль."), 401)

        self._failures.clear()
        self.store.delete("pending", req_id)
        code = secrets.token_urlsafe(32)
        auth_code = AuthorizationCode(
            code=code,
            scopes=[SCOPE],
            expires_at=time.time() + CODE_TTL,
            client_id=pending["client_id"],
            code_challenge=params.code_challenge,
            redirect_uri=AnyUrl(str(params.redirect_uri)),
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.s.resource_url,
            subject="owner",
        )
        self.store.put("codes", _h(code), auth_code.model_dump(mode="json"), auth_code.expires_at)
        return RedirectResponse(
            construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), status_code=302
        )


def _form(req_id: str, pending: dict, error: str | None) -> str:
    redirect = str(pending["params"].get("redirect_uri", ""))
    host = html.escape(urlparse(redirect).hostname or redirect)
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""
<p>Приложение просит доступ <b>только на чтение</b> к вашему Telegram через этот сервер.</p>
<p>После входа вы вернётесь на: <b>{host}</b>. Если вы не начинали подключение сами, нажмите «Отказать».</p>
{err}
<form method="post" action="/connect">
  <input type="hidden" name="req" value="{html.escape(req_id)}">
  <label>Пароль подключения (CONNECT_PASSWORD)<br>
  <input type="password" name="password" autocomplete="current-password" autofocus></label>
  <div class="row">
    <button type="submit" name="action" value="allow">Разрешить</button>
    <button type="submit" name="action" value="deny" class="secondary">Отказать</button>
  </div>
</form>"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:440px;margin:48px auto;padding:0 16px;line-height:1.45}}
input[type=password]{{width:100%;padding:10px;margin:8px 0 16px;font-size:16px;box-sizing:border-box}}
.row{{display:flex;gap:8px}} button{{padding:10px 16px;font-size:16px;cursor:pointer}}
.secondary{{background:none;border:1px solid #999}} .err{{color:#b00020}}</style></head>
<body><h2>{html.escape(title)}</h2>{body}</body></html>"""
    return HTMLResponse(
        doc,
        status_code=status,
        headers={
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https: http://localhost:* http://127.0.0.1:*",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )
