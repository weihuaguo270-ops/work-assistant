"""Enterprise team membership and retained legacy snapshot schema."""

from __future__ import annotations

import hashlib
import secrets
from contextlib import contextmanager
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from react_agent.apps.docs_troubleshoot.cloud_database import database
from react_agent.server.cloud_workspace import error

TEAM_SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_users (
    id TEXT PRIMARY KEY, issuer TEXT NOT NULL, subject TEXT NOT NULL,
    name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, UNIQUE (issuer, subject)
);
CREATE TABLE IF NOT EXISTS cloud_signins (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES cloud_users,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS cloud_chat_records (
    actor_id TEXT NOT NULL REFERENCES cloud_users, record_id TEXT NOT NULL, payload JSONB NOT NULL,
    PRIMARY KEY (actor_id, record_id)
);
CREATE TABLE IF NOT EXISTS cloud_teams (
    id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cloud_members (
    team_id TEXT NOT NULL REFERENCES cloud_teams, member_id TEXT NOT NULL REFERENCES cloud_users,
    role TEXT NOT NULL CHECK (role IN ('admin','member')), activity_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (team_id, member_id)
);
ALTER TABLE cloud_members ADD COLUMN IF NOT EXISTS can_publish BOOLEAN NOT NULL DEFAULT TRUE;
CREATE TABLE IF NOT EXISTS cloud_team_invitations (
    code_hash TEXT PRIMARY KEY, id TEXT NOT NULL UNIQUE,
    team_id TEXT NOT NULL REFERENCES cloud_teams,
    created_by TEXT NOT NULL REFERENCES cloud_users,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), expires_at TIMESTAMPTZ NOT NULL,
    can_publish BOOLEAN NOT NULL DEFAULT TRUE,
    used_by TEXT REFERENCES cloud_users, used_at TIMESTAMPTZ, revoked_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS cloud_team_invitations_team ON cloud_team_invitations (team_id);
CREATE TABLE IF NOT EXISTS cloud_publications (
    id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES cloud_teams,
    owner_id TEXT NOT NULL REFERENCES cloud_users, revision INTEGER NOT NULL,
    source_document_id TEXT, source_revision INTEGER, snapshot JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), UNIQUE (team_id, id),
    UNIQUE (team_id, owner_id, source_document_id)
);
CREATE TABLE IF NOT EXISTS cloud_favorites (
    team_id TEXT NOT NULL, member_id TEXT NOT NULL, publication_id TEXT NOT NULL,
    PRIMARY KEY (team_id, member_id, publication_id),
    FOREIGN KEY (team_id, member_id) REFERENCES cloud_members ON DELETE CASCADE,
    FOREIGN KEY (team_id, publication_id) REFERENCES cloud_publications (team_id, id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS cloud_activity (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, team_id TEXT NOT NULL,
    member_id TEXT NOT NULL, publication_id TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now(),
    action TEXT NOT NULL CHECK (action IN ('open','favorite')),
    FOREIGN KEY (team_id, member_id) REFERENCES cloud_members ON DELETE CASCADE,
    FOREIGN KEY (team_id, publication_id) REFERENCES cloud_publications (team_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS cloud_activity_team_date ON cloud_activity (team_id, at);
"""

router = APIRouter(prefix="/v1/teams")
EXPORT_FORMAT = "work-assistant.document.v1"


class TeamError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


async def team_error_handler(_request, exc: TeamError):
    return error(exc.status, exc.code, exc.message)


def missing():
    return TeamError(404, "not_found", "团队或共享文档不可用。")


def actor(request: Request) -> str:
    return request.state.cloud_user["id"]


@contextmanager
def team_access(request: Request, team: str, *, write=False, admin=False):
    with database.get().connect() as connection:
        lock = "FOR UPDATE" if write else "FOR SHARE"
        row = connection.execute(
            "SELECT id FROM cloud_teams WHERE id = %s " + lock, (team,)
        ).fetchone()
        if row is None:
            raise missing()
        member = connection.execute(
            "SELECT role, activity_enabled, can_publish FROM cloud_members WHERE team_id = %s AND member_id = %s",
            (team, actor(request)),
        ).fetchone()
        if member is None:
            raise missing()
        if admin and member["role"] != "admin":
            raise TeamError(403, "forbidden", "仅团队管理员可执行此操作。")
        yield connection, member


class TeamCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class InvitationCreate(BaseModel):
    can_publish: bool = Field(default=True, strict=True)


class InvitationRedeem(BaseModel):
    code: str = Field(min_length=1, max_length=128)


class MemberUpdate(BaseModel):
    role: Literal["admin", "member"] | None = None
    can_publish: bool | None = Field(default=None, strict=True)


@router.get("")
def teams(request: Request):
    with database.get().connect() as connection:
        rows = connection.execute(
            """SELECT t.id, t.name, m.role, (m.role = 'admin' OR m.can_publish) AS can_publish
               FROM cloud_teams t JOIN cloud_members m ON t.id = m.team_id
               WHERE m.member_id = %s ORDER BY t.name, t.id""",
            (actor(request),),
        ).fetchall()
    return {"teams": rows}


@router.post("", status_code=201)
def create_team(body: TeamCreate, request: Request):
    team = {"id": uuid4().hex, "name": body.name.strip(), "role": "admin", "can_publish": True}
    if not team["name"]:
        raise TeamError(422, "invalid_request", "请输入团队名称。")
    with database.get().connect() as connection:
        connection.execute(
            "INSERT INTO cloud_teams (id, name) VALUES (%s, %s)", (team["id"], team["name"])
        )
        connection.execute(
            "INSERT INTO cloud_members (team_id, member_id, role) VALUES (%s, %s, 'admin')",
            (team["id"], actor(request)),
        )
    return team


@router.get("/{team}/members")
def members(team: str, request: Request):
    with team_access(request, team) as (connection, _):
        rows = connection.execute(
            """SELECT u.id, u.name, u.email, m.role, (m.role = 'admin' OR m.can_publish) AS can_publish
               FROM cloud_members m JOIN cloud_users u ON u.id=m.member_id
               WHERE m.team_id = %s ORDER BY u.name, u.id""",
            (team,),
        ).fetchall()
    return {"members": rows}


@router.post("/join")
def join_team(body: InvitationRedeem, request: Request):
    digest = hashlib.sha256(body.code.strip().encode()).hexdigest()
    invalid = TeamError(409, "invitation_unavailable", "邀请码无效、已使用、已撤销或已过期，请联系管理员。")
    with database.get().connect() as connection:
        invitation = connection.execute(
            "SELECT team_id FROM cloud_team_invitations WHERE code_hash = %s", (digest,)
        ).fetchone()
        if invitation is None:
            raise invalid
        # All membership mutations lock the team first, including revoke and role changes.
        team = connection.execute(
            "SELECT id, name FROM cloud_teams WHERE id = %s FOR UPDATE", (invitation["team_id"],)
        ).fetchone()
        invitation = connection.execute(
            """SELECT *, expires_at <= clock_timestamp() AS expired
               FROM cloud_team_invitations WHERE code_hash = %s FOR UPDATE""", (digest,)
        ).fetchone()
        member = connection.execute(
            "SELECT role, can_publish FROM cloud_members WHERE team_id = %s AND member_id = %s",
            (team["id"], actor(request)),
        ).fetchone()
        # A disconnected successful redeemer can retry, but cannot rejoin after removal.
        if invitation["used_by"] == actor(request) and member is not None:
            return {**team, **member, "can_publish": member["role"] == "admin" or member["can_publish"]}
        creator = connection.execute(
            "SELECT role FROM cloud_members WHERE team_id = %s AND member_id = %s",
            (team["id"], invitation["created_by"]),
        ).fetchone()
        if (invitation["used_at"] or invitation["revoked_at"] or invitation["expired"]
                or creator is None or creator["role"] != "admin"):
            raise invalid
        if member is not None:
            raise TeamError(409, "already_member", "你已在该团队中，无需重复加入。邀请码未被使用。")
        connection.execute(
            "INSERT INTO cloud_members (team_id, member_id, role, can_publish) VALUES (%s, %s, 'member', %s)",
            (team["id"], actor(request), invitation["can_publish"]),
        )
        connection.execute(
            "UPDATE cloud_team_invitations SET used_by = %s, used_at = clock_timestamp() WHERE code_hash = %s",
            (actor(request), digest),
        )
        return {**team, "role": "member", "can_publish": invitation["can_publish"]}


@router.post("/{team}/invitations", status_code=201)
def create_invitation(team: str, body: InvitationCreate, request: Request):
    with team_access(request, team, write=True, admin=True) as (connection, _):
        for _ in range(5):
            code = secrets.token_urlsafe(32)
            row = connection.execute(
                """INSERT INTO cloud_team_invitations
                   (code_hash, id, team_id, created_by, expires_at, can_publish)
                   VALUES (%s, %s, %s, %s, clock_timestamp() + interval '7 days', %s)
                   ON CONFLICT (code_hash) DO NOTHING RETURNING id, expires_at, can_publish""",
                (hashlib.sha256(code.encode()).hexdigest(), uuid4().hex, team, actor(request), body.can_publish),
            ).fetchone()
            if row is not None:
                return {**row, "code": code}
    raise TeamError(503, "invitation_generation_failed", "邀请码生成失败，请重试。")


@router.get("/{team}/invitations")
def invitations(team: str, request: Request):
    with team_access(request, team, admin=True) as (connection, _):
        rows = connection.execute(
            """SELECT i.id, i.created_at, i.expires_at, i.can_publish,
               CASE WHEN i.used_at IS NOT NULL THEN 'used'
                    WHEN i.revoked_at IS NOT NULL THEN 'revoked'
                    WHEN i.expires_at <= clock_timestamp() OR NOT EXISTS (
                        SELECT 1 FROM cloud_members m WHERE m.team_id=i.team_id
                        AND m.member_id=i.created_by AND m.role='admin') THEN 'expired'
                    ELSE 'active' END AS status
               FROM cloud_team_invitations i WHERE i.team_id = %s ORDER BY i.created_at DESC""", (team,)
        ).fetchall()
    return {"invitations": rows}


@router.delete("/{team}/invitations/{invitation}")
def revoke_invitation(team: str, invitation: str, request: Request):
    with team_access(request, team, write=True, admin=True) as (connection, _):
        row = connection.execute(
            """UPDATE cloud_team_invitations SET revoked_at = COALESCE(revoked_at, clock_timestamp())
               WHERE team_id = %s AND id = %s AND used_at IS NULL RETURNING id""", (team, invitation)
        ).fetchone()
        if row is None:
            raise TeamError(409, "invitation_unavailable", "邀请码不存在或已经使用。")
    return {"ok": True}


@router.post("/{team}/members")
def add_member(team: str, request: Request):
    with team_access(request, team, admin=True):
        raise TeamError(410, "invitation_required", "请生成一次性邀请码，由成员登录后自行加入团队。")


def _retain_admin(connection, team, member):
    row = connection.execute(
        "SELECT role FROM cloud_members WHERE team_id = %s AND member_id = %s",
        (team, member),
    ).fetchone()
    if row is None:
        raise missing()
    if (
        row["role"] == "admin"
        and connection.execute(
            "SELECT count(*) AS n FROM cloud_members WHERE team_id = %s AND role = 'admin'",
            (team,),
        ).fetchone()["n"]
        <= 1
    ):
        raise TeamError(409, "admin_required", "团队需要保留至少一名管理员。")


@router.patch("/{team}/members/{member}")
def update_member(team: str, member: str, body: MemberUpdate, request: Request):
    with team_access(request, team, write=True, admin=True) as (connection, _):
        if body.role == "member":
            _retain_admin(connection, team, member)
        row = connection.execute(
            """UPDATE cloud_members SET role = COALESCE(%s, role), can_publish = COALESCE(%s, can_publish)
               WHERE team_id = %s AND member_id = %s
               RETURNING member_id AS id, role, (role = 'admin' OR can_publish) AS can_publish""",
            (body.role, body.can_publish, team, member),
        ).fetchone()
        if row is None:
            raise missing()
        if body.role == "member":
            _revoke_created_invitations(connection, team, member)
    return row


def _revoke_created_invitations(connection, team, member):
    connection.execute(
        """UPDATE cloud_team_invitations SET revoked_at = COALESCE(revoked_at, clock_timestamp())
           WHERE team_id = %s AND created_by = %s AND used_at IS NULL""", (team, member)
    )


@router.delete("/{team}/members/{member}")
def remove_member(team: str, member: str, request: Request):
    with team_access(request, team, write=True, admin=True) as (connection, _):
        _retain_admin(connection, team, member)
        _revoke_created_invitations(connection, team, member)
        connection.execute(
            "DELETE FROM cloud_members WHERE team_id = %s AND member_id = %s",
            (team, member),
        )
    return {"ok": True}


def _snapshot(document: dict) -> dict:
    """Portable personal export; legacy team snapshots are migration-only."""
    return {field: document[field] for field in ("title", "summary", "body", "tags", "url")}
