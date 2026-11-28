"""OIDC and route isolation for the separately deployed cloud workspace."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from react_agent.apps.docs_troubleshoot.cloud_database import CloudDatabase
from react_agent.apps.docs_troubleshoot.personal_sqlite_store import initialize_cloud_schema

COOKIE = "__Host-work-assistant"
SESSION_SECONDS = 8 * 60 * 60
PUBLIC_PATHS = {"/", "/ui", "/v1/ui", "/health", "/v1/health", "/v1/workspace",
                "/auth/login", "/auth/callback"}


@dataclass(frozen=True)
class CloudSettings:
    database: CloudDatabase
    origin: str
    issuer: str
    client_id: str
    client_secret: str
    cookie_secret: str

    @classmethod
    def from_env(cls):
        settings = cls(
            CloudDatabase(os.environ["WORK_ASSISTANT_CLOUD_DATABASE_URL"]),
            os.environ["WORK_ASSISTANT_CLOUD_ORIGIN"].rstrip("/"),
            os.environ["WORK_ASSISTANT_OIDC_ISSUER"],
            os.environ["WORK_ASSISTANT_OIDC_CLIENT_ID"],
            os.environ["WORK_ASSISTANT_OIDC_CLIENT_SECRET"],
            os.environ["WORK_ASSISTANT_COOKIE_SECRET"],
        )
        origin = urlsplit(settings.origin)
        issuer = urlsplit(settings.issuer)
        if (origin.scheme != "https" or not origin.hostname or origin.path or origin.query
                or origin.fragment or origin.username or issuer.scheme != "https"
                or not issuer.hostname or issuer.username or len(settings.cookie_secret) < 32):
            raise RuntimeError("Cloud requires an HTTPS origin and issuer and a 32-character cookie secret")
        return settings


def cloud_business_path(path: str) -> bool:
    return (path in {"/v1/info", "/v1/teams", "/auth/logout"}
            or path.startswith(("/v1/docs/personal/", "/v1/teams/")))


def error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def initialize(settings: CloudSettings) -> None:
    from react_agent.server.team_knowledge import TEAM_SCHEMA
    from react_agent.server.team_collections import COLLECTION_SCHEMA

    with settings.database.connect() as connection:
        connection.execute("SELECT pg_advisory_xact_lock(1265394107)")
        initialize_cloud_schema(connection)
        connection.execute(TEAM_SCHEMA)
        connection.execute(COLLECTION_SCHEMA)


def _hash_token(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def lookup_user(settings: CloudSettings, token: str | None) -> dict | None:
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    with settings.database.connect() as connection:
        return connection.execute(
            """SELECT u.id, u.name, u.email FROM cloud_signins s JOIN cloud_users u ON u.id = s.user_id
               WHERE s.token_hash = %s AND s.expires_at > now()""",
            (_hash_token(token),),
        ).fetchone()


def start_session(settings: CloudSettings, claims: dict) -> str:
    token = secrets.token_urlsafe(32)
    subject = claims["sub"]
    email = claims["email"].strip().lower()
    name = str(claims.get("name") or email)[:160]
    with settings.database.connect() as connection:
        user = connection.execute(
            """INSERT INTO cloud_users (id, issuer, subject, name, email)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (issuer, subject) DO UPDATE SET name = EXCLUDED.name, email = EXCLUDED.email
               RETURNING id""",
            ("oidc_" + uuid4().hex, settings.issuer, subject, name, email),
        ).fetchone()
        connection.execute("DELETE FROM cloud_signins WHERE user_id = %s AND expires_at <= now()", (user["id"],))
        connection.execute(
            """INSERT INTO cloud_signins (token_hash, user_id, expires_at)
               VALUES (%s, %s, now() + %s * interval '1 second')""",
            (_hash_token(token), user["id"], SESSION_SECONDS),
        )
    return token


def revoke(settings: CloudSettings, token: str) -> None:
    with settings.database.connect() as connection:
        connection.execute("DELETE FROM cloud_signins WHERE token_hash = %s", (_hash_token(token),))


def install_oidc(api, settings: CloudSettings):
    from authlib.integrations.base_client.errors import OAuthError
    from authlib.integrations.starlette_client import OAuth
    from joserfc.errors import JoseError
    from authlib.integrations.httpx_client._compat import httpx2
    from psycopg import IntegrityError
    from starlette.middleware.sessions import SessionMiddleware

    # OAuth state, nonce, and PKCE verifier expire separately from app sessions.
    api.add_middleware(SessionMiddleware, secret_key=settings.cookie_secret,
                       session_cookie="__Host-work-assistant-oidc", https_only=True, max_age=600)
    oauth = OAuth()
    client = oauth.register(
        "enterprise", client_id=settings.client_id, client_secret=settings.client_secret,
        server_metadata_url=settings.issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
    )

    @api.get("/auth/login")
    async def login(request: Request):
        try:
            return await client.authorize_redirect(request, settings.origin + "/auth/callback")
        except (OAuthError, httpx2.HTTPError):
            return error(502, "oidc_unavailable", "企业登录暂时不可用。")

    @api.get("/auth/callback")
    async def callback(request: Request):
        try:
            token = await client.authorize_access_token(request)
        except (OAuthError, JoseError, httpx2.HTTPError, ValueError):
            return error(401, "oidc_login_failed", "企业登录未完成，请重新登录。")
        claims = (token.get("userinfo") or {}) if token.get("id_token") else {}
        email = claims.get("email")
        if (claims.get("iss") != settings.issuer or not claims.get("sub")
                or not isinstance(email, str) or not 0 < len(email) <= 254
                or claims.get("email_verified") is not True):
            return error(403, "oidc_identity_invalid", "企业登录需要已验证的邮箱。")
        try:
            session_token = await run_in_threadpool(start_session, settings, claims)
        except IntegrityError:
            return error(409, "oidc_email_conflict", "该邮箱已绑定到另一个企业身份。")
        request.session.clear()
        response = RedirectResponse("/ui", status_code=303)
        response.set_cookie(COOKIE, session_token, secure=True, httponly=True,
                            samesite="lax", max_age=SESSION_SECONDS, path="/")
        return response

    @api.post("/auth/logout")
    async def logout(request: Request):
        await run_in_threadpool(revoke, settings, request.cookies[COOKIE])
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return response


def create_cloud_app():
    from react_agent.server.fastapi_app import create_app

    return create_app(cloud=CloudSettings.from_env())
