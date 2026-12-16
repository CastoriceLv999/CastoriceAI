"""Agent turns in SQLite: every user message, answer, step, approval, citation and artifact.

`AgentLog.start_turn()` stores the user's message and an assistant message with status
`running`, and returns a `TurnRecord`. The API passes each protocol event of the turn to
`TurnRecord.record()`: steps, approvals, citations and artifacts are written as they happen;
the text, reasoning and usage when the turn ends. If the stream stops without `message.end`
(the window closed), `TurnRecord.close()` stores what arrived, with status `cancelled`.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from .database import Database

MAX_JSON = 64 * 1024
"""Step input and output above this size are stored shortened."""
TITLE_LENGTH = 60


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    data = json.dumps(value, ensure_ascii=False, default=str)
    if len(data) <= MAX_JSON:
        return data
    return json.dumps({'truncated': True, 'preview': data[:MAX_JSON]}, ensure_ascii=False)


def _load(data: str | None) -> Any:
    return json.loads(data) if data else None


def _title(prompt: str) -> str:
    title = ' '.join(prompt.split())
    return title if len(title) <= TITLE_LENGTH else title[: TITLE_LENGTH - 1] + '…'


class AgentLog:
    def __init__(self, database: Database, *, clock: Callable[[], float] = time.time) -> None:
        self.database = database
        self._clock = clock

    # ------------------------------------------------------------ writing
    def start_turn(self, *, conversation_id: str, message_id: str, prompt: str, files: Sequence[str] = (),
                   model: str | None = None) -> TurnRecord:
        now = self._clock()
        user_id = f'usr_{uuid.uuid4().hex}'
        with self.database.transaction() as db:
            db.execute('INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?) '
                       'ON CONFLICT (id) DO UPDATE SET updated_at = excluded.updated_at',
                       (conversation_id, _title(prompt), now, now))
            db.execute("INSERT INTO messages (id, conversation_id, role, content, files, created_at, finished_at) "
                       "VALUES (?, ?, 'user', ?, ?, ?, ?)", (user_id, conversation_id, prompt, json.dumps(list(files)), now, now))
            db.execute("INSERT INTO messages (id, conversation_id, parent_id, role, status, model, created_at) "
                       "VALUES (?, ?, ?, 'assistant', 'running', ?, ?)", (message_id, conversation_id, user_id, model, now))
        return TurnRecord(self, conversation_id, message_id)

    def approval_decided(self, message_id: str, approval_id: str, approved: bool) -> None:
        with self.database.transaction() as db:
            db.execute("UPDATE approvals SET decision = ?, decided_at = ? WHERE message_id = ? AND id = ? AND decision = 'pending'",
                       ('approved' if approved else 'declined', self._clock(), message_id, approval_id))

    def save_task(self, task_id: str, kind: str, status: str, *, message_id: str | None = None, step_id: str | None = None,
                  input: Any = None, result: Any = None, error: str | None = None) -> None:
        """Creates or updates a background task; fields left as None keep their stored value."""
        now = self._clock()
        with self.database.transaction() as db:
            db.execute(
                'INSERT INTO tasks (id, kind, status, message_id, step_id, input, result, error, created_at, updated_at) '
                'VALUES (?, ?, ?, (SELECT id FROM messages WHERE id = ?), ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT (id) DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at, '
                'result = COALESCE(excluded.result, result), error = COALESCE(excluded.error, error)',
                (task_id, kind, status, message_id, step_id, _dump(input) or '{}', _dump(result), error, now, now))

    # ------------------------------------------------------------ reading
    def spent_since(self, since: float, currency: str = 'CNY') -> Decimal:
        """What finished agent turns started since `since` (a Unix time) cost."""
        row = self.database.query("SELECT COALESCE(SUM(cost), 0) FROM messages "
                                  "WHERE role = 'assistant' AND cost IS NOT NULL AND created_at >= ? AND currency = ?",
                                  (since, currency))[0]
        return Decimal(str(round(row[0], 6)))

    def task(self, task_id: str) -> dict[str, Any] | None:
        rows = self.database.query('SELECT * FROM tasks WHERE id = ?', (task_id,))
        if not rows:
            return None
        task = dict(rows[0])
        task['input'], task['result'] = _load(task['input']), _load(task['result'])
        return task

    def conversations(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        rows = self.database.query(
            'SELECT c.id, c.title, c.created_at, c.updated_at, COUNT(m.id) AS messages FROM conversations c '
            'LEFT JOIN messages m ON m.conversation_id = c.id GROUP BY c.id ORDER BY c.updated_at DESC LIMIT ? OFFSET ?',
            (limit, offset))
        return [dict(row) for row in rows]

    def conversation(self, conversation_id: str) -> dict[str, Any] | None:
        found = self.database.query('SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?',
                                    (conversation_id,))
        if not found:
            return None
        messages = [self._message(row) for row in self.database.query(
            'SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at, rowid', (conversation_id,))]
        by_id = {message['id']: message for message in messages}
        inside = 'SELECT id FROM messages WHERE conversation_id = ?'
        for row in self.database.query(f'SELECT * FROM steps WHERE message_id IN ({inside}) ORDER BY position', (conversation_id,)):
            step = dict(row)
            for key in ('input', 'output', 'citations', 'artifacts'):
                step[key] = _load(step[key])
            by_id[step.pop('message_id')]['steps'].append(step)
        for table, order in (('approvals', 'requested_at, rowid'), ('citations', 'rowid'), ('artifacts', 'rowid')):
            for row in self.database.query(f'SELECT * FROM {table} WHERE message_id IN ({inside}) ORDER BY {order}',
                                           (conversation_id,)):
                item = dict(row)
                by_id[item.pop('message_id')][table].append(item)
        return {**dict(found[0]), 'messages': messages}

    def delete_conversation(self, conversation_id: str) -> bool:
        with self.database.transaction() as db:
            return db.execute('DELETE FROM conversations WHERE id = ?', (conversation_id,)).rowcount > 0

    @staticmethod
    def _message(row: Any) -> dict[str, Any]:
        message = dict(row)
        message['files'] = _load(message['files']) or []
        message['tool_requests'] = _load(message['tool_requests']) or {}
        code, text = message.pop('error_code'), message.pop('error_message')
        message['error'] = {'code': code, 'message': text} if code else None
        return {**message, 'steps': [], 'approvals': [], 'citations': [], 'artifacts': []}


class TurnRecord:
    """Writes one turn's protocol events (agent/events.py) as they stream."""

    def __init__(self, log: AgentLog, conversation_id: str, message_id: str) -> None:
        self.conversation_id = conversation_id
        self.message_id = message_id
        self._log = log
        self._text: list[str] = []
        self._reasoning: list[str] = []
        self._usage: Mapping[str, Any] = {}
        self._error: tuple[str, str] | None = None
        self._steps = 0
        self._ended = False

    def record(self, event: Any) -> None:
        kind = event.type
        if kind == 'text.delta':
            self._text.append(event.text)
        elif kind == 'reasoning.delta':
            self._reasoning.append(event.text)
        elif kind == 'usage':
            self._usage = event.model_dump()
        elif kind == 'error':
            self._error = (event.code, event.message)
        elif kind == 'message.end':
            self._finish(event.status)
        elif kind in ('step.start', 'step.progress', 'step.end', 'approval.required', 'citation', 'artifact'):
            with self._log.database.transaction() as db:
                getattr(self, '_' + kind.replace('.', '_'))(db, event, self._log._clock())

    def close(self) -> None:
        """The stream ended. A turn that never reached `message.end` is stored as cancelled."""
        if not self._ended:
            self._finish('cancelled')

    def _step_start(self, db: Any, event: Any, now: float) -> None:
        self._steps += 1
        db.execute('INSERT OR REPLACE INTO steps (message_id, id, position, tool, label, input, started_at) '
                   'VALUES (?, ?, ?, ?, ?, ?, ?)',
                   (self.message_id, event.step_id, self._steps, event.tool, event.label, _dump(event.input), now))

    def _step_progress(self, db: Any, event: Any, now: float) -> None:
        db.execute('UPDATE steps SET progress = ?, detail = ? WHERE message_id = ? AND id = ?',
                   (event.progress, event.detail, self.message_id, event.step_id))

    def _step_end(self, db: Any, event: Any, now: float) -> None:
        db.execute('UPDATE steps SET status = ?, summary = ?, citations = ?, artifacts = ?, input = COALESCE(?, input), '
                   'output = ?, progress = CASE WHEN ? = \'completed\' THEN 1 ELSE progress END, finished_at = ? '
                   'WHERE message_id = ? AND id = ?',
                   (event.status, event.summary, json.dumps(event.citations), json.dumps(event.artifacts),
                    _dump(event.input), _dump(event.output), event.status, now, self.message_id, event.step_id))
        # An approval nobody answered (it timed out, or the turn stopped) expires with its step.
        db.execute("UPDATE approvals SET decision = 'expired', decided_at = ? "
                   "WHERE message_id = ? AND step_id = ? AND decision = 'pending'", (now, self.message_id, event.step_id))

    def _approval_required(self, db: Any, event: Any, now: float) -> None:
        estimate = event.cost_estimate
        db.execute('INSERT OR REPLACE INTO approvals (message_id, id, step_id, tool, arguments_summary, cost_amount, '
                   'cost_currency, requested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                   (self.message_id, event.approval_id, event.step_id, event.tool, event.arguments_summary,
                    estimate.amount if estimate else None, estimate.currency if estimate else None, now))

    def _citation(self, db: Any, event: Any, now: float) -> None:
        db.execute('INSERT OR REPLACE INTO citations (message_id, id, source_type, title, url, file_id, page, quote) '
                   'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                   (self.message_id, event.id, event.source_type, event.title, event.url, event.file_id, event.page, event.quote))

    def _artifact(self, db: Any, event: Any, now: float) -> None:
        db.execute('INSERT OR REPLACE INTO artifacts (message_id, id, kind, uri, title, created_at) VALUES (?, ?, ?, ?, ?, ?)',
                   (self.message_id, event.artifact_id, event.kind, event.uri, event.title, now))

    def _finish(self, status: str) -> None:
        self._ended = True
        usage, now = self._usage, self._log._clock()
        code, message = self._error or (None, None)
        with self._log.database.transaction() as db:
            db.execute(
                'UPDATE messages SET content = ?, reasoning = ?, status = ?, error_code = ?, error_message = ?, '
                'input_tokens = ?, output_tokens = ?, cache_read_tokens = ?, reasoning_tokens = ?, requests = ?, '
                'tool_requests = ?, cost = ?, currency = ?, finished_at = ? WHERE id = ?',
                (''.join(self._text), ''.join(self._reasoning), status, code, message,
                 usage.get('input_tokens', 0), usage.get('output_tokens', 0), usage.get('cache_read_tokens', 0),
                 usage.get('reasoning_tokens', 0), usage.get('requests', 0), json.dumps(usage.get('tool_requests') or {}),
                 usage.get('cost'), usage.get('currency'), now, self.message_id))
            db.execute("UPDATE steps SET status = 'cancelled', finished_at = ? WHERE message_id = ? AND status = 'running'",
                       (now, self.message_id))
            db.execute("UPDATE approvals SET decision = 'expired', decided_at = ? WHERE message_id = ? AND decision = 'pending'",
                       (now, self.message_id))
            db.execute('UPDATE conversations SET updated_at = ? WHERE id = ?', (now, self.conversation_id))
