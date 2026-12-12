"""One versioned task per conversation, written inside the exchange transaction."""
from app.schemas.clarification import RecoveryTask


class StaleChoice(ValueError):
    def __init__(self):
        super().__init__("选项已失效，请刷新会话或重新提问。")


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clarification_sessions (
          conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
          assistant_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
          task TEXT NOT NULL, updated_at REAL NOT NULL
        )
    """)


def current(conn, cid):
    row = conn.execute(
        "SELECT assistant_id, task FROM clarification_sessions WHERE conversation_id=?", (cid,)
    ).fetchone()
    if not row:
        return None, None
    task = RecoveryTask.model_validate_json(row[1])
    return (row[0], task) if task.pending else (None, None)


def document_turn(conn, cid, *, before=None):
    """A completed form may continue only if it is the immediately preceding turn."""
    row = conn.execute(
        """SELECT task FROM clarification_sessions WHERE conversation_id=? AND assistant_id=(
            SELECT MAX(id) FROM messages WHERE conversation_id=? AND role='assistant'
            AND (? IS NULL OR id < ?))""", (cid, cid, before, before)
    ).fetchone()
    if row:
        task = RecoveryTask.model_validate_json(row[0])
        if task.document_plan and task.status in {"WAITING_FOR_USER", "COMPLETED", "PARTIAL", "INSUFFICIENT"}:
            return task
    return None


def transition(conn, cid, assistant_id, task, now):
    _, old = current(conn, cid)
    if task and task.document_plan and task.revision > 1:
        old = document_turn(conn, cid, before=assistant_id)
    if task is None:
        if not old:
            return
        task = old.model_copy(update=dict(pending=None, alternative=None, status="CANCELLED", revision=old.revision+1))
    elif task.revision > 1 and (
        not old or old.session_id != task.session_id or old.revision != task.revision - 1
        or old.collection != task.collection
    ):
        raise StaleChoice()
    conn.execute("""
        INSERT INTO clarification_sessions VALUES (?, ?, ?, ?)
        ON CONFLICT(conversation_id) DO UPDATE SET
            assistant_id=excluded.assistant_id, task=excluded.task, updated_at=excluded.updated_at
    """, (cid, assistant_id, task.model_dump_json(), now))
