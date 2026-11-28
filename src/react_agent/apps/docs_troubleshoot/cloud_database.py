"""PostgreSQL connections and request scope for the cloud workspace."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from psycopg import connect
from psycopg.rows import dict_row


@dataclass(frozen=True)
class CloudDatabase:
    dsn: str

    def connect(self, *, autocommit: bool = False):
        return connect(self.dsn, autocommit=autocommit, row_factory=dict_row, connect_timeout=5)


database: ContextVar[CloudDatabase | None] = ContextVar("cloud_workspace_database", default=None)
_held_locks: ContextVar[frozenset[int]] = ContextVar("cloud_workspace_locks", default=frozenset())


@contextmanager
def workspace_scope(target: CloudDatabase | None):
    token = database.set(target)
    try:
        yield
    finally:
        database.reset(token)


@contextmanager
def advisory_lock(target: CloudDatabase, scope: str, *, wait: bool = True):
    key = int.from_bytes(hashlib.sha256(scope.encode()).digest()[:8], "big", signed=True)
    held = _held_locks.get()
    if key in held:
        yield True
        return
    with target.connect(autocommit=True) as connection:
        if wait:
            connection.execute("SELECT pg_advisory_lock(%s)", (key,))
        else:
            row = connection.execute("SELECT pg_try_advisory_lock(%s) AS locked", (key,)).fetchone()
            if not row["locked"]:
                yield False
                return
        token = _held_locks.set(held | {key})
        try:
            yield True
        finally:
            _held_locks.reset(token)


class PersonalConnection:
    """Keep the personal store's explicit transaction boundaries on PostgreSQL."""

    def __init__(self, target: CloudDatabase):
        self.connection = target.connect(autocommit=True)
        self.transaction_open = False

    def execute(self, sql, parameters=()):
        return self.connection.execute(sql.replace("?", "%s"), parameters)

    def begin_write(self, actor_id: str):
        self.connection.execute("BEGIN")
        self.transaction_open = True
        self.connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                                ("personal-documents:" + actor_id,))

    def commit(self):
        if self.transaction_open:
            self.connection.execute("COMMIT")
            self.transaction_open = False

    def rollback(self):
        if self.transaction_open:
            self.connection.execute("ROLLBACK")
            self.transaction_open = False

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, error_type, *_):
        if error_type is None:
            self.commit()
        else:
            self.rollback()
