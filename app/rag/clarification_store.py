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


def transition(conn, cid, assistant_id, task, now):
    _, old = current(conn, cid)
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
