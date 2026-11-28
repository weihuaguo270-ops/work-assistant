"""SQLite persistence for actor-scoped personal documents and revisions."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from .cloud_database import CloudDatabase, PersonalConnection
from typing import Any, Callable


class DocumentRevisionConflict(Exception):
    def __init__(self, current_revision: int | None):
        self.current_revision = current_revision
        super().__init__("文档已被其他操作更新，请刷新后比较版本")


_PERSONAL_SCHEMA = """
                CREATE TABLE IF NOT EXISTS personal_documents (
                    actor_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    position INTEGER NOT NULL,
                    document_json TEXT NOT NULL,
                    PRIMARY KEY (actor_id, document_id)
                );
                CREATE TABLE IF NOT EXISTS personal_document_revisions (
                    actor_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    base_revision INTEGER,
                    document_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (actor_id, document_id, revision),
                    FOREIGN KEY (actor_id, document_id)
                        REFERENCES personal_documents(actor_id, document_id)
                        ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS personal_document_migrations (
                    actor_id TEXT PRIMARY KEY,
                    imported_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS personal_chat_turns (
                    actor_id TEXT NOT NULL,
                    turn_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    owner TEXT,
                    writes_json TEXT NOT NULL DEFAULT '[]',
                    result_json TEXT,
                    PRIMARY KEY (actor_id, turn_id)
                );
                CREATE INDEX IF NOT EXISTS personal_documents_actor_position
                    ON personal_documents(actor_id, position);
                """

_SCHEMA_LOCK = Lock()
_SCHEMA_READY: set[Path] = set()
_active_chat_turn: ContextVar[tuple[str, str, str] | None] = ContextVar("personal_chat_turn", default=None)


def database_path(default_root: Path) -> Path:
    configured = os.environ.get("REACT_AGENT_PERSONAL_KB_DB_PATH")
    path = Path(configured).expanduser() if configured else default_root / "personal_kb.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def _connect(path: Path | CloudDatabase) -> sqlite3.Connection | PersonalConnection:
    if isinstance(path, CloudDatabase):
        return PersonalConnection(path)
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def _ensure_schema(path: Path | CloudDatabase) -> None:
    if isinstance(path, CloudDatabase):
        # Initialized before serving the cloud application.
        return
    resolved = path.resolve()
    if resolved in _SCHEMA_READY and resolved.is_file():
        return
    with _SCHEMA_LOCK:
        if resolved in _SCHEMA_READY and resolved.is_file():
            return
        with closing(_connect(resolved)) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_PERSONAL_SCHEMA)
        _SCHEMA_READY.add(resolved)


def initialize_cloud_schema(connection) -> None:
    connection.execute(_PERSONAL_SCHEMA)


def _begin_write(connection, actor_id: str) -> None:
    if isinstance(connection, PersonalConnection):
        connection.begin_write(actor_id)
    else:
        connection.execute("BEGIN IMMEDIATE")


@contextmanager
def active_chat_turn(path: Path | CloudDatabase, actor_id: str, turn_id: str, owner: str):
    with closing(_connect(path)) as connection, connection:
        connection.execute(
            "UPDATE personal_chat_turns SET owner = ? WHERE actor_id = ? AND turn_id = ?",
            (owner, actor_id, turn_id),
        )
    token = _active_chat_turn.set((actor_id, turn_id, owner))
    try:
        yield
    finally:
        _active_chat_turn.reset(token)
        with closing(_connect(path)) as connection, connection:
            connection.execute(
                "UPDATE personal_chat_turns SET owner = NULL WHERE actor_id = ? AND turn_id = ? AND owner = ?",
                (actor_id, turn_id, owner),
            )


def open_chat_turn(path: Path | CloudDatabase, actor_id: str, turn_id: str, fingerprint: str) -> tuple[sqlite3.Row, bool]:
    _ensure_schema(path)
    with closing(_connect(path)) as connection, connection:
        inserted = connection.execute(
            "INSERT INTO personal_chat_turns (actor_id, turn_id, fingerprint) VALUES (?, ?, ?) ON CONFLICT (actor_id, turn_id) DO NOTHING",
            (actor_id, turn_id, fingerprint),
        )
        row = connection.execute(
            "SELECT fingerprint, writes_json, result_json FROM personal_chat_turns WHERE actor_id = ? AND turn_id = ?",
            (actor_id, turn_id),
        ).fetchone()
    return row, inserted.rowcount == 1


def finish_chat_turn(path: Path | CloudDatabase, actor_id: str, turn_id: str, status: int, payload: dict[str, Any]) -> None:
    with closing(_connect(path)) as connection, connection:
        connection.execute(
            "UPDATE personal_chat_turns SET result_json = ? WHERE actor_id = ? AND turn_id = ?",
            (json.dumps([status, payload], ensure_ascii=False), actor_id, turn_id),
        )


def chat_turn_writes(path: Path | CloudDatabase, actor_id: str, turn_id: str) -> list[dict[str, Any]]:
    with closing(_connect(path)) as connection:
        row = connection.execute(
            "SELECT writes_json FROM personal_chat_turns WHERE actor_id = ? AND turn_id = ?",
            (actor_id, turn_id),
        ).fetchone()
    return json.loads(row["writes_json"])


def _record_chat_write(
    connection: sqlite3.Connection, actor_id: str, document: dict[str, Any], action: str
) -> None:
    turn = _active_chat_turn.get()
    if turn is None or turn[0] != actor_id:
        return
    row = connection.execute(
        "SELECT writes_json FROM personal_chat_turns WHERE actor_id = ? AND turn_id = ? AND owner = ?", turn
    ).fetchone()
    if row is None:
        raise PermissionError("本轮对话已经结束，文档未写入。")
    writes = json.loads(row["writes_json"])
    writes.append({
        "ok": True,
        "action": action,
        "document_id": document["id"],
        "title": document.get("title", ""),
        "revision": document["_revision"],
        "merged": action == "merged",
    })
    connection.execute(
        "UPDATE personal_chat_turns SET writes_json = ? WHERE actor_id = ? AND turn_id = ?",
        (json.dumps(writes, ensure_ascii=False), *turn[:2]),
    )


def _stored_document(document: dict[str, Any]) -> str:
    data = {key: value for key, value in document.items() if key != "_revision"}
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _record_revision(document: dict[str, Any], revision: int) -> dict[str, Any]:
    result = dict(document)
    result["_revision"] = revision
    return result


def _insert_document(
    connection: sqlite3.Connection,
    actor_id: str,
    document: dict[str, Any],
    *,
    position: int,
    revision: int = 1,
    base_revision: int | None = None,
) -> None:
    document_id = str(document["id"])
    payload = _stored_document(document)
    connection.execute(
        """INSERT INTO personal_documents
           (actor_id, document_id, revision, position, document_json)
           VALUES (?, ?, ?, ?, ?)""",
        (actor_id, document_id, revision, position, payload),
    )
    connection.execute(
        """INSERT INTO personal_document_revisions
           (actor_id, document_id, revision, base_revision, document_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            actor_id,
            document_id,
            revision,
            base_revision,
            payload,
            str(document.get("updated_at") or document.get("ingested_at") or ""),
        ),
    )


def ensure_actor_imported(
    path: Path | CloudDatabase,
    actor_id: str,
    load_legacy: Callable[[], list[dict[str, Any]]],
) -> None:
    if isinstance(path, CloudDatabase):
        return
    _ensure_schema(path)
    connection = _connect(path)
    try:
        migration_query = "SELECT 1 FROM personal_document_migrations WHERE actor_id = ?"
        if connection.execute(migration_query, (actor_id,)).fetchone() is not None:
            return
        _begin_write(connection, actor_id)
        imported = connection.execute(migration_query, (actor_id,)).fetchone()
        if imported is None:
            documents = load_legacy()
            for position, document in enumerate(documents):
                _insert_document(
                    connection,
                    actor_id,
                    document,
                    position=position,
                )
            connection.execute(
                "INSERT INTO personal_document_migrations(actor_id, imported_at) VALUES (?, datetime('now'))",
                (actor_id,),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def load_documents(path: Path | CloudDatabase, actor_id: str) -> list[dict[str, Any]]:
    _ensure_schema(path)
    with closing(_connect(path)) as connection:
        return _load_documents(connection, actor_id)


def _load_documents(connection: sqlite3.Connection, actor_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        """SELECT document_json, revision FROM personal_documents
           WHERE actor_id = ? ORDER BY position, document_id""",
        (actor_id,),
    ).fetchall()
    return [
        _record_revision(json.loads(row["document_json"]), int(row["revision"]))
        for row in rows
    ]


def load_document(
    path: Path | CloudDatabase, actor_id: str, document_id: str
) -> dict[str, Any] | None:
    _ensure_schema(path)
    with closing(_connect(path)) as connection:
        row = connection.execute(
            """SELECT document_json, revision FROM personal_documents
               WHERE actor_id = ? AND document_id = ?""",
            (actor_id, document_id),
        ).fetchone()
    if row is None:
        return None
    return _record_revision(json.loads(row["document_json"]), int(row["revision"]))


def save_document(
    path: Path | CloudDatabase, actor_id: str, document: dict[str, Any]
) -> dict[str, Any]:
    """Save one document row and append a revision using its loaded base."""
    _ensure_schema(path)
    with closing(_connect(path)) as connection, connection:
        _begin_write(connection, actor_id)
        saved = _save_document(connection, actor_id, document)
        _record_chat_write(connection, actor_id, saved, "updated")
    document["_revision"] = saved["_revision"]
    return saved


def save_ingest(
    path: Path | CloudDatabase,
    actor_id: str,
    build_document: Callable[[list[dict[str, Any]]], dict[str, Any]],
    *,
    allow_merge: bool = True,
) -> dict[str, Any]:
    """Find a merge target and commit it under the same SQLite write lock."""
    _ensure_schema(path)
    with closing(_connect(path)) as connection, connection:
        _begin_write(connection, actor_id)
        candidates = _load_documents(connection, actor_id) if allow_merge else []
        document = build_document(candidates)
        saved = _save_document(connection, actor_id, document)
        action = "merged" if document.get("_revision") else "created"
        _record_chat_write(connection, actor_id, saved, action)
        return saved


def _save_document(
    connection: sqlite3.Connection, actor_id: str, document: dict[str, Any]
) -> dict[str, Any]:
    document_id = str(document["id"])
    expected_revision = document.get("_revision")
    payload = _stored_document(document)
    current = connection.execute(
        """SELECT revision, position, document_json FROM personal_documents
           WHERE actor_id = ? AND document_id = ?""",
        (actor_id, document_id),
    ).fetchone()
    if current is None:
        if expected_revision not in (None, 0):
            raise DocumentRevisionConflict(None)
        position = int(
            connection.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next_position FROM personal_documents WHERE actor_id = ?",
                (actor_id,),
            ).fetchone()["next_position"]
        )
        revision = 1
        _insert_document(
            connection, actor_id, document, position=position, revision=revision
        )
    else:
        current_revision = int(current["revision"])
        if expected_revision != current_revision:
            raise DocumentRevisionConflict(current_revision)
        if payload == current["document_json"]:
            revision = current_revision
        else:
            revision = current_revision + 1
            updated = connection.execute(
                """UPDATE personal_documents SET revision = ?, document_json = ?
                   WHERE actor_id = ? AND document_id = ? AND revision = ?""",
                (revision, payload, actor_id, document_id, current_revision),
            )
            if updated.rowcount != 1:
                raise DocumentRevisionConflict(current_revision)
            connection.execute(
                """INSERT INTO personal_document_revisions
                   (actor_id, document_id, revision, base_revision, document_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    actor_id,
                    document_id,
                    revision,
                    current_revision,
                    payload,
                    str(document.get("updated_at") or ""),
                ),
            )
    return _record_revision(document, revision)


def list_revisions(path: Path | CloudDatabase, actor_id: str, document_id: str) -> list[dict[str, Any]]:
    _ensure_schema(path)
    with closing(_connect(path)) as connection:
        rows = connection.execute(
            """SELECT revision, base_revision, document_json, created_at
               FROM personal_document_revisions
               WHERE actor_id = ? AND document_id = ? ORDER BY revision DESC""",
            (actor_id, document_id),
        ).fetchall()
    revisions = []
    for row in rows:
        document = json.loads(row["document_json"])
        revisions.append(
            {
                "revision": int(row["revision"]),
                "base_revision": row["base_revision"],
                "created_at": row["created_at"],
                "title": document.get("title") or "",
                "summary": document.get("summary") or "",
                "char_count": int(document.get("char_count") or 0),
            }
        )
    return revisions


def read_revision(
    path: Path | CloudDatabase, actor_id: str, document_id: str, revision: int
) -> dict[str, Any] | None:
    _ensure_schema(path)
    with closing(_connect(path)) as connection:
        row = connection.execute(
            """SELECT document_json FROM personal_document_revisions
               WHERE actor_id = ? AND document_id = ? AND revision = ?""",
            (actor_id, document_id, revision),
        ).fetchone()
    if row is None:
        return None
    document = json.loads(row["document_json"])
    document["_revision"] = revision
    return document


def restore_revision(
    path: Path | CloudDatabase,
    actor_id: str,
    document_id: str,
    source_revision: int,
    expected_revision: int,
    restored_at: str,
) -> dict[str, Any] | None:
    _ensure_schema(path)
    connection = _connect(path)
    try:
        _begin_write(connection, actor_id)
        current = connection.execute(
            """SELECT revision, position FROM personal_documents
               WHERE actor_id = ? AND document_id = ?""",
            (actor_id, document_id),
        ).fetchone()
        if current is None:
            connection.rollback()
            return None
        current_revision = int(current["revision"])
        if current_revision != expected_revision:
            raise DocumentRevisionConflict(current_revision)
        historical = connection.execute(
            """SELECT document_json FROM personal_document_revisions
               WHERE actor_id = ? AND document_id = ? AND revision = ?""",
            (actor_id, document_id, source_revision),
        ).fetchone()
        if historical is None:
            connection.rollback()
            return None
        document = json.loads(historical["document_json"])
        document["updated_at"] = restored_at
        new_revision = current_revision + 1
        payload = _stored_document(document)
        updated = connection.execute(
            """UPDATE personal_documents SET revision = ?, document_json = ?
               WHERE actor_id = ? AND document_id = ? AND revision = ?""",
            (new_revision, payload, actor_id, document_id, expected_revision),
        )
        if updated.rowcount != 1:
            raise DocumentRevisionConflict(current_revision)
        connection.execute(
            """INSERT INTO personal_document_revisions
               (actor_id, document_id, revision, base_revision, document_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                actor_id,
                document_id,
                new_revision,
                current_revision,
                payload,
                str(document.get("updated_at") or ""),
            ),
        )
        connection.commit()
        return _record_revision(document, new_revision)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def delete_document(path: Path | CloudDatabase, actor_id: str, document_id: str, expected_revision: int) -> bool:
    """Delete the confirmed revision and cascade to its version history."""
    _ensure_schema(path)
    with closing(_connect(path)) as connection, connection:
        _begin_write(connection, actor_id)
        deleted = connection.execute(
            "DELETE FROM personal_documents WHERE actor_id = ? AND document_id = ? AND revision = ?",
            (actor_id, document_id, expected_revision),
        )
        if deleted.rowcount:
            return True
        current = connection.execute(
            "SELECT revision FROM personal_documents WHERE actor_id = ? AND document_id = ?",
            (actor_id, document_id),
        ).fetchone()
        if current is not None:
            raise DocumentRevisionConflict(int(current["revision"]))
        return False


def reset_actor_for_test(path: Path | CloudDatabase, actor_id: str) -> None:
    """Clear one actor's isolated test data."""
    _ensure_schema(path)
    with closing(_connect(path)) as connection:
        _begin_write(connection, actor_id)
        connection.execute("DELETE FROM personal_documents WHERE actor_id = ?", (actor_id,))
        connection.execute("DELETE FROM personal_document_migrations WHERE actor_id = ?", (actor_id,))
        connection.execute("DELETE FROM personal_chat_turns WHERE actor_id = ?", (actor_id,))
        connection.commit()
