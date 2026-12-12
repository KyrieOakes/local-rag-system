"""
Conversation Store — SQLite-based persistence for chat conversations.

Stores conversation metadata + messages for the sidebar history feature.
Follows the same singleton + context-manager pattern as checksum_store.py.

Tables:
  conversations: id | title | summary | summary cursor/schema/revision/tokens | timestamps
  messages:      id | conversation_id | role | content | sources | routing | turn_id | timestamp

Thread-safe via SQLite WAL mode (enabled at connect time).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

from app.core.config import settings
from app.rag import clarification_store
from app.schemas.clarification import RecoveryTask

logger = logging.getLogger(__name__)

DB_PATH = Path(settings.conversation_db_path)
CONVERSATION_WRITE_LOCKS = 64

# ── Schema ──────────────────────────────────────────────────────────

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL DEFAULT '',
    summary_through_message_id INTEGER NOT NULL DEFAULT 0,
    summary_schema_version INTEGER NOT NULL DEFAULT 0,
    summary_revision INTEGER NOT NULL DEFAULT 0,
    summary_token_count INTEGER NOT NULL DEFAULT 0,
    summary_uploads_redacted INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  TEXT NOT NULL,
    role             TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    content          TEXT NOT NULL DEFAULT '',
    sources          TEXT,       -- JSON array or NULL
    routing          TEXT,       -- 'rag' | 'direct' | 'greeting' | NULL
    turn_id          TEXT,       -- optional idempotency key for one Q&A pair
    created_at       REAL NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_messages_conv_id ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_messages_created  ON messages(created_at);
CREATE INDEX IF NOT EXISTS idx_conversations_updated ON conversations(updated_at);

CREATE TABLE IF NOT EXISTS conversation_memory_jobs (
    conversation_id TEXT PRIMARY KEY,
    requested_through_message_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending', 'running', 'retry', 'dead')),
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    lease_owner TEXT,
    lease_until REAL,
    last_error_code TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_memory_jobs_due
ON conversation_memory_jobs(status, available_at);
"""

# A pre-redaction summary may contain a literal local excerpt or filename.
# Read it as unsummarized only if its covered turns include an upload. For a
# legacy half-turn cursor check the matching assistant too. A missing cursor
# gives no trusted boundary. Keep this predicate identical for readers, the
# compare-and-set write and worker backfill; the stored transcript is untouched.
_UNSAFE_UPLOAD_SUMMARY = """
    c.summary_uploads_redacted = 0 AND c.summary <> '' AND EXISTS (
        SELECT 1 FROM messages a
        WHERE a.conversation_id = c.id AND a.role = 'assistant'
          AND a.routing GLOB 'upload*'
          AND (c.summary_through_message_id = 0 OR a.id <= COALESCE((
              SELECT MIN(b.id) FROM messages b
              WHERE b.conversation_id = c.id AND b.role = 'assistant'
                AND b.id >= c.summary_through_message_id
          ), c.summary_through_message_id))
    )
"""


def _history_hint(task_json: str | None, sources_json: str | None) -> dict:
    """Describe the last saved turn, never an inference about the whole conversation."""
    if not task_json:
        return {}
    try:
        task = RecoveryTask.model_validate_json(task_json)
        if task.collection != settings.qdrant_collection:
            return {}
        if task.pending:
            if (task.status == "WAITING_FOR_USER" and (task.document_selection or task.document_plan or (
                    settings.memory_recovery_enabled and settings.adaptive_clarification_enabled))):
                return {"awaiting_choice": True}
            return {}
        if task.status not in {"COMPLETED", "INSUFFICIENT"} or not sources_json:
            return {}
        refs = json.loads(sources_json)
    except (ValueError, RecursionError):
        # Missing or malformed legacy metadata must not hide other chats.
        return {}
    if not isinstance(refs, list) or not refs:
        return {}
    from app.rag.ingestion.ingest_pipeline import group_metadata

    group = None
    for ref in refs:
        if not isinstance(ref, dict) or not all(
            isinstance(ref.get(k), str) and ref[k].strip()
            for k in ("source", "document_id", "version_id", "group_id", "evidence_id")
        ):
            return {}
        actual = group_metadata(ref["source"], ref["document_id"])
        if (actual["group_type"] == "document" or actual["group_id"] != ref["group_id"]
                or (group and group != actual) or (task.selected_group and task.selected_group != ref["group_id"])):
            return {}
        group = actual
    name = group["group_name"]
    if name in ("", ".", "..") or len(name) > 150 or not name.isprintable():
        return {}
    return {"last_source_group": name}


