"""Live, author-consented documents and administrator-curated knowledge collections."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator
from psycopg.types.json import Jsonb

from react_agent.apps.docs_troubleshoot.cloud_database import database
from react_agent.apps.docs_troubleshoot.personal_kb import _normalize_tags
from react_agent.server.team_knowledge import TeamError, actor, missing, team_access

router = APIRouter(prefix="/v1")
COLLECTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_shares (
 id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, document_id TEXT NOT NULL,
 team_id TEXT NOT NULL REFERENCES cloud_teams, generation TEXT NOT NULL,
 UNIQUE(owner_id,document_id,team_id),
 FOREIGN KEY(owner_id,document_id) REFERENCES personal_documents(actor_id,document_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS knowledge_shares_team ON knowledge_shares(team_id);
CREATE TABLE IF NOT EXISTS knowledge_visibility (
 owner_id TEXT NOT NULL, document_id TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 PRIMARY KEY(owner_id,document_id),
 FOREIGN KEY(owner_id,document_id) REFERENCES personal_documents(actor_id,document_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS knowledge_collections (
 id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES cloud_teams,
 revision INTEGER NOT NULL DEFAULT 1, configuration JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS knowledge_collections_team ON knowledge_collections(team_id);
CREATE TABLE IF NOT EXISTS knowledge_favorites (
 team_id TEXT NOT NULL, member_id TEXT NOT NULL, share_id TEXT NOT NULL REFERENCES knowledge_shares ON DELETE CASCADE,
 PRIMARY KEY(team_id,member_id,share_id),
 FOREIGN KEY(team_id,member_id) REFERENCES cloud_members(team_id,member_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS knowledge_sessions (
 id TEXT PRIMARY KEY, team_id TEXT NOT NULL, collection_id TEXT NOT NULL REFERENCES knowledge_collections,
 actor_id TEXT NOT NULL REFERENCES cloud_users, title TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS knowledge_turns (
 session_id TEXT NOT NULL REFERENCES knowledge_sessions, turn_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL,
 dependencies JSONB NOT NULL, collection_revision INTEGER NOT NULL,
 hidden BOOLEAN NOT NULL DEFAULT FALSE, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 PRIMARY KEY(session_id,turn_id)
);
CREATE OR REPLACE FUNCTION knowledge_share_removed() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 UPDATE knowledge_turns SET hidden=TRUE WHERE dependencies @> jsonb_build_array(jsonb_build_object('id',OLD.id));
 RETURN OLD;
END $fn$;
DROP TRIGGER IF EXISTS knowledge_share_removed_trigger ON knowledge_shares;
CREATE TRIGGER knowledge_share_removed_trigger AFTER DELETE ON knowledge_shares FOR EACH ROW EXECUTE FUNCTION knowledge_share_removed();
CREATE OR REPLACE FUNCTION knowledge_member_removed() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 DELETE FROM knowledge_shares WHERE owner_id=OLD.member_id AND team_id=OLD.team_id;
 UPDATE knowledge_turns SET hidden=TRUE WHERE session_id IN (SELECT id FROM knowledge_sessions WHERE actor_id=OLD.member_id AND team_id=OLD.team_id);
 RETURN OLD;
END $fn$;
DROP TRIGGER IF EXISTS knowledge_member_removed_trigger ON cloud_members;
CREATE TRIGGER knowledge_member_removed_trigger AFTER DELETE ON cloud_members FOR EACH ROW EXECUTE FUNCTION knowledge_member_removed();
CREATE OR REPLACE FUNCTION knowledge_document_changed() RETURNS trigger LANGUAGE plpgsql AS $fn$
DECLARE payload jsonb := NEW.document_json::jsonb;
BEGIN
 UPDATE knowledge_turns t SET hidden=TRUE FROM knowledge_sessions ss,knowledge_collections c,knowledge_shares s
 WHERE t.session_id=ss.id AND ss.collection_id=c.id AND c.team_id=s.team_id
 AND s.owner_id=NEW.actor_id AND s.document_id=NEW.document_id
 AND t.dependencies @> jsonb_build_array(jsonb_build_object('id',s.id))
 AND (
   (jsonb_array_length(c.configuration->'tags')>0 AND NOT EXISTS(
      SELECT 1 FROM jsonb_array_elements_text(c.configuration->'tags') wanted(tag),jsonb_array_elements_text(payload->'tags') actual(tag)
      WHERE lower(wanted.tag)=lower(actual.tag)))
   OR (c.configuration->>'date_basis'='updated' AND (
     (c.configuration->>'since' IS NOT NULL AND (payload->>'updated_at')::timestamptz < ((c.configuration->>'since')::date::timestamp AT TIME ZONE 'Asia/Shanghai'))
     OR (c.configuration->>'until' IS NOT NULL AND (payload->>'updated_at')::timestamptz >= (((c.configuration->>'until')::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai'))
   ))
 );
 RETURN NEW;
END $fn$;
DROP TRIGGER IF EXISTS knowledge_document_changed_trigger ON personal_documents;
CREATE TRIGGER knowledge_document_changed_trigger AFTER UPDATE ON personal_documents FOR EACH ROW EXECUTE FUNCTION knowledge_document_changed();

"""


