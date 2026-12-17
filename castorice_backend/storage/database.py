"""The SQLite database and its numbered migrations (ROADMAP section 6.4).

`PRAGMA user_version` is the number of migrations applied. A migration is never edited once it
has shipped; a schema change is a new entry at the end of `MIGRATIONS`. A database from a newer
version of Castorice is refused rather than changed.
"""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS: tuple[str, ...] = (
    # 1 (2026-12-16): agent turns: conversations, messages, steps, approvals, citations, artifacts;
    # background tasks such as video generation.
    """
    CREATE TABLE conversations (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    CREATE INDEX conversations_by_update ON conversations (updated_at);

    CREATE TABLE messages (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
        parent_id TEXT REFERENCES messages (id) ON DELETE SET NULL,
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        content TEXT NOT NULL DEFAULT '',
        reasoning TEXT NOT NULL DEFAULT '',
        files TEXT NOT NULL DEFAULT '[]',
        status TEXT,
        error_code TEXT,
        error_message TEXT,
        model TEXT,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        requests INTEGER NOT NULL DEFAULT 0,
        tool_requests TEXT NOT NULL DEFAULT '{}',
        cost REAL,
        currency TEXT,
        created_at REAL NOT NULL,
        finished_at REAL
    );
    CREATE INDEX messages_by_conversation ON messages (conversation_id, created_at);
    CREATE INDEX messages_by_time ON messages (created_at) WHERE cost IS NOT NULL;

    CREATE TABLE steps (
        message_id TEXT NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        position INTEGER NOT NULL,
        tool TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'running',
        summary TEXT NOT NULL DEFAULT '',
        input TEXT,
        output TEXT,
        progress REAL,
        detail TEXT NOT NULL DEFAULT '',
        citations TEXT NOT NULL DEFAULT '[]',
        artifacts TEXT NOT NULL DEFAULT '[]',
        started_at REAL NOT NULL,
        finished_at REAL,
        PRIMARY KEY (message_id, id)
    );

    CREATE TABLE approvals (
        message_id TEXT NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        step_id TEXT NOT NULL,
        tool TEXT NOT NULL,
        arguments_summary TEXT NOT NULL DEFAULT '',
        cost_amount REAL,
        cost_currency TEXT,
        decision TEXT NOT NULL DEFAULT 'pending' CHECK (decision IN ('pending', 'approved', 'declined', 'expired')),
        requested_at REAL NOT NULL,
        decided_at REAL,
        PRIMARY KEY (message_id, id)
    );

    CREATE TABLE citations (
        message_id TEXT NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        source_type TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        url TEXT,
        file_id TEXT,
        page INTEGER,
        quote TEXT,
        PRIMARY KEY (message_id, id)
    );

    CREATE TABLE artifacts (
        message_id TEXT NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        kind TEXT NOT NULL,
        uri TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        PRIMARY KEY (message_id, id)
    );
    CREATE INDEX artifacts_by_time ON artifacts (created_at);

    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        message_id TEXT REFERENCES messages (id) ON DELETE SET NULL,
        step_id TEXT,
        input TEXT NOT NULL DEFAULT '{}',
        result TEXT,
        error TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
    """,
    # 2 (2026-12-16): the language of the turn that started a task, for the step summary written
    # when the task finishes after its turn has stopped.
    """
    ALTER TABLE tasks ADD COLUMN lang TEXT NOT NULL DEFAULT 'zh-CN';
    """,
    # 3 (2026-12-17): costs outside agent turns, which the daily cost cap counts too: document
    # embeddings, chat-page messages, Studio images and videos, and agent videos that finished after
    # their turn stopped. `reference` names a cost settled later, such as a video's task id.
    """
    CREATE TABLE costs (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        model TEXT,
        amount REAL NOT NULL,
        currency TEXT NOT NULL,
        reference TEXT,
        created_at REAL NOT NULL
    );
    CREATE INDEX costs_by_time ON costs (created_at);
    CREATE INDEX costs_by_reference ON costs (reference) WHERE reference IS NOT NULL;
    """,
)


class Database:
    """One connection shared by the app's threads, serialized by a lock. Writes use WAL mode."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        if self.path != ':memory:':
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: no implicit transactions; `transaction()` opens them explicitly.
        self._connection = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute('PRAGMA foreign_keys = ON')
        self._connection.execute('PRAGMA busy_timeout = 5000')
        if self.path != ':memory:':
            self._connection.execute('PRAGMA journal_mode = WAL')
            self._connection.execute('PRAGMA synchronous = NORMAL')
        try:
            self.migrate()
        except BaseException:
            self._connection.close()
            raise

    @property
    def version(self) -> int:
        with self._lock:
            return self._connection.execute('PRAGMA user_version').fetchone()[0]

    def migrate(self) -> None:
        with self._lock:
            current = self.version
            if current > len(MIGRATIONS):
                raise RuntimeError(f'{self.path} was written by a newer version of Castorice '
                                   f'(schema {current}; this version knows {len(MIGRATIONS)}).')
            for number in range(current + 1, len(MIGRATIONS) + 1):
                try:
                    self._connection.executescript(
                        f'BEGIN IMMEDIATE;\n{MIGRATIONS[number - 1]}\nPRAGMA user_version = {number};\nCOMMIT;')
                except BaseException:
                    if self._connection.in_transaction:
                        self._connection.execute('ROLLBACK')
                    raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute('BEGIN IMMEDIATE')
            try:
                yield self._connection
            except BaseException:
                self._connection.execute('ROLLBACK')
                raise
            self._connection.execute('COMMIT')

    def query(self, sql: str, parameters: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._connection.execute(sql, parameters).fetchall()

    def close(self) -> None:
        with self._lock:
            self._connection.close()