# ── Public API ──────────────────────────────────────────────────────

class ConversationStore:
    """Thread-safe SQLite store for chat conversations."""

    def __init__(
        self,
        db_path: Path = DB_PATH,
        busy_timeout_ms: int | None = None,
    ):
        self._db_path = db_path
        self._busy_timeout_ms = (
            settings.sqlite_busy_timeout_ms
            if busy_timeout_ms is None
            else busy_timeout_ms
        )
        if self._busy_timeout_ms < 1:
            raise ValueError("busy_timeout_ms must be at least 1")
        self._lock = threading.Lock()
        self._conversation_write_locks = [
            threading.Lock() for _ in range(CONVERSATION_WRITE_LOCKS)
        ]
        self._initialized = False
        self._init_db()

    # ── init ────────────────────────────────────────────────────────

    def _init_db(self):
        """Create tables and enable WAL mode."""
        db_path_str = str(self._db_path)
        with self._lock:
            conn = sqlite3.connect(
                db_path_str,
                timeout=self._busy_timeout_ms / 1000,
            )
            try:
                conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.executescript(SCHEMA_SQL)
                conversation_columns = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(conversations)").fetchall()
                }
                if "summary" not in conversation_columns:
                    conn.execute(
                        "ALTER TABLE conversations "
                        "ADD COLUMN summary TEXT NOT NULL DEFAULT ''"
                    )
                if "summary_through_message_id" not in conversation_columns:
                    conn.execute(
                        "ALTER TABLE conversations "
                        "ADD COLUMN summary_through_message_id INTEGER NOT NULL DEFAULT 0"
                    )
                if "summary_schema_version" not in conversation_columns:
                    conn.execute(
                        "ALTER TABLE conversations "
                        "ADD COLUMN summary_schema_version INTEGER NOT NULL DEFAULT 0"
                    )
                if "summary_revision" not in conversation_columns:
                    conn.execute(
                        "ALTER TABLE conversations "
                        "ADD COLUMN summary_revision INTEGER NOT NULL DEFAULT 0"
                    )
                if "summary_token_count" not in conversation_columns:
                    conn.execute(
                        "ALTER TABLE conversations "
                        "ADD COLUMN summary_token_count INTEGER NOT NULL DEFAULT 0"
                    )
                if "summary_uploads_redacted" not in conversation_columns:
                    conn.execute(
                        "ALTER TABLE conversations "
                        "ADD COLUMN summary_uploads_redacted INTEGER NOT NULL DEFAULT 0"
                    )
                message_columns = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(messages)").fetchall()
                }
                if "turn_id" not in message_columns:
                    conn.execute("ALTER TABLE messages ADD COLUMN turn_id TEXT")
                conn.execute(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_turn_role
                    ON messages(conversation_id, turn_id, role)
                    WHERE turn_id IS NOT NULL
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_messages_conversation_order
                    ON messages(conversation_id, id)
                    """
                )
                clarification_store.initialize(conn)
                conn.commit()
                self._initialized = True
            finally:
                conn.close()

    def _get_conn(self) -> sqlite3.Connection:
        """Get a new connection (WAL mode allows concurrent reads)."""
        conn = sqlite3.connect(
            str(self._db_path),
            timeout=self._busy_timeout_ms / 1000,
        )
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.row_factory = sqlite3.Row
        return conn

    def _conversation_lock(self, conversation_id: str) -> threading.Lock:
        """Return a bounded striped lock for writes to one conversation."""
        index = hash(conversation_id) % len(self._conversation_write_locks)
        return self._conversation_write_locks[index]

    # ── conversation CRUD ───────────────────────────────────────────

    def list_conversations(self) -> list[dict]:
        """Return all conversations ordered by most-recently-updated, with message counts."""
        if not self._initialized:
            raise RuntimeError("Conversation store is not initialized")
        # Both subqueries use idx_messages_conv_id. Only the last message can
        # own a hint. Stream rows, with a bound on optional metadata per row.
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       (SELECT COUNT(*) FROM messages WHERE conversation_id = c.id) AS message_count,
                       CASE WHEN length(CAST(a.task AS BLOB)) <= 131072 THEN a.task END AS task_json,
                       CASE WHEN a.assistant_id IS NOT NULL AND length(CAST(m.sources AS BLOB)) <= 131072
                            THEN m.sources END AS refs_json
                FROM conversations c
                LEFT JOIN messages m ON m.id = (
                    SELECT id FROM messages WHERE conversation_id = c.id ORDER BY id DESC LIMIT 1
                )
                LEFT JOIN clarification_sessions a ON a.conversation_id = c.id
                     AND a.assistant_id = m.id AND m.role = 'assistant'
                ORDER BY c.updated_at DESC
            """)
            summaries = []
            for row in rows:
                item = dict(row)
                item.update(_history_hint(item.pop("task_json"), item.pop("refs_json")))
                summaries.append(item)
            return summaries

    def pending_task(self, conversation_id: str) -> RecoveryTask | None:
        if not self._initialized:
            self._init_db()
        with self._get_conn() as conn:
            return clarification_store.current(conn, conversation_id)[1]

    def document_turn(self, conversation_id: str) -> RecoveryTask | None:
        if not self._initialized:
            self._init_db()
        with self._get_conn() as conn:
            task = clarification_store.document_turn(conn, conversation_id)
            return task if task and task.collection == settings.qdrant_collection else None

    def form_document_ids(self, conversation_id: str) -> set[str]:
        """Read only protected source IDs, even after a change of topic.

        A form reply references a single document across all its citations.
        Do not load prior answers, quoted passages or filenames into Python.
        """
        if not self._initialized:
            raise RuntimeError("Conversation store is not initialized")
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT DISTINCT CASE WHEN json_valid(sources)
                    THEN json_extract(sources, '$[0].document_id') END AS doc_id
                FROM messages
                WHERE conversation_id=? AND role='assistant' AND routing GLOB 'upload_form*'
            """, (conversation_id,))
            return {doc_id for (doc_id,) in rows if isinstance(doc_id, str) and doc_id.strip()}

    def latest_reply(self, conversation_id: str) -> tuple[str | None, list[dict]]:
        """Read the route and sources from the same last completed exchange."""
        if not self._initialized:
            return None, []
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT role, routing, sources FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
        if not row or row["role"] != "assistant":
            return None, []
        return row["routing"], json.loads(row["sources"]) if row["sources"] else []

    def recent_exchanges(self, conversation_id: str) -> list[tuple[str, str | None, list[dict]]]:
        """Newest first. Return only adjacent completed turns, never assistant prose."""
        if not self._initialized:
            return []
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT role, turn_id, routing,
                       CASE WHEN role='user' AND length(content) <= 600 THEN content END AS question,
                       CASE WHEN role='assistant' AND length(CAST(sources AS BLOB)) <= 262144
                            THEN sources END AS refs
                FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 6
            """, (conversation_id,)).fetchall()
        turns = []
        for reply, user in zip(rows[::2], rows[1::2]):
            if (reply["role"] != "assistant" or user["role"] != "user"
                    or reply["turn_id"] != user["turn_id"]):
                break
            refs = json.loads(reply["refs"]) if reply["refs"] else []
            turns.append((user["question"] or "", reply["routing"], refs))
        return turns

    def latest_sources(self, conversation_id: str) -> list[dict]:
        """Use only the immediately preceding saved reply to ground a short follow-up."""
        return self.latest_reply(conversation_id)[1]

    def get_conversation(self, conversation_id: str) -> dict | None:
        """Return a conversation with all its messages, or None if not found."""
        if not self._initialized:
            raise RuntimeError("Conversation store is not initialized")
        with self._get_conn() as conn:
            conv = conn.execute(
                "SELECT * FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if not conv:
                return None

            msgs = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()

            assistant_id, task = clarification_store.current(conn, conversation_id)
            result = dict(conv)
            result.pop("summary_uploads_redacted", None)
            result["messages"] = [
                {
                    **({"clarification": task.pending.model_dump()} if (
                        task and assistant_id == m["id"] and task.collection == settings.qdrant_collection
                        and (task.document_selection or task.document_plan or (
                            settings.adaptive_clarification_enabled and settings.memory_recovery_enabled))
                    ) else {}),
                    "role": m["role"],
                    "content": m["content"],
                    "sources": json.loads(m["sources"]) if m["sources"] else None,
                    "routing": m["routing"],
                    "created_at": m["created_at"],
                }
                for m in msgs
            ]
            return result

    def delete_conversation(self, conversation_id: str) -> bool:
        """Delete a conversation and its messages. Returns True if deleted."""
        if not self._initialized:
            raise RuntimeError("Conversation store is not initialized")
        with self._conversation_lock(conversation_id):
            with self._get_conn() as conn:
                cur = conn.execute(
                    "DELETE FROM conversations WHERE id = ?",
                    (conversation_id,),
                )
                conn.commit()
                deleted = cur.rowcount > 0
                if deleted:
                    logger.info("Deleted conversation %s", conversation_id)
                return deleted

    # ── message helpers ─────────────────────────────────────────────

    def get_context_state(self, conversation_id: str) -> dict | None:
        """Return rolling summary and only messages not covered by that summary."""
        if not self._initialized:
            return None
        with self._get_conn() as conn:
            conversation = conn.execute(
                f"""
                SELECT summary, summary_through_message_id,
                       summary_schema_version, summary_revision,
                       summary_token_count, ({_UNSAFE_UPLOAD_SUMMARY}) AS rebuild
                FROM conversations AS c
                WHERE c.id = ?
                """,
                (conversation_id,),
            ).fetchone()
            if not conversation:
                return None
            if conversation["rebuild"]:
                conversation = dict(conversation, summary="", summary_through_message_id=0,
                                    summary_schema_version=0, summary_token_count=0)

            messages = conn.execute(
                """
                SELECT id, role, content, turn_id, routing
                FROM messages
                WHERE conversation_id = ? AND id > ?
                ORDER BY id ASC
                """,
                (
                    conversation_id,
                    conversation["summary_through_message_id"],
                ),
            ).fetchall()
            # Older compaction code could advance the cursor after a user
            # message. Re-include that boundary message once so the new
            # turn-aware window can heal the legacy half-turn on its next
            # successful structured compaction.
            if messages and messages[0]["role"] == "assistant":
                boundary = conn.execute(
                    """
                    SELECT id, role, content, turn_id, routing
                    FROM messages
                    WHERE conversation_id = ? AND id = ?
                    """,
                    (
                        conversation_id,
                        conversation["summary_through_message_id"],
                    ),
                ).fetchone()
                if (
                    boundary
                    and boundary["role"] == "user"
                    and (
                        boundary["turn_id"] is None
                        or messages[0]["turn_id"] is None
                        or boundary["turn_id"] == messages[0]["turn_id"]
                    )
                ):
                    messages.insert(0, boundary)
            # The transcript stays local. A later general question or compaction
            # must not implicitly authorize sending filenames, excerpts or fields.
            context = [dict(message) for message in messages]
            for i, message in enumerate(context):
                route = message.pop("routing") or ""
                if message["role"] == "assistant" and route.startswith("upload"):
                    message["content"] = "已在当前文档范围内处理，具体信息仅在原会话中显示。"
                    if i and context[i - 1]["role"] == "user":
                        context[i - 1]["content"] = "整理文档信息"
            return {
                "summary": conversation["summary"],
                "summary_through_message_id": conversation[
                    "summary_through_message_id"
                ],
                "summary_schema_version": conversation["summary_schema_version"],
                "summary_revision": conversation["summary_revision"],
                "summary_token_count": conversation["summary_token_count"],
                "messages": context,
            }

    def update_context_summary(
        self,
        conversation_id: str,
        summary: str,
        through_message_id: int,
        *,
        summary_schema_version: int = 1,
        summary_token_count: int = 0,
    ) -> bool:
        """Atomically advance the structured-summary cursor and revision."""
        with self._conversation_lock(conversation_id):
            with self._get_conn() as conn:
                cursor = conn.execute(
                    f"""
                    UPDATE conversations AS c
                    SET summary = ?,
                        summary_through_message_id = ?,
                        summary_schema_version = ?,
                        summary_revision = summary_revision + 1,
                        summary_uploads_redacted = 1,
                        summary_token_count = ?
                    WHERE c.id = ?
                      AND CASE WHEN ({_UNSAFE_UPLOAD_SUMMARY}) THEN 0
                               ELSE c.summary_through_message_id END < ?
                    """,
                    (
                        summary,
                        through_message_id,
                        summary_schema_version,
                        summary_token_count,
                        conversation_id,
                        through_message_id,
                    ),
                )
                conn.commit()
                return cursor.rowcount > 0

    def _upsert_memory_job(
        self,
        conn: sqlite3.Connection,
        conversation_id: str,
        through_message_id: int,
        now: float,
    ) -> None:
        """Coalesce one durable memory request per conversation."""
        available_at = now + settings.memory_job_debounce_seconds
        conn.execute(
            """
            INSERT INTO conversation_memory_jobs (
                conversation_id, requested_through_message_id, status,
                attempts, available_at, lease_owner, lease_until,
                last_error_code, created_at, updated_at
            )
            VALUES (?, ?, 'pending', 0, ?, NULL, NULL, NULL, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                requested_through_message_id = MAX(
                    requested_through_message_id,
                    excluded.requested_through_message_id
                ),
                status = CASE
                    WHEN status = 'running' THEN 'running'
                    ELSE 'pending'
                END,
                attempts = CASE WHEN status = 'running' THEN attempts ELSE 0 END,
                available_at = CASE
                    WHEN status = 'running' THEN available_at
                    ELSE excluded.available_at
                END,
                lease_owner = CASE
                    WHEN status = 'running' THEN lease_owner
                    ELSE NULL
                END,
                lease_until = CASE
                    WHEN status = 'running' THEN lease_until
                    ELSE NULL
                END,
                last_error_code = NULL,
                updated_at = excluded.updated_at
            """,
            (
                conversation_id,
                through_message_id,
                available_at,
                now,
                now,
            ),
        )

    def backfill_memory_jobs(self) -> int:
        """Queue existing unsummarized conversations after upgrades/restarts."""
        now = time.time()
        queued = 0
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                f"""
                SELECT c.id AS conversation_id, MAX(m.id) AS through_message_id
                FROM conversations c
                JOIN messages m ON m.conversation_id = c.id
                LEFT JOIN conversation_memory_jobs j ON j.conversation_id = c.id
                WHERE j.conversation_id IS NULL
                GROUP BY c.id
                HAVING MAX(m.id) > c.summary_through_message_id OR ({_UNSAFE_UPLOAD_SUMMARY})
                """
            ).fetchall()
            for row in rows:
                self._upsert_memory_job(
                    conn,
                    row["conversation_id"],
                    row["through_message_id"],
                    now,
                )
                queued += 1
            conn.commit()
        return queued

    def claim_due_memory_job(
        self,
        worker_id: str,
        *,
        lease_seconds: float,
        now: float | None = None,
    ) -> dict | None:
        """Atomically claim one due or lease-expired memory job."""
        current = time.time() if now is None else now
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT *
                FROM conversation_memory_jobs
                WHERE (
                    status IN ('pending', 'retry') AND available_at <= ?
                ) OR (
                    status = 'running' AND lease_until IS NOT NULL AND lease_until <= ?
                )
                ORDER BY available_at ASC, created_at ASC
                LIMIT 1
                """,
                (current, current),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            attempts = row["attempts"] + 1
            lease_until = current + lease_seconds
            conn.execute(
                """
                UPDATE conversation_memory_jobs
                SET status = 'running', attempts = ?, lease_owner = ?,
                    lease_until = ?, updated_at = ?
                WHERE conversation_id = ?
                """,
                (
                    attempts,
                    worker_id,
                    lease_until,
                    current,
                    row["conversation_id"],
                ),
            )
            conn.commit()
            result = dict(row)
            result.update(
                {
                    "status": "running",
                    "attempts": attempts,
                    "lease_owner": worker_id,
                    "lease_until": lease_until,
                    "claimed_through_message_id": row[
                        "requested_through_message_id"
                    ],
                }
            )
            return result

    def complete_memory_job(
        self,
        conversation_id: str,
        worker_id: str,
        claimed_through_message_id: int,
        *,
        needs_follow_up: bool = False,
        now: float | None = None,
    ) -> bool:
        """Acknowledge a claim without deleting a concurrently newer request."""
        current = time.time() if now is None else now
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT requested_through_message_id, lease_owner
                FROM conversation_memory_jobs
                WHERE conversation_id = ?
                """,
                (conversation_id,),
            ).fetchone()
            if row is None or row["lease_owner"] != worker_id:
                conn.rollback()
                return False
            if (
                needs_follow_up
                or row["requested_through_message_id"] > claimed_through_message_id
            ):
                conn.execute(
                    """
                    UPDATE conversation_memory_jobs
                    SET status = 'pending', attempts = 0, available_at = ?,
                        lease_owner = NULL, lease_until = NULL,
                        last_error_code = NULL, updated_at = ?
                    WHERE conversation_id = ? AND lease_owner = ?
                    """,
                    (current, current, conversation_id, worker_id),
                )
            else:
                conn.execute(
                    """
                    DELETE FROM conversation_memory_jobs
                    WHERE conversation_id = ? AND lease_owner = ?
                    """,
                    (conversation_id, worker_id),
                )
            conn.commit()
            return True

    def retry_memory_job(
        self,
        conversation_id: str,
        worker_id: str,
        *,
        error_code: str,
        max_attempts: int,
        retry_base_seconds: float,
        now: float | None = None,
    ) -> str | None:
        """Persist retry/dead state with exponential backoff."""
        current = time.time() if now is None else now
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT attempts, lease_owner
                FROM conversation_memory_jobs
                WHERE conversation_id = ?
                """,
                (conversation_id,),
            ).fetchone()
            if row is None or row["lease_owner"] != worker_id:
                conn.rollback()
                return None
            if row["attempts"] >= max_attempts:
                status = "dead"
                available_at = current
            else:
                status = "retry"
                available_at = current + retry_base_seconds * (
                    2 ** max(0, row["attempts"] - 1)
                )
            conn.execute(
                """
                UPDATE conversation_memory_jobs
                SET status = ?, available_at = ?, lease_owner = NULL,
                    lease_until = NULL, last_error_code = ?, updated_at = ?
                WHERE conversation_id = ?
                """,
                (
                    status,
                    available_at,
                    error_code[:64],
                    current,
                    conversation_id,
                ),
            )
            conn.commit()
            return status

    def get_memory_job(self, conversation_id: str) -> dict | None:
        """Return durable job state for tests and local observability."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM conversation_memory_jobs WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            return dict(row) if row else None

    def save_exchange(
        self,
        conversation_id: str,
        user_message: str,
        assistant_message: str,
        sources: list | None = None,
        routing: str | None = None,
        turn_id: str | None = None,
        task: RecoveryTask | None = None,
    ) -> bool:
        """
        Save a complete Q&A exchange (user message + assistant reply).

        Creates the conversation on first call; appends messages on subsequent calls.
        The title is set from the first user message (first 60 chars).
        ``turn_id`` is an optional idempotency key. Repeating a completed turn
        with the same ID is a no-op, while legacy callers without a turn ID
        retain the original append-only behavior. Returns True on success.
        """
        if not self._initialized:
            self._init_db()
        now = time.time()
        title = user_message[:60] + ("..." if len(user_message) > 60 else "")
        sources_json = json.dumps(sources, ensure_ascii=False) if sources else None

        try:
            with self._conversation_lock(conversation_id):
                conn = self._get_conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")

                    if turn_id is not None:
                        existing_count = conn.execute(
                            """
                            SELECT COUNT(*)
                            FROM messages
                            WHERE conversation_id = ? AND turn_id = ?
                            """,
                            (conversation_id, turn_id),
                        ).fetchone()[0]
                        if existing_count >= 2:
                            if task:
                                raise clarification_store.StaleChoice()
                            assistant_id = conn.execute(
                                """
                                SELECT id FROM messages
                                WHERE conversation_id = ? AND turn_id = ?
                                      AND role = 'assistant'
                                ORDER BY id DESC LIMIT 1
                                """,
                                (conversation_id, turn_id),
                            ).fetchone()[0]
                            self._upsert_memory_job(
                                conn,
                                conversation_id,
                                assistant_id,
                                now,
                            )
                            conn.commit()
                            logger.debug(
                                "Skipped duplicate turn %s for conversation %s",
                                turn_id,
                                conversation_id,
                            )
                            return True

                    # Upsert conversation: create if new, update timestamp if exists
                    conn.execute("""
                        INSERT INTO conversations (id, title, created_at, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            updated_at = excluded.updated_at
                    """, (conversation_id, title, now, now))

                    insert_prefix = "INSERT OR IGNORE" if turn_id is not None else "INSERT"

                    # Insert user message
                    conn.execute(f"""
                        {insert_prefix} INTO messages (
                            conversation_id, role, content, sources, routing,
                            turn_id, created_at
                        )
                        VALUES (?, 'user', ?, NULL, NULL, ?, ?)
                    """, (conversation_id, user_message, turn_id, now))

                    # Insert assistant message
                    assistant_cursor = conn.execute(f"""
                        {insert_prefix} INTO messages (
                            conversation_id, role, content, sources, routing,
                            turn_id, created_at
                        )
                        VALUES (?, 'assistant', ?, ?, ?, ?, ?)
                    """, (
                        conversation_id,
                        assistant_message,
                        sources_json,
                        routing,
                        turn_id,
                        now,
                    ))

                    if turn_id is not None:
                        saved_count = conn.execute(
                            """
                            SELECT COUNT(*)
                            FROM messages
                            WHERE conversation_id = ? AND turn_id = ?
                            """,
                            (conversation_id, turn_id),
                        ).fetchone()[0]
                        if saved_count != 2:
                            raise sqlite3.IntegrityError(
                                f"incomplete exchange for turn_id={turn_id}"
                            )

                    if turn_id is not None:
                        assistant_row = conn.execute(
                            """
                            SELECT id FROM messages
                            WHERE conversation_id = ? AND turn_id = ?
                                  AND role = 'assistant'
                            ORDER BY id DESC LIMIT 1
                            """,
                            (conversation_id, turn_id),
                        ).fetchone()
                        assistant_message_id = assistant_row[0] if assistant_row else None
                    else:
                        assistant_message_id = assistant_cursor.lastrowid
                    if not assistant_message_id:
                        raise sqlite3.IntegrityError(
                            "assistant message ID was not created"
                        )
                    clarification_store.transition(conn, conversation_id, assistant_message_id, task, now)
                    self._upsert_memory_job(
                        conn,
                        conversation_id,
                        assistant_message_id,
                        now,
                    )

                    conn.commit()
                    logger.debug("Saved exchange for conversation %s", conversation_id)
                    return True
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()
        except clarification_store.StaleChoice:
            raise
        except Exception as exc:
            logger.warning("Failed to save exchange for %s: %s", conversation_id, exc)
            return False


# ── Module-level singleton ──────────────────────────────────────────

_store: ConversationStore | None = None
_store_lock = threading.Lock()


def get_conversation_store() -> ConversationStore:
    """Return the module-level singleton ConversationStore."""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = ConversationStore()
    return _store