class VisibilityWrite(BaseModel):
    base_revision: int = Field(ge=1, strict=True)
    base_visibility_version: int = Field(ge=0, strict=True)
    team_ids: list[str] = Field(default_factory=list, max_length=50)


def _owned_document(connection, user, document):
    row = connection.execute(
        "SELECT revision FROM personal_documents WHERE actor_id=%s AND document_id=%s FOR UPDATE",
        (user, document),
    ).fetchone()
    if row is None:
        raise missing()
    return row


def _visibility(connection, user, document):
    version = connection.execute(
        "SELECT version FROM knowledge_visibility WHERE owner_id=%s AND document_id=%s",
        (user, document),
    ).fetchone()
    rows = connection.execute(
        "SELECT team_id FROM knowledge_shares WHERE owner_id=%s AND document_id=%s ORDER BY team_id",
        (user, document),
    ).fetchall()
    return {
        "visibility_version": version["version"] if version else 0,
        "team_ids": [row["team_id"] for row in rows],
    }


@router.get("/docs/personal/documents/{document}/visibility")
def visibility(document: str, request: Request):
    with database.get().connect() as connection:
        _owned_document(connection, actor(request), document)
        return _visibility(connection, actor(request), document)


@router.put("/docs/personal/documents/{document}/visibility")
def set_visibility(document: str, body: VisibilityWrite, request: Request):
    user = actor(request)
    with database.get().connect() as connection:
        # Same lock order as the personal document store, then team IDs, then document row.
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("personal-documents:" + user,)
        )
        previous = _visibility(connection, user, document)
        teams = sorted(set(previous["team_ids"]) | set(body.team_ids))
        for team in teams:
            connection.execute("SELECT id FROM cloud_teams WHERE id=%s FOR UPDATE", (team,))
        row = _owned_document(connection, user, document)
        if (
            row["revision"] != body.base_revision
            or previous["visibility_version"] != body.base_visibility_version
        ):
            raise TeamError(409, "version_conflict", "文档或可见范围已变化，请刷新后重新确认。")
        for team in set(body.team_ids):
            member = connection.execute(
                "SELECT role,can_publish FROM cloud_members WHERE team_id=%s AND member_id=%s",
                (team, user),
            ).fetchone()
            if member is None or (member["role"] != "admin" and not member["can_publish"]):
                raise TeamError(403, "share_forbidden", "你没有向所选团队共享资料的权限。")
        connection.execute(
            "DELETE FROM knowledge_shares WHERE owner_id=%s AND document_id=%s AND NOT(team_id=ANY(%s))",
            (user, document, body.team_ids),
        )
        for team in set(body.team_ids):
            connection.execute(
                """INSERT INTO knowledge_shares(id,owner_id,document_id,team_id,generation)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT(owner_id,document_id,team_id) DO NOTHING""",
                (uuid4().hex, user, document, team, uuid4().hex),
            )
        connection.execute(
            """INSERT INTO knowledge_visibility(owner_id,document_id) VALUES(%s,%s)
            ON CONFLICT(owner_id,document_id) DO UPDATE SET version=knowledge_visibility.version+1""",
            (user, document),
        )
        return _visibility(connection, user, document)


class CollectionWrite(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    date_basis: str = Field(default="created", pattern="^(created|updated)$")
    since: date | None = None
    until: date | None = None
    tags: list[str] = Field(default_factory=list, max_length=50)
    member_ids: list[str] = Field(default_factory=list, max_length=200)
    audience: str = Field(default="all", pattern="^(all|selected)$")
    audience_ids: list[str] = Field(default_factory=list, max_length=200)
    base_revision: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def valid(self):
        self.name = self.name.strip()
        self.tags = _normalize_tags(self.tags)
        if not self.name or (self.since and self.until and self.since > self.until):
            raise ValueError("名称不能为空，日期范围需按先后排列")
        return self


def collection_record(connection, request, team, collection):
    row = connection.execute(
        "SELECT * FROM knowledge_collections WHERE team_id=%s AND id=%s", (team, collection)
    ).fetchone()
    if row is None:
        raise missing()
    membership = connection.execute(
        "SELECT role FROM cloud_members WHERE team_id=%s AND member_id=%s", (team, actor(request))
    ).fetchone()
    if membership is None:
        raise missing()
    config = row["configuration"]
    if (
        membership["role"] != "admin"
        and config["audience"] != "all"
        and actor(request) not in config["audience_ids"]
    ):
        raise missing()
    return row


def public_collection(row):
    return {"id": row["id"], "revision": row["revision"], **row["configuration"]}


@router.get("/teams/{team}/collections")
def collections(team: str, request: Request):
    with team_access(request, team) as (connection, member):
        rows = connection.execute(
            "SELECT * FROM knowledge_collections WHERE team_id=%s ORDER BY configuration->>'name',id",
            (team,),
        ).fetchall()
        return {
            "collections": [
                public_collection(row)
                for row in rows
                if member["role"] == "admin"
                or row["configuration"]["audience"] == "all"
                or actor(request) in row["configuration"]["audience_ids"]
            ]
        }


def _configuration(connection, team, body):
    members = {
        row["member_id"]
        for row in connection.execute(
            "SELECT member_id FROM cloud_members WHERE team_id=%s", (team,)
        ).fetchall()
    }
    if not set(body.member_ids + body.audience_ids).issubset(members):
        raise TeamError(422, "invalid_members", "来源成员与可见成员必须属于当前团队。")
    return body.model_dump(mode="json", exclude={"base_revision"})


@router.post("/teams/{team}/collections", status_code=201)
def create_collection(team: str, body: CollectionWrite, request: Request):
    with team_access(request, team, write=True, admin=True) as (connection, _):
        config = _configuration(connection, team, body)
        row = connection.execute(
            "INSERT INTO knowledge_collections(id,team_id,configuration) VALUES(%s,%s,%s) RETURNING *",
            (uuid4().hex, team, Jsonb(config)),
        ).fetchone()
        return public_collection(row)


@router.put("/teams/{team}/collections/{collection}")
def update_collection(team: str, collection: str, body: CollectionWrite, request: Request):
    with team_access(request, team, write=True, admin=True) as (connection, _):
        row = collection_record(connection, request, team, collection)
        if row["revision"] != body.base_revision:
            raise TeamError(409, "version_conflict", "汇总已变化，请刷新后重试。")
        config = _configuration(connection, team, body)
        updated = connection.execute(
            "UPDATE knowledge_collections SET configuration=%s,revision=revision+1 WHERE id=%s RETURNING *",
            (Jsonb(config), collection),
        ).fetchone()
        # A changed range must never resurrect previously exposed content on regrant.
        connection.execute(
            "UPDATE knowledge_turns SET hidden=TRUE WHERE session_id IN (SELECT id FROM knowledge_sessions WHERE collection_id=%s)",
            (collection,),
        )
        return public_collection(updated)


def _scope_sql(team, config=None, query=""):
    # Read the canonical document and author membership. No shared content copy/index can lag.
    where = "s.team_id=%s"
    params = [team]
    if config is not None:
        date_field = "created_at" if config["date_basis"] == "created" else "updated_at"
        beijing = timezone(timedelta(hours=8))
        if config.get("since"):
            where += f" AND d.{date_field}>=%s"
            params.append(datetime.combine(date.fromisoformat(config["since"]), time(), beijing))
        if config.get("until"):
            where += f" AND d.{date_field}<%s"
            params.append(
                datetime.combine(
                    date.fromisoformat(config["until"]) + timedelta(days=1), time(), beijing
                )
            )
        if config.get("member_ids"):
            where += " AND s.owner_id=ANY(%s)"
            params.append(config["member_ids"])
        if config.get("tags"):
            where += " AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(d.payload->'tags') t(tag) WHERE lower(t.tag)=ANY(%s))"
            params.append([tag.lower() for tag in config["tags"]])
    if query.strip():
        where += " AND position(lower(%s) in lower(d.payload::text))>0"
        params.append(query.strip())
    sql = (
        """WITH docs AS (
      SELECT p.actor_id,p.document_id,p.revision,p.document_json::jsonb AS payload,
        COALESCE(NULLIF(p.document_json::jsonb->>'updated_at','')::timestamptz,'epoch') AS updated_at,
        COALESCE((SELECT NULLIF(r.document_json::jsonb->>'ingested_at','')::timestamptz
          FROM personal_document_revisions r WHERE r.actor_id=p.actor_id AND r.document_id=p.document_id
          ORDER BY r.revision LIMIT 1),'epoch') AS created_at FROM personal_documents p
    ) SELECT s.id,s.owner_id,s.document_id,s.generation,d.revision,d.payload,d.updated_at,d.created_at,u.name AS author
      FROM knowledge_shares s JOIN docs d ON d.actor_id=s.owner_id AND d.document_id=s.document_id
      JOIN cloud_members m ON m.team_id=s.team_id AND m.member_id=s.owner_id
      JOIN cloud_users u ON u.id=s.owner_id WHERE """
        + where
    )
    return sql, params


def _public(row, detail=False):
    payload = row["payload"]
    result = {key: payload.get(key, "") for key in ("title", "summary", "tags", "url", "filename")}
    result.update(
        {
            key: row[key]
            for key in (
                "id",
                "owner_id",
                "document_id",
                "revision",
                "updated_at",
                "created_at",
                "author",
            )
        }
    )
    if detail:
        result["body"] = payload.get("body", "")
    return result


def scoped_rows(connection, request, team, collection, query="", limit=50, offset=0):
    record = collection_record(connection, request, team, collection)
    sql, params = _scope_sql(team, record["configuration"], query)
    total = connection.execute("SELECT count(*) AS n FROM (" + sql + ") x", params).fetchone()["n"]
    rows = connection.execute(
        sql + " ORDER BY d.updated_at DESC,s.id LIMIT %s OFFSET %s", (*params, limit, offset)
    ).fetchall()
    return record, rows, total


def scoped_document(connection, request, team, collection, document):
    record = collection_record(connection, request, team, collection)
    sql, params = _scope_sql(team, record["configuration"])
    row = connection.execute(sql + " AND s.id=%s", (*params, document)).fetchone()
    if row is None:
        raise missing()
    return record, row


@router.get("/teams/{team}/collections/{collection}/documents")
def collection_documents(
    team: str, collection: str, request: Request, q: str = "", limit: int = 50, offset: int = 0
):
    if not 1 <= limit <= 100 or offset < 0:
        raise TeamError(422, "invalid_page", "每页 1–100 份文档，偏移量不得为负。")
    with team_access(request, team) as (connection, _):
        record, rows, total = scoped_rows(connection, request, team, collection, q, limit, offset)
        return {
            "documents": [_public(row) for row in rows],
            "total": total,
            "offset": offset,
            "next_offset": offset + len(rows) if offset + len(rows) < total else None,
            "range_revision": record["revision"],
        }


@router.get("/teams/{team}/collections/{collection}/documents/{document}")
def collection_document(team: str, collection: str, document: str, request: Request):
    with team_access(request, team) as (connection, _):
        _, row = scoped_document(connection, request, team, collection, document)
        return _public(row, detail=True)


@router.get("/teams/{team}/sources")
def sources(team: str, request: Request, limit: int = 50, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0:
        raise TeamError(422, "invalid_page", "分页参数无效。")
    with team_access(request, team, admin=True) as (connection, _):
        sql, params = _scope_sql(team)
        total = connection.execute("SELECT count(*) AS n FROM (" + sql + ") x", params).fetchone()[
            "n"
        ]
        rows = connection.execute(
            sql + " ORDER BY d.updated_at DESC,s.id LIMIT %s OFFSET %s", (*params, limit, offset)
        ).fetchall()
        return {"documents": [_public(row) for row in rows], "total": total}


@router.get("/teams/{team}/collections/{collection}/statistics")
def statistics(team: str, collection: str, request: Request):
    with team_access(request, team) as (connection, _):
        record = collection_record(connection, request, team, collection)
        sql, params = _scope_sql(team, record["configuration"])
        counts = connection.execute(
            "SELECT count(*) AS documents,count(DISTINCT owner_id) AS authors FROM (" + sql + ") x",
            params,
        ).fetchone()
        tags = connection.execute(
            "SELECT t.tag,count(DISTINCT x.id) AS documents FROM ("
            + sql
            + ") x CROSS JOIN LATERAL jsonb_array_elements_text(x.payload->'tags') t(tag) GROUP BY t.tag ORDER BY documents DESC,t.tag",
            params,
        ).fetchall()
        return {**counts, "tags": tags}


@router.get("/teams/{team}/collections/{collection}/favorites")
def favorites(team: str, collection: str, request: Request):
    with team_access(request, team) as (connection, _):
        record = collection_record(connection, request, team, collection)
        sql, params = _scope_sql(team, record["configuration"])
        rows = connection.execute(
            "SELECT x.id FROM ("
            + sql
            + ") x JOIN knowledge_favorites f ON f.share_id=x.id WHERE f.team_id=%s AND f.member_id=%s",
            (*params, team, actor(request)),
        ).fetchall()
        return {"document_ids": [row["id"] for row in rows]}


@router.put("/teams/{team}/collections/{collection}/documents/{document}/favorite")
def favorite(team: str, collection: str, document: str, request: Request):
    with team_access(request, team, write=True) as (connection, _):
        scoped_document(connection, request, team, collection, document)
        connection.execute(
            "INSERT INTO knowledge_favorites VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
            (team, actor(request), document),
        )
        return {"ok": True}


@router.delete("/teams/{team}/collections/{collection}/documents/{document}/favorite")
def unfavorite(team: str, collection: str, document: str, request: Request):
    with team_access(request, team, write=True) as (connection, _):
        scoped_document(connection, request, team, collection, document)
        connection.execute(
            "DELETE FROM knowledge_favorites WHERE team_id=%s AND member_id=%s AND share_id=%s",
            (team, actor(request), document),
        )
        return {"ok": True}


def scope_stamp(request, team):
    with team_access(request, team) as (connection, member):
        rows = connection.execute(
            "SELECT id,revision,configuration FROM knowledge_collections WHERE team_id=%s ORDER BY id",
            (team,),
        ).fetchall()
        rows = [
            row
            for row in rows
            if member["role"] == "admin"
            or row["configuration"]["audience"] == "all"
            or actor(request) in row["configuration"]["audience_ids"]
        ]
        sql, params = _scope_sql(team)
        documents = connection.execute(sql + " ORDER BY s.id", params).fetchall()
        # Only a digest leaves the server; it signals invalidation, never document metadata.
        value = [
            member,
            rows,
            [(row["id"], row["revision"], row["generation"]) for row in documents],
        ]
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


@router.get("/teams/{team}/changes")
async def changes(team: str, request: Request):
    from starlette.concurrency import run_in_threadpool
    from react_agent.server.streaming import sse_frame

    target = database.get()

    def stamp():
        from react_agent.apps.docs_troubleshoot.cloud_database import workspace_scope

        with workspace_scope(target):
            return scope_stamp(request, team)

    initial = await run_in_threadpool(stamp)

    async def events():
        previous = initial
        yield sse_frame("changed", {"version": previous})
        while not await request.is_disconnected():
            await asyncio.sleep(2)
            try:
                current = await run_in_threadpool(stamp)
            except TeamError:
                yield sse_frame("scope_revoked", {})
                break
            if current != previous:
                previous = current
                yield sse_frame("changed", {"version": current})
            else:
                yield ": heartbeat\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/docs/personal/legacy-shares")
def legacy_shares(request: Request):
    with database.get().connect() as connection:
        rows = connection.execute(
            """SELECT p.id,p.team_id,t.name AS team_name,p.revision,p.source_document_id,
            p.snapshot->>'title' AS title,p.source_revision FROM cloud_publications p
            JOIN cloud_teams t ON t.id=p.team_id JOIN cloud_members m ON m.team_id=p.team_id AND m.member_id=p.owner_id
            WHERE p.owner_id=%s ORDER BY p.updated_at DESC""",
            (actor(request),),
        ).fetchall()
        return {"documents": rows}


class LegacyConvert(BaseModel):
    base_revision: int = Field(ge=1, strict=True)
    source_revision: int | None = Field(default=None, ge=1, strict=True)
    use_snapshot: bool = Field(default=False, strict=True)


@router.post("/teams/{team}/legacy/{publication}/convert")
def convert_legacy(team: str, publication: str, body: LegacyConvert, request: Request):
    from react_agent.apps.docs_troubleshoot.personal_sqlite_store import _insert_document

    user = actor(request)
    with database.get().connect() as connection:
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("personal-documents:" + user,)
        )
        connection.execute("SELECT id FROM cloud_teams WHERE id=%s FOR UPDATE", (team,))
        member = connection.execute(
            "SELECT role,can_publish FROM cloud_members WHERE team_id=%s AND member_id=%s",
            (team, user),
        ).fetchone()
        if member is None or (member["role"] != "admin" and not member["can_publish"]):
            raise missing()
        row = connection.execute(
            "SELECT * FROM cloud_publications WHERE id=%s AND team_id=%s AND owner_id=%s FOR UPDATE",
            (publication, team, user),
        ).fetchone()
        if row is None:
            raise missing()
        if row["revision"] != body.base_revision:
            raise TeamError(409, "version_conflict", "旧快照版本已变化。")
        document = None if body.use_snapshot else row["source_document_id"]
        if document:
            source = _owned_document(connection, user, document)
            if source["revision"] != body.source_revision:
                raise TeamError(409, "version_conflict", "请确认个人源文档的最新版本后再关联。")
        else:
            document = "doc_" + uuid4().hex
            now = datetime.now(timezone.utc).isoformat()
            payload = {
                **row["snapshot"],
                "id": document,
                "ingested_at": now,
                "updated_at": now,
                "kind": "text",
            }
            position = connection.execute(
                "SELECT COALESCE(MAX(position),-1)+1 AS n FROM personal_documents WHERE actor_id=%s",
                (user,),
            ).fetchone()["n"]

            # PostgreSQL connection needs its own placeholders; use the common adapter.
            class Adapter:
                def execute(self, sql, params):
                    return connection.execute(sql.replace("?", "%s"), params)

            _insert_document(Adapter(), user, payload, position=position)
        connection.execute(
            """INSERT INTO knowledge_shares(id,owner_id,document_id,team_id,generation)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(owner_id,document_id,team_id) DO NOTHING""",
            (uuid4().hex, user, document, team, uuid4().hex),
        )
        connection.execute(
            """INSERT INTO knowledge_visibility(owner_id,document_id) VALUES(%s,%s)
            ON CONFLICT(owner_id,document_id) DO UPDATE SET version=knowledge_visibility.version+1""",
            (user, document),
        )
        connection.execute("DELETE FROM cloud_publications WHERE id=%s", (publication,))
        return {"document_id": document, "team_id": team}
