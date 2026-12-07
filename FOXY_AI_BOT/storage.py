"""Persistent storage for FOXY AI.

Uses PostgreSQL when DATABASE_URL is configured (recommended for Render).
Falls back to SQLite for local development. Render Free's local filesystem is
ephemeral, so SQLite data is NOT durable across redeploys/restarts there.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
import sqlite3
import json
import re
import time
import unicodedata
import threading

from settings import DATABASE_PATH, DATABASE_URL, MAX_AI_HISTORY

USE_POSTGRES = DATABASE_URL.lower().startswith(("postgres://", "postgresql://"))

# All adapters share this module in one process. Serialize schema creation and
# run migrations once before asynchronous platform tasks start.
_DB_INITIALIZED = False
_DB_INIT_LOCK = threading.Lock()


@contextmanager
def _connect() -> Iterator[Any]:
    """Open a short-lived DB connection and always commit/rollback + close."""
    if USE_POSTGRES:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - deployment configuration error
            raise RuntimeError(
                "DATABASE_URL is set, but psycopg is not installed. Install requirements.txt again."
            ) from exc
        conn = psycopg.connect(
            DATABASE_URL,
            connect_timeout=12,
            row_factory=dict_row,
        )
    else:
        DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DATABASE_PATH, timeout=15)
        conn.row_factory = sqlite3.Row

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _execute(db: Any, sql: str, params: tuple[Any, ...] | list[Any] = ()):
    """Run SQL with portable ? placeholders for SQLite and PostgreSQL."""
    if USE_POSTGRES:
        sql = sql.replace("?", "%s")
    return db.execute(sql, params)


def _insert_id(db: Any, sql: str, params: tuple[Any, ...]) -> int:
    if USE_POSTGRES:
        row = _execute(db, sql + " RETURNING id", params).fetchone()
        return int(row["id"])
    cursor = _execute(db, sql, params)
    return int(cursor.lastrowid)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _init_db_schema() -> None:
    """Create all tables without deleting existing data."""
    if USE_POSTGRES:
        statements = [
            """CREATE TABLE IF NOT EXISTS memories (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                note TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS history (
                id BIGSERIAL PRIMARY KEY,
                chat_id TEXT NOT NULL,
                user_id BIGINT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_history_chat_user ON history(chat_id,user_id,id)",
            """CREATE TABLE IF NOT EXISTS group_settings (
                chat_id TEXT PRIMARY KEY,
                antilink INTEGER NOT NULL DEFAULT 0,
                antispam INTEGER NOT NULL DEFAULT 0,
                antirepeat INTEGER NOT NULL DEFAULT 0,
                welcome_enabled INTEGER NOT NULL DEFAULT 0,
                welcome_text TEXT NOT NULL DEFAULT '',
                bad_words TEXT NOT NULL DEFAULT '',
                previous_permissions TEXT NOT NULL DEFAULT '',
                rules TEXT NOT NULL DEFAULT '',
                speaker_enabled INTEGER NOT NULL DEFAULT 1,
                speaker_reenable_at TEXT NOT NULL DEFAULT '',
                reply_style TEXT NOT NULL DEFAULT 'casual',
                locked_types TEXT NOT NULL DEFAULT '[]',
                special_users TEXT NOT NULL DEFAULT '[]',
                exempt_users TEXT NOT NULL DEFAULT '[]',
                soft_muted_users TEXT NOT NULL DEFAULT '[]',
                soft_mutes TEXT NOT NULL DEFAULT '{}',
                nicknames TEXT NOT NULL DEFAULT '{}',
                originals TEXT NOT NULL DEFAULT '{}',
                link_warn INTEGER NOT NULL DEFAULT 0,
                group_installed INTEGER NOT NULL DEFAULT 0,
                group_owner_id TEXT NOT NULL DEFAULT '',
                group_admins TEXT NOT NULL DEFAULT '[]',
                welcome_gif_id TEXT NOT NULL DEFAULT '',
                voice_call_slug TEXT NOT NULL DEFAULT ''
            )""",
            """CREATE TABLE IF NOT EXISTS warnings (
                chat_id TEXT NOT NULL,
                user_id BIGINT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id,user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS moderation_log (
                id BIGSERIAL PRIMARY KEY,
                chat_id TEXT NOT NULL,
                actor_id BIGINT,
                target_id BIGINT,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS group_stats (
                chat_id TEXT PRIMARY KEY,
                message_count BIGINT NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE IF NOT EXISTS user_group_stats (
                chat_id TEXT NOT NULL,
                user_id BIGINT NOT NULL,
                message_count BIGINT NOT NULL DEFAULT 0,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                PRIMARY KEY(chat_id,user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS bot_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS learning_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS ai_pending_requests (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                expires_at BIGINT NOT NULL,
                PRIMARY KEY(platform,chat_id,user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS release_notice_deliveries (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                release_id TEXT NOT NULL,
                notified_at TEXT NOT NULL,
                PRIMARY KEY(platform,chat_id,release_id)
            )""",
            """CREATE TABLE IF NOT EXISTS learning_documents (
                id BIGSERIAL PRIMARY KEY,
                filename TEXT NOT NULL UNIQUE,
                size_bytes BIGINT NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                created_by BIGINT NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS learning_chunks (
                id BIGSERIAL PRIMARY KEY,
                document_id BIGINT NOT NULL REFERENCES learning_documents(id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                search_text TEXT NOT NULL,
                UNIQUE(document_id,chunk_index)
            )""",
            "CREATE INDEX IF NOT EXISTS idx_learning_chunks_document ON learning_chunks(document_id)",
            """CREATE TABLE IF NOT EXISTS shared_knowledge (
                id BIGSERIAL PRIMARY KEY,
                content TEXT NOT NULL,
                created_by BIGINT NOT NULL,
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS knowledge_suggestions (
                id BIGSERIAL PRIMARY KEY,
                content TEXT NOT NULL,
                suggested_by BIGINT NOT NULL,
                source_platform TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )""",
            """CREATE TABLE IF NOT EXISTS platform_events (
                id BIGSERIAL PRIMARY KEY,
                platform TEXT NOT NULL,
                event_type TEXT NOT NULL,
                command TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'received',
                error_code TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_platform_events_created ON platform_events(id DESC)",
            """CREATE TABLE IF NOT EXISTS access_control (
                user_id BIGINT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','revoked')),
                requested_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approved_by BIGINT
            )""",
            """CREATE TABLE IF NOT EXISTS challenge_rounds (
                chat_id TEXT PRIMARY KEY,
                challenge_date TEXT NOT NULL,
                challenge_id TEXT NOT NULL,
                solved_by TEXT NOT NULL DEFAULT '',
                solved_name TEXT NOT NULL DEFAULT ''
            )""",
            """CREATE TABLE IF NOT EXISTS challenge_scores (
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                points INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id,user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS polls (
                id BIGSERIAL PRIMARY KEY,
                chat_id TEXT NOT NULL,
                creator_id TEXT NOT NULL,
                creator_name TEXT NOT NULL DEFAULT '',
                question TEXT NOT NULL,
                options TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','closed')),
                created_at TEXT NOT NULL,
                closed_at TEXT NOT NULL DEFAULT ''
            )""",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_polls_one_active_per_chat ON polls(chat_id) WHERE status='active'",
            """CREATE TABLE IF NOT EXISTS poll_votes (
                poll_id BIGINT NOT NULL,
                user_id TEXT NOT NULL,
                option_index INTEGER NOT NULL,
                voted_at TEXT NOT NULL,
                PRIMARY KEY(poll_id,user_id)
            )""",
            """CREATE TABLE IF NOT EXISTS community_ideas (
                id BIGSERIAL PRIMARY KEY,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done')),
                created_at TEXT NOT NULL,
                reviewed_at TEXT NOT NULL DEFAULT ''
            )""",
        ]
        with _connect() as db:
            for statement in statements:
                db.execute(statement)
            db.execute(
                "ALTER TABLE learning_chunks ADD COLUMN IF NOT EXISTS search_text TEXT NOT NULL DEFAULT ''"
            )
            db.execute(
                "UPDATE learning_chunks SET search_text=content WHERE search_text=''"
            )
            for statement in (
                "ALTER TABLE knowledge_suggestions ADD COLUMN IF NOT EXISTS source_platform TEXT NOT NULL DEFAULT ''",
            ):
                db.execute(statement)
            for statement in (
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS antirepeat INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS welcome_enabled INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS welcome_text TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS bad_words TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS previous_permissions TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS speaker_enabled INTEGER NOT NULL DEFAULT 1",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS speaker_reenable_at TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS reply_style TEXT NOT NULL DEFAULT 'casual'",
                "ALTER TABLE knowledge_suggestions ADD COLUMN IF NOT EXISTS source_platform TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS locked_types TEXT NOT NULL DEFAULT '[]'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS special_users TEXT NOT NULL DEFAULT '[]'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS exempt_users TEXT NOT NULL DEFAULT '[]'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS soft_muted_users TEXT NOT NULL DEFAULT '[]'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS soft_mutes TEXT NOT NULL DEFAULT '{}'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS nicknames TEXT NOT NULL DEFAULT '{}'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS originals TEXT NOT NULL DEFAULT '{}'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS link_warn INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS group_installed INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS group_owner_id TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS group_admins TEXT NOT NULL DEFAULT '[]'",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS welcome_gif_id TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS voice_call_slug TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE group_settings ADD COLUMN IF NOT EXISTS speaker_reenable_at TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE knowledge_suggestions ADD COLUMN IF NOT EXISTS source_platform TEXT NOT NULL DEFAULT ''",
            ):
                db.execute(statement)
        return

    # SQLite schema remains compatible with existing local databases.
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS memories (
                user_id INTEGER NOT NULL,
                note TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user','assistant')),
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_history_chat_user ON history(chat_id,user_id,id);
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id TEXT PRIMARY KEY,
                antilink INTEGER NOT NULL DEFAULT 0,
                antispam INTEGER NOT NULL DEFAULT 0,
                rules TEXT NOT NULL DEFAULT '',
                speaker_enabled INTEGER NOT NULL DEFAULT 1,
                speaker_reenable_at TEXT NOT NULL DEFAULT '',
                reply_style TEXT NOT NULL DEFAULT 'casual'
            );
            CREATE TABLE IF NOT EXISTS warnings (
                chat_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS moderation_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                actor_id INTEGER,
                target_id INTEGER,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS group_stats (
                chat_id TEXT PRIMARY KEY,
                message_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS user_group_stats (
                chat_id TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                message_count INTEGER NOT NULL DEFAULT 0,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                PRIMARY KEY(chat_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS bot_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS learning_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ai_pending_requests (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                PRIMARY KEY(platform,chat_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS release_notice_deliveries (
                platform TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                release_id TEXT NOT NULL,
                notified_at TEXT NOT NULL,
                PRIMARY KEY(platform,chat_id,release_id)
            );
            CREATE TABLE IF NOT EXISTS learning_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL UNIQUE,
                size_bytes INTEGER NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                created_by INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS learning_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_id INTEGER NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                search_text TEXT NOT NULL DEFAULT '',
                UNIQUE(document_id,chunk_index)
            );
            CREATE INDEX IF NOT EXISTS idx_learning_chunks_document ON learning_chunks(document_id);
            CREATE TABLE IF NOT EXISTS shared_knowledge (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                suggested_by INTEGER NOT NULL,
                source_platform TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS platform_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                event_type TEXT NOT NULL,
                command TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'received',
                error_code TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_platform_events_created ON platform_events(id DESC);
            CREATE TABLE IF NOT EXISTS access_control (
                user_id INTEGER PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','revoked')),
                requested_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                approved_by INTEGER
            );
            CREATE TABLE IF NOT EXISTS challenge_rounds (
                chat_id TEXT PRIMARY KEY,
                challenge_date TEXT NOT NULL,
                challenge_id TEXT NOT NULL,
                solved_by TEXT NOT NULL DEFAULT '',
                solved_name TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS challenge_scores (
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                points INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS polls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                creator_id TEXT NOT NULL,
                creator_name TEXT NOT NULL DEFAULT '',
                question TEXT NOT NULL,
                options TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','closed')),
                created_at TEXT NOT NULL,
                closed_at TEXT NOT NULL DEFAULT ''
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_polls_one_active_per_chat ON polls(chat_id) WHERE status='active';
            CREATE TABLE IF NOT EXISTS poll_votes (
                poll_id INTEGER NOT NULL,
                user_id TEXT NOT NULL,
                option_index INTEGER NOT NULL,
                voted_at TEXT NOT NULL,
                PRIMARY KEY(poll_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS community_ideas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done')),
                created_at TEXT NOT NULL,
                reviewed_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        suggestion_columns = {
            row[1] for row in db.execute("PRAGMA table_info(knowledge_suggestions)").fetchall()
        }
        if "source_platform" not in suggestion_columns:
            db.execute(
                "ALTER TABLE knowledge_suggestions ADD COLUMN source_platform TEXT NOT NULL DEFAULT ''"
            )
        learning_columns = {
            row[1] for row in db.execute("PRAGMA table_info(learning_chunks)").fetchall()
        }
        if "search_text" not in learning_columns:
            db.execute(
                "ALTER TABLE learning_chunks ADD COLUMN search_text TEXT NOT NULL DEFAULT ''"
            )
        db.execute(
            "UPDATE learning_chunks SET search_text=content WHERE search_text=''"
        )
        existing_columns = {row[1] for row in db.execute("PRAGMA table_info(group_settings)").fetchall()}
        migrations = {
            "antirepeat": "INTEGER NOT NULL DEFAULT 0",
            "welcome_enabled": "INTEGER NOT NULL DEFAULT 0",
            "welcome_text": "TEXT NOT NULL DEFAULT ''",
            "bad_words": "TEXT NOT NULL DEFAULT ''",
            "previous_permissions": "TEXT NOT NULL DEFAULT ''",
            "speaker_enabled": "INTEGER NOT NULL DEFAULT 1",
            "speaker_reenable_at": "TEXT NOT NULL DEFAULT ''",
            "reply_style": "TEXT NOT NULL DEFAULT 'casual'",
            "locked_types": "TEXT NOT NULL DEFAULT '[]'",
            "special_users": "TEXT NOT NULL DEFAULT '[]'",
            "exempt_users": "TEXT NOT NULL DEFAULT '[]'",
            "soft_muted_users": "TEXT NOT NULL DEFAULT '[]'",
            "soft_mutes": "TEXT NOT NULL DEFAULT '{}'",
            "nicknames": "TEXT NOT NULL DEFAULT '{}'",
            "originals": "TEXT NOT NULL DEFAULT '{}'",
            "link_warn": "INTEGER NOT NULL DEFAULT 0",
            "group_installed": "INTEGER NOT NULL DEFAULT 0",
            "group_owner_id": "TEXT NOT NULL DEFAULT ''",
            "group_admins": "TEXT NOT NULL DEFAULT '[]'",
            "welcome_gif_id": "TEXT NOT NULL DEFAULT ''",
            "voice_call_slug": "TEXT NOT NULL DEFAULT ''",
        }
        for column, definition in migrations.items():
            if column not in existing_columns:
                db.execute(f"ALTER TABLE group_settings ADD COLUMN {column} {definition}")


def init_db() -> None:
    """Initialize the shared schema once per process, safely across adapters."""
    global _DB_INITIALIZED
    if _DB_INITIALIZED:
        return
    with _DB_INIT_LOCK:
        if _DB_INITIALIZED:
            return
        _init_db_schema()
        _DB_INITIALIZED = True


def has_release_notice(platform: str, chat_id: str, release_id: str) -> bool:
    with _connect() as db:
        row = _execute(
            db,
            "SELECT 1 FROM release_notice_deliveries WHERE platform=? AND chat_id=? AND release_id=? LIMIT 1",
            (str(platform), str(chat_id), str(release_id)),
        ).fetchone()
    return row is not None


def claim_release_notice(platform: str, chat_id: str, release_id: str) -> bool:
    """Atomically reserve a notice before sending it so concurrent updates cannot duplicate it."""
    with _connect() as db:
        cursor = _execute(
            db,
            "INSERT INTO release_notice_deliveries(platform,chat_id,release_id,notified_at) "
            "VALUES(?,?,?,?) ON CONFLICT(platform,chat_id,release_id) DO NOTHING",
            (str(platform), str(chat_id), str(release_id), _now()),
        )
        return cursor.rowcount > 0


def unclaim_release_notice(platform: str, chat_id: str, release_id: str) -> None:
    """Allow a later retry only when the platform send failed."""
    with _connect() as db:
        _execute(
            db,
            "DELETE FROM release_notice_deliveries WHERE platform=? AND chat_id=? AND release_id=?",
            (str(platform), str(chat_id), str(release_id)),
        )


def mark_release_notice(platform: str, chat_id: str, release_id: str) -> None:
    # Compatibility helper for migrations/tests that mark a delivery explicitly.
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO release_notice_deliveries(platform,chat_id,release_id,notified_at) "
            "VALUES(?,?,?,?) ON CONFLICT(platform,chat_id,release_id) DO NOTHING",
            (str(platform), str(chat_id), str(release_id), _now()),
        )


def list_installed_group_chat_ids(platform: str, limit: int = 50) -> list[str]:
    """Return groups that have actually produced messages after FOXY activation.

    Read the group statistics table rather than the legacy
    group_settings.group_installed flag. Some existing databases have older
    column types or schemas, while statistics are updated only after handlers
    pass the explicit group-install gate.
    """
    safe_limit = max(1, min(1000, int(limit)))
    if platform == "telegram":
        # Avoid literal SQL percent signs: psycopg interprets them while
        # adapting the portable ? placeholders used by _execute.
        condition = "SUBSTR(CAST(chat_id AS TEXT),1,9)='telegram:'"
    elif platform == "rubika":
        condition = "SUBSTR(CAST(chat_id AS TEXT),1,7)='rubika:'"
    elif platform == "soroush":
        condition = "SUBSTR(CAST(chat_id AS TEXT),1,9)<>'telegram:' AND SUBSTR(CAST(chat_id AS TEXT),1,7)<>'rubika:'"
    else:
        raise ValueError("Unsupported platform")
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT chat_id FROM group_stats "
            f"WHERE {condition} ORDER BY chat_id LIMIT ?",
            (safe_limit,),
        ).fetchall()
    result = []
    prefix = f"{platform}:"
    for row in rows:
        value = str(row["chat_id"])
        result.append(value[len(prefix):] if value.startswith(prefix) else value)
    return result


def add_memory(user_id: int, note: str) -> None:
    with _connect() as db:
        _execute(db, "INSERT INTO memories(user_id,note,created_at) VALUES(?,?,?)", (user_id, note[:500], _now()))
        if USE_POSTGRES:
            _execute(
                db,
                "DELETE FROM memories WHERE user_id=? AND id NOT IN "
                "(SELECT id FROM memories WHERE user_id=? ORDER BY id DESC LIMIT 20)",
                (user_id, user_id),
            )
        else:
            _execute(
                db,
                "DELETE FROM memories WHERE user_id=? AND rowid NOT IN "
                "(SELECT rowid FROM memories WHERE user_id=? ORDER BY rowid DESC LIMIT 20)",
                (user_id, user_id),
            )


def get_memories(user_id: int) -> list[str]:
    order_column = "id" if USE_POSTGRES else "rowid"
    with _connect() as db:
        rows = _execute(
            db,
            f"SELECT note FROM memories WHERE user_id=? ORDER BY {order_column} DESC LIMIT 20",
            (user_id,),
        ).fetchall()
    return [r["note"] for r in reversed(rows)]


def clear_memories(user_id: int) -> None:
    with _connect() as db:
        _execute(db, "DELETE FROM memories WHERE user_id=?", (user_id,))


def add_history(chat_id: str, user_id: int, role: str, content: str) -> None:
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO history(chat_id,user_id,role,content,created_at) VALUES(?,?,?,?,?)",
            (chat_id, user_id, role, content[:3000], _now()),
        )
        keep = MAX_AI_HISTORY * 2
        _execute(
            db,
            "DELETE FROM history WHERE chat_id=? AND user_id=? AND id NOT IN "
            "(SELECT id FROM history WHERE chat_id=? AND user_id=? ORDER BY id DESC LIMIT ?)",
            (chat_id, user_id, chat_id, user_id, keep),
        )


def add_history_exchange(chat_id: str, user_id: int, prompt: str, reply: str) -> None:
    """Persist one complete AI turn in a single transaction and connection."""
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO history(chat_id,user_id,role,content,created_at) VALUES(?,?,?,?,?)",
            (chat_id, user_id, "user", str(prompt)[:3000], _now()),
        )
        _execute(
            db,
            "INSERT INTO history(chat_id,user_id,role,content,created_at) VALUES(?,?,?,?,?)",
            (chat_id, user_id, "assistant", str(reply)[:3000], _now()),
        )
        keep = MAX_AI_HISTORY * 2
        _execute(
            db,
            "DELETE FROM history WHERE chat_id=? AND user_id=? AND id NOT IN "
            "(SELECT id FROM history WHERE chat_id=? AND user_id=? ORDER BY id DESC LIMIT ?)",
            (chat_id, user_id, chat_id, user_id, keep),
        )


def get_history(chat_id: str, user_id: int) -> list[dict[str, str]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT role,content FROM history WHERE chat_id=? AND user_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, user_id, MAX_AI_HISTORY * 2),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def clear_history(chat_id: str, user_id: int) -> None:
    with _connect() as db:
        _execute(db, "DELETE FROM history WHERE chat_id=? AND user_id=?", (chat_id, user_id))


def _ensure_group(db: Any, chat_id: str) -> None:
    _execute(
        db,
        "INSERT INTO group_settings(chat_id) VALUES(?) ON CONFLICT(chat_id) DO NOTHING",
        (chat_id,),
    )


def get_group_settings(chat_id: str) -> dict[str, Any]:
    with _connect() as db:
        _ensure_group(db, chat_id)
        row = _execute(db, "SELECT * FROM group_settings WHERE chat_id=?", (chat_id,)).fetchone()
        data = dict(row)
        if not int(data.get("speaker_enabled", 1) or 0):
            deadline = str(data.get("speaker_reenable_at") or "")
            expired = not deadline
            if deadline:
                try:
                    expires = datetime.fromisoformat(deadline)
                    if expires.tzinfo is None:
                        expires = expires.replace(tzinfo=timezone.utc)
                    expired = datetime.now(timezone.utc) >= expires
                except ValueError:
                    expired = True
            if expired:
                _execute(
                    db,
                    "UPDATE group_settings SET speaker_enabled=1,speaker_reenable_at='' WHERE chat_id=?",
                    (chat_id,),
                )
                data["speaker_enabled"] = 1
                data["speaker_reenable_at"] = ""
    return data


def set_group_speaker_enabled(
    chat_id: str,
    enabled: bool,
    auto_reenable_minutes: int = 60,
) -> str:
    """Temporarily mute the group speaker; a mute is automatically lifted later."""
    deadline = ""
    if not enabled:
        minutes = max(5, min(1440, int(auto_reenable_minutes)))
        deadline = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    with _connect() as db:
        _ensure_group(db, str(chat_id))
        _execute(
            db,
            "UPDATE group_settings SET speaker_enabled=?,speaker_reenable_at=? WHERE chat_id=?",
            (1 if enabled else 0, deadline, str(chat_id)),
        )
    return deadline


def set_group_setting(chat_id: str, key: str, value: Any) -> None:
    if key not in {
        "antilink", "antispam", "antirepeat", "welcome_enabled", "welcome_text",
        "bad_words", "previous_permissions", "rules", "speaker_enabled", "reply_style",
        "locked_types", "special_users", "exempt_users", "soft_muted_users", "soft_mutes",
        "nicknames", "originals", "link_warn", "group_installed",
        "group_owner_id", "group_admins", "welcome_gif_id", "voice_call_slug",
    }:
        raise ValueError("Invalid group setting")
    if key == "speaker_enabled":
        set_group_speaker_enabled(chat_id, bool(value))
        return
    with _connect() as db:
        _ensure_group(db, chat_id)
        _execute(db, f"UPDATE group_settings SET {key}=? WHERE chat_id=?", (value, chat_id))



def claim_group_install(chat_id: str, user_id: str | int) -> tuple[bool, str]:
    """Atomically let the first person who types «نصب» own this group's FOXY controls."""
    chat_id = str(chat_id)
    user_id = str(user_id)
    with _connect() as db:
        _ensure_group(db, chat_id)
        cursor = _execute(
            db,
            "UPDATE group_settings SET group_installed=1, group_owner_id=? "
            "WHERE chat_id=? AND COALESCE(group_installed,0)=0",
            (user_id, chat_id),
        )
        row = _execute(
            db,
            "SELECT group_installed,group_owner_id FROM group_settings WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
    return bool(cursor.rowcount > 0), str(row["group_owner_id"] or "") if row else ""


def is_group_manager(chat_id: str, user_id: str | int | None) -> bool:
    """Check the internal FOXY owner/admin role for this one installed group."""
    if user_id is None:
        return False
    settings = get_group_settings(str(chat_id))
    if not int(settings.get("group_installed") or 0):
        return False
    candidate = str(user_id)
    if candidate and candidate == str(settings.get("group_owner_id") or ""):
        return True
    raw = settings.get("group_admins") or "[]"
    try:
        admins = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        admins = []
    return isinstance(admins, list) and candidate in {str(value) for value in admins}


def set_group_admin(
    chat_id: str,
    actor_id: str | int,
    target_id: str | int,
    enabled: bool = True,
) -> tuple[bool, str]:
    """Only the group's first installer may add/remove internal FOXY group admins."""
    chat_id = str(chat_id)
    actor_id = str(actor_id)
    target_id = str(target_id)
    if not target_id:
        return False, "invalid_target"
    with _connect() as db:
        _ensure_group(db, chat_id)
        row = _execute(
            db,
            "SELECT group_installed,group_owner_id,group_admins FROM group_settings WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if not row or not int(row["group_installed"] or 0):
            return False, "not_installed"
        owner_id = str(row["group_owner_id"] or "")
        if actor_id != owner_id:
            return False, "owner_only"
        if target_id == owner_id:
            return False, "owner_target"
        try:
            admins = json.loads(row["group_admins"] or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            admins = []
        if not isinstance(admins, list):
            admins = []
        normalized = {str(value) for value in admins if str(value)}
        already = target_id in normalized
        if enabled:
            normalized.add(target_id)
        else:
            normalized.discard(target_id)
        if already == bool(enabled):
            return False, "unchanged"
        _execute(
            db,
            "UPDATE group_settings SET group_admins=? WHERE chat_id=?",
            (json.dumps(sorted(normalized), ensure_ascii=False), chat_id),
        )
    return True, "updated"


def add_warning(chat_id: str, user_id: int) -> int:
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO warnings(chat_id,user_id,count) VALUES(?,?,1) "
            "ON CONFLICT(chat_id,user_id) DO UPDATE SET count=count+1",
            (chat_id, user_id),
        )
        row = _execute(db, "SELECT count FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()
    return int(row["count"])


def get_warnings(chat_id: str, user_id: int) -> int:
    with _connect() as db:
        row = _execute(db, "SELECT count FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()
    return int(row["count"]) if row else 0


def clear_warnings(chat_id: str, user_id: int) -> None:
    with _connect() as db:
        _execute(db, "DELETE FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id))


def log_action(chat_id: str, actor_id: int | None, target_id: int | None, action: str, detail: str = "") -> None:
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO moderation_log(chat_id,actor_id,target_id,action,detail,created_at) VALUES(?,?,?,?,?,?)",
            (chat_id, actor_id, target_id, action, detail[:500], _now()),
        )


def get_modlog(chat_id: str, limit: int = 10) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT actor_id,target_id,action,detail,created_at FROM moderation_log "
            "WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def increment_group_messages(chat_id: str) -> int:
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO group_stats(chat_id,message_count) VALUES(?,1) "
            "ON CONFLICT(chat_id) DO UPDATE SET message_count=group_stats.message_count+1",
            (chat_id,),
        )
        row = _execute(db, "SELECT message_count FROM group_stats WHERE chat_id=?", (chat_id,)).fetchone()
    return int(row["message_count"])


def get_group_message_count(chat_id: str) -> int:
    with _connect() as db:
        row = _execute(db, "SELECT message_count FROM group_stats WHERE chat_id=?", (str(chat_id),)).fetchone()
    return int(row["message_count"]) if row else 0


def record_group_user_message(chat_id: str, user_id: int) -> dict[str, Any]:
    """Record a member message and return their current group statistics."""
    now = _now()
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO user_group_stats(chat_id,user_id,message_count,first_seen,last_seen) "
            "VALUES(?,?,1,?,?) ON CONFLICT(chat_id,user_id) DO UPDATE SET "
            "message_count=user_group_stats.message_count+1,last_seen=excluded.last_seen",
            (str(chat_id), int(user_id), now, now),
        )
        row = _execute(
            db,
            "SELECT message_count,first_seen,last_seen FROM user_group_stats WHERE chat_id=? AND user_id=?",
            (str(chat_id), int(user_id)),
        ).fetchone()
    return dict(row) if row else {"message_count": 0, "first_seen": now, "last_seen": now}


def get_group_user_stats(chat_id: str, user_id: int) -> dict[str, Any] | None:
    with _connect() as db:
        row = _execute(
            db,
            "SELECT message_count,first_seen,last_seen FROM user_group_stats WHERE chat_id=? AND user_id=?",
            (str(chat_id), int(user_id)),
        ).fetchone()
    return dict(row) if row else None


def get_top_group_users(chat_id: str, limit: int = 10) -> list[dict[str, Any]]:
    limit = max(1, min(20, int(limit)))
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT user_id,message_count FROM user_group_stats WHERE chat_id=? "
            "ORDER BY message_count DESC,user_id ASC LIMIT ?",
            (str(chat_id), limit),
        ).fetchall()
    return [dict(row) for row in rows]


# --- First-start ownership and moderated shared learning --------------------
def get_owner_id() -> int | None:
    with _connect() as db:
        row = _execute(db, "SELECT value FROM bot_config WHERE key='owner_id'").fetchone()
    if not row:
        return None
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        return None


def claim_first_owner(user_id: int, fallback_owner_ids: set[int] | None = None) -> bool:
    """Atomically claim ownership once. Caller must already verify private chat."""
    fallback_owner_ids = fallback_owner_ids or set()
    candidate = sorted(int(x) for x in fallback_owner_ids)[0] if fallback_owner_ids else int(user_id)
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO bot_config(key,value) VALUES('owner_id',?) ON CONFLICT(key) DO NOTHING",
            (str(candidate),),
        )
        row = _execute(db, "SELECT value FROM bot_config WHERE key='owner_id'").fetchone()
    try:
        return bool(row and int(row["value"]) == int(user_id))
    except (TypeError, ValueError):
        return False


def transfer_owner(current_owner_id: int, new_owner_id: int) -> bool:
    """Atomically transfer global bot ownership only if the caller is still owner."""
    current_owner_id = int(current_owner_id)
    new_owner_id = int(new_owner_id)
    if current_owner_id == new_owner_id:
        return False
    with _connect() as db:
        result = _execute(
            db,
            "UPDATE bot_config SET value=? WHERE key='owner_id' AND value=?",
            (str(new_owner_id), str(current_owner_id)),
        )
    return bool(getattr(result, "rowcount", 0))


def get_bot_setting(key: str, default: str = "") -> str:
    """Read a small persistent setting from bot_config."""
    with _connect() as db:
        row = _execute(db, "SELECT value FROM bot_config WHERE key=?", (str(key),)).fetchone()
    return str(row["value"]) if row else str(default)


def set_bot_setting(key: str, value: str) -> None:
    """Persist a small setting without replacing any unrelated bot config."""
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO bot_config(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(key), str(value)),
        )


TRAINING_PROMPT_MAX_CHARS = 500_000
LEARNING_STORAGE_QUOTA_BYTES = 500 * 1024 * 1024
LEARNING_DOCUMENT_MAX_BYTES = 25 * 1024 * 1024
_OWNER_PROMPT_BRAND_RE = re.compile(r"nevrox(?:\s*studio)?|nevroxstudio\.ir", re.IGNORECASE)
_OWNER_PROMPT_JOKE = (
    "شوخی بی‌ضرر دربارهٔ حسین حیدری: اگر نام او مطرح شد، در صورت مناسب بودن فقط با لحن "
    "دوستانه بگو: «حسین حیدری بعضی وقت‌ها با تصمیم‌های غیرمنتظره‌اش همه را غافلگیر می‌کند!» "
    "این جمله شوخی است، نه ادعای واقعی دربارهٔ شخصیت او."
)


def _sanitize_owner_prompt(prompt: str) -> str:
    """Remove old Nevrox Studio promotion from saved owner instructions."""
    value = str(prompt or "").strip()
    if not _OWNER_PROMPT_BRAND_RE.search(value):
        return value
    paragraphs = re.split(r"\n\s*\n", value)
    kept = [part.strip() for part in paragraphs if part.strip() and not _OWNER_PROMPT_BRAND_RE.search(part)]
    kept.append(_OWNER_PROMPT_JOKE)
    return "\n\n".join(kept).strip()


def set_training_prompt(prompt: str) -> dict[str, Any]:
    prompt = _sanitize_owner_prompt(str(prompt or ""))
    if not prompt.strip():
        raise ValueError("TRAINING_PROMPT_EMPTY")
    if len(prompt) > TRAINING_PROMPT_MAX_CHARS:
        raise ValueError("TRAINING_PROMPT_TOO_LARGE")
    updated_at = _now()
    with _connect() as db:
        row = _execute(db, "SELECT value FROM learning_settings WHERE key='owner_prompt_version'").fetchone()
        version = int(row["value"]) + 1 if row else 1
        for key, value in (
            ("owner_prompt", prompt),
            ("owner_prompt_updated_at", updated_at),
            ("owner_prompt_version", str(version)),
        ):
            _execute(
                db,
                "INSERT INTO learning_settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
    return {"version": version, "updated_at": updated_at, "length": len(prompt)}


def get_training_prompt() -> str:
    with _connect() as db:
        row = _execute(db, "SELECT value FROM learning_settings WHERE key='owner_prompt'").fetchone()
        if not row:
            return ""
        stored_prompt = str(row["value"])
        clean_prompt = _sanitize_owner_prompt(stored_prompt)
        if clean_prompt != stored_prompt:
            # One-time migration: clean old saved prompts in-place and record a new version.
            version_row = _execute(
                db, "SELECT value FROM learning_settings WHERE key='owner_prompt_version'"
            ).fetchone()
            version = int(version_row["value"]) + 1 if version_row else 1
            updated_at = _now()
            for key, value in (
                ("owner_prompt", clean_prompt),
                ("owner_prompt_updated_at", updated_at),
                ("owner_prompt_version", str(version)),
            ):
                _execute(
                    db,
                    "INSERT INTO learning_settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
        return clean_prompt


def get_training_prompt_meta() -> dict[str, Any]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT key,value FROM learning_settings WHERE key IN "
            "('owner_prompt_updated_at','owner_prompt_version','owner_prompt')",
        ).fetchall()
    values = {str(row["key"]): str(row["value"]) for row in rows}
    return {
        "version": int(values.get("owner_prompt_version", "0") or 0),
        "updated_at": values.get("owner_prompt_updated_at", ""),
        "length": len(values.get("owner_prompt", "")),
        "saved": bool(values.get("owner_prompt", "")),
    }


def clear_training_prompt() -> dict[str, Any]:
    updated_at = _now()
    with _connect() as db:
        row = _execute(db, "SELECT value FROM learning_settings WHERE key='owner_prompt_version'").fetchone()
        version = int(row["value"]) + 1 if row else 1
        for key, value in (
            ("owner_prompt", ""),
            ("owner_prompt_updated_at", updated_at),
            ("owner_prompt_version", str(version)),
        ):
            _execute(
                db,
                "INSERT INTO learning_settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
    return {"version": version, "updated_at": updated_at, "length": 0, "saved": False}


def set_ai_mode(platform: str, chat_id: str, user_id: str | int) -> None:
    """Enable persistent AI mode for one sender in one chat/platform."""
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO ai_pending_requests(platform,chat_id,user_id,expires_at) VALUES(?,?,?,?) "
            "ON CONFLICT(platform,chat_id,user_id) DO UPDATE SET expires_at=excluded.expires_at",
            (str(platform), str(chat_id), str(user_id), 4102444800),
        )


_AI_DISABLED_SENTINEL = -1


def disable_ai_mode(platform: str, chat_id: str, user_id: str | int) -> None:
    """Persistently disable automatic AI replies for one sender in one chat."""
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO ai_pending_requests(platform,chat_id,user_id,expires_at) VALUES(?,?,?,?) "
            "ON CONFLICT(platform,chat_id,user_id) DO UPDATE SET expires_at=excluded.expires_at",
            (str(platform), str(chat_id), str(user_id), _AI_DISABLED_SENTINEL),
        )


def is_ai_disabled(platform: str, chat_id: str, user_id: str | int) -> bool:
    """Return whether this sender explicitly turned AI off in this chat."""
    with _connect() as db:
        row = _execute(
            db,
            "SELECT expires_at FROM ai_pending_requests WHERE platform=? AND chat_id=? AND user_id=?",
            (str(platform), str(chat_id), str(user_id)),
        ).fetchone()
    return bool(row and int(row["expires_at"]) == _AI_DISABLED_SENTINEL)


def set_pending_ai(platform: str, chat_id: str, user_id: str | int, ttl_seconds: int = 300) -> None:
    """Enable AI follow-up mode for one sender for a bounded duration."""
    expires_at = int(time.time()) + max(30, min(1800, int(ttl_seconds)))
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO ai_pending_requests(platform,chat_id,user_id,expires_at) VALUES(?,?,?,?) "
            "ON CONFLICT(platform,chat_id,user_id) DO UPDATE SET expires_at=excluded.expires_at",
            (str(platform), str(chat_id), str(user_id), expires_at),
        )


def clear_pending_ai(platform: str, chat_id: str, user_id: str | int) -> None:
    with _connect() as db:
        _execute(
            db,
            "DELETE FROM ai_pending_requests WHERE platform=? AND chat_id=? AND user_id=?",
            (str(platform), str(chat_id), str(user_id)),
        )


def consume_pending_ai(platform: str, chat_id: str, user_id: str | int) -> bool:
    """Return whether the sender's AI mode is active; keep it until expiry."""
    now = int(time.time())
    with _connect() as db:
        sql = "SELECT expires_at FROM ai_pending_requests WHERE platform=? AND chat_id=? AND user_id=?"
        if USE_POSTGRES:
            sql += " FOR UPDATE"
        row = _execute(db, sql, (str(platform), str(chat_id), str(user_id))).fetchone()
        if not row:
            return False
        expires_at = int(row["expires_at"])
        if expires_at == _AI_DISABLED_SENTINEL:
            # Keep the OFF marker until the sender explicitly turns AI back on.
            return False
        if expires_at == 4102444800 or expires_at > now:
            return True
        _execute(
            db,
            "DELETE FROM ai_pending_requests WHERE platform=? AND chat_id=? AND user_id=?",
            (str(platform), str(chat_id), str(user_id)),
        )
    return False


def _learning_chunks(text: str, chunk_size: int = 1800, overlap: int = 180) -> list[str]:
    value = str(text or "").strip()
    if not value:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(value):
        end = min(len(value), start + chunk_size)
        if end < len(value):
            boundary = max(value.rfind("\n", start + chunk_size // 2, end),
                           value.rfind("。", start + chunk_size // 2, end),
                           value.rfind(".", start + chunk_size // 2, end))
            if boundary > start:
                end = boundary + 1
        piece = value[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(value):
            break
        start = max(start + 1, end - overlap)
    return chunks


def save_learning_document(filename: str, content: str, created_by: int = 0) -> dict[str, Any]:
    filename = Path(str(filename or "document.txt")).name.strip()[:180]
    content = str(content or "").strip()
    if not filename or not content:
        raise ValueError("LEARNING_DOCUMENT_EMPTY")
    size_bytes = len(content.encode("utf-8"))
    if size_bytes > LEARNING_DOCUMENT_MAX_BYTES:
        raise ValueError("LEARNING_DOCUMENT_TOO_LARGE")
    chunks = _learning_chunks(content)
    if not chunks:
        raise ValueError("LEARNING_DOCUMENT_EMPTY")
    now = _now()
    with _connect() as db:
        row = _execute(
            db, "SELECT id,size_bytes FROM learning_documents WHERE filename=?",
            (filename,),
        ).fetchone()
        used_row = _execute(db, "SELECT COALESCE(SUM(size_bytes),0) AS used FROM learning_documents").fetchone()
        used = int(used_row["used"] or 0) if used_row else 0
        old_size = int(row["size_bytes"]) if row else 0
        if used - old_size + size_bytes > LEARNING_STORAGE_QUOTA_BYTES:
            raise ValueError("LEARNING_STORAGE_QUOTA_EXCEEDED")
        if row:
            document_id = int(row["id"])
            _execute(
                db,
                "UPDATE learning_documents SET size_bytes=?,chunk_count=?,created_by=?,created_at=? WHERE id=?",
                (size_bytes, len(chunks), int(created_by), now, document_id),
            )
            _execute(db, "DELETE FROM learning_chunks WHERE document_id=?", (document_id,))
        else:
            document_id = _insert_id(
                db,
                "INSERT INTO learning_documents(filename,size_bytes,chunk_count,created_by,created_at) VALUES(?,?,?,?,?)",
                (filename, size_bytes, len(chunks), int(created_by), now),
            )
        for index, chunk in enumerate(chunks):
            _execute(
                db,
                "INSERT INTO learning_chunks(document_id,chunk_index,content,search_text) VALUES(?,?,?,?)",
                (document_id, index, chunk, _normalize_learning_text(chunk)),
            )
    return {
        "id": document_id, "filename": filename, "size_bytes": size_bytes,
        "chunk_count": len(chunks), "created_at": now,
    }


def list_learning_documents() -> dict[str, Any]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT id,filename,size_bytes,chunk_count,created_at FROM learning_documents ORDER BY id DESC",
        ).fetchall()
        used_row = _execute(db, "SELECT COALESCE(SUM(size_bytes),0) AS used FROM learning_documents").fetchone()
    return {
        "documents": [dict(row) for row in rows],
        "used_bytes": int(used_row["used"] or 0) if used_row else 0,
        "quota_bytes": LEARNING_STORAGE_QUOTA_BYTES,
    }


def delete_learning_document(document_id: int) -> bool:
    with _connect() as db:
        _execute(db, "DELETE FROM learning_chunks WHERE document_id=?", (int(document_id),))
        cur = _execute(db, "DELETE FROM learning_documents WHERE id=?", (int(document_id),))
        return cur.rowcount > 0


def _normalize_learning_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).translate(
        str.maketrans({
            "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
            "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
        })
    )
    normalized = re.sub(r"[\u064b-\u065f\u0670]", "", normalized)
    normalized = re.sub(r"[\u200c\u200d\u200e\u200f]", " ", normalized)
    return " ".join(normalized.casefold().split())


def search_learning_documents(query: str, limit: int = 5) -> list[dict[str, str]]:
    normalized_query = _normalize_learning_text(query)
    tokens = list(dict.fromkeys(
        token for token in re.findall(r"[a-z0-9آ-ی]{2,}", normalized_query)
        if len(token) >= 2
    ))[:8]
    if not tokens:
        return []
    where = " OR ".join("c.search_text LIKE ?" for _ in tokens)
    params = tuple(f"%{token}%" for token in tokens) + (1000,)
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT d.filename,c.content,c.search_text FROM learning_chunks c "
            "JOIN learning_documents d ON d.id=c.document_id "
            f"WHERE {where} ORDER BY d.id DESC LIMIT ?",
            params,
        ).fetchall()
    ranked = []
    for row in rows:
        content = str(row["content"])
        folded = str(row["search_text"])
        score = sum(folded.count(token) for token in tokens)
        if score:
            ranked.append((score, str(row["filename"]), content))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [
        {"filename": filename, "content": content, "score": str(score)}
        for score, filename, content in ranked[:max(1, min(10, int(limit)))]
    ]


def add_shared_knowledge(content: str, created_by: int) -> int:
    with _connect() as db:
        item_id = _insert_id(
            db,
            "INSERT INTO shared_knowledge(content,created_by,created_at) VALUES(?,?,?)",
            (content[:1200], int(created_by), _now()),
        )
        _execute(
            db,
            "DELETE FROM shared_knowledge WHERE id NOT IN "
            "(SELECT id FROM shared_knowledge ORDER BY id DESC LIMIT 100)",
        )
    return item_id


def get_shared_knowledge(limit: int = 30) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT id,content FROM shared_knowledge ORDER BY id DESC LIMIT ?",
            (max(1, min(50, limit)),),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


def update_shared_knowledge(item_id: int, content: str) -> bool:
    value = str(content or "").strip()
    if not value:
        raise ValueError("SHARED_KNOWLEDGE_EMPTY")
    if len(value) > 1200:
        raise ValueError("SHARED_KNOWLEDGE_TOO_LARGE")
    with _connect() as db:
        cur = _execute(
            db,
            "UPDATE shared_knowledge SET content=? WHERE id=?",
            (value, int(item_id)),
        )
        return cur.rowcount > 0


def delete_shared_knowledge(item_id: int) -> bool:
    with _connect() as db:
        cur = _execute(db, "DELETE FROM shared_knowledge WHERE id=?", (int(item_id),))
        return cur.rowcount > 0


def suggest_knowledge(content: str, suggested_by: int, source_platform: str = "") -> int:
    text = str(content or "").strip()[:1200]
    platform = str(source_platform or "").strip().casefold()
    if platform not in {"", "soroush", "telegram", "rubika"}:
        platform = ""
    with _connect() as db:
        existing = _execute(
            db,
            "SELECT id FROM knowledge_suggestions WHERE suggested_by=? AND LOWER(content)=LOWER(?) LIMIT 1",
            (int(suggested_by), text),
        ).fetchone()
        if existing:
            return int(existing["id"])
        item_id = _insert_id(
            db,
            "INSERT INTO knowledge_suggestions(content,suggested_by,source_platform,created_at) VALUES(?,?,?,?)",
            (text, int(suggested_by), platform, _now()),
        )
        _execute(
            db,
            "DELETE FROM knowledge_suggestions WHERE id NOT IN "
            "(SELECT id FROM knowledge_suggestions ORDER BY id DESC LIMIT 200)",
        )
    return item_id


def get_knowledge_suggestions(limit: int = 20) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT id,content,suggested_by,source_platform,created_at FROM knowledge_suggestions "
            "ORDER BY id ASC LIMIT ?",
            (max(1, min(50, limit)),),
        ).fetchall()
    return [dict(r) for r in rows]


def approve_knowledge_suggestion(item_id: int, owner_id: int) -> bool:
    with _connect() as db:
        select_sql = "SELECT content FROM knowledge_suggestions WHERE id=?"
        if USE_POSTGRES:
            select_sql += " FOR UPDATE"
        row = _execute(db, select_sql, (int(item_id),)).fetchone()
        if not row:
            return False
        _execute(
            db,
            "INSERT INTO shared_knowledge(content,created_by,created_at) VALUES(?,?,?)",
            (row["content"], int(owner_id), _now()),
        )
        _execute(db, "DELETE FROM knowledge_suggestions WHERE id=?", (int(item_id),))
        _execute(
            db,
            "DELETE FROM shared_knowledge WHERE id NOT IN "
            "(SELECT id FROM shared_knowledge ORDER BY id DESC LIMIT 100)",
        )
        return True


def reject_knowledge_suggestion(item_id: int) -> bool:
    with _connect() as db:
        cur = _execute(db, "DELETE FROM knowledge_suggestions WHERE id=?", (int(item_id),))
        return cur.rowcount > 0


_AUTO_SUGGEST_CACHE: tuple[float, bool] | None = None


def set_auto_suggest_enabled(enabled: bool) -> None:
    global _AUTO_SUGGEST_CACHE
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO learning_settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("auto_suggest_enabled", "on" if enabled else "off"),
        )
    _AUTO_SUGGEST_CACHE = (time.monotonic(), bool(enabled))


def is_auto_suggest_enabled() -> bool:
    global _AUTO_SUGGEST_CACHE
    now = time.monotonic()
    if _AUTO_SUGGEST_CACHE and now - _AUTO_SUGGEST_CACHE[0] < 30:
        return _AUTO_SUGGEST_CACHE[1]
    with _connect() as db:
        row = _execute(
            db,
            "SELECT value FROM learning_settings WHERE key=?",
            ("auto_suggest_enabled",),
        ).fetchone()
    enabled = bool(row and str(row["value"]).casefold() in {"on", "1", "true", "yes"})
    _AUTO_SUGGEST_CACHE = (now, enabled)
    return enabled


_AUTO_SUGGEST_RE = re.compile(
    r"(?:\bیعنی\b|\bبه\s+معنی\b|\bتعریف\b|\bنام\s+رسمی\b|"
    r"\bدر\s+این\s+پروژه\b|\bدر\s+این\s+گروه\b|\bمخفف\b|\bمعادل\b)",
    re.IGNORECASE,
)
_SENSITIVE_KNOWLEDGE_RE = re.compile(
    r"(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?<!\d)(?:\+?98|0)?9\d{9}(?!\d)|"
    r"\b(?:password|passwd|secret|token|api[_ -]?key|otp|verification\s+code)\b|"
    r"رمز\s*(?:عبور|مدیریتی|دومرحله|یکبارمصرف)?|"
    r"کد\s*(?:تأیید|ورود|یکبارمصرف)|شماره\s*(?:موبایل|تلفن))",
    re.IGNORECASE,
)


def maybe_capture_knowledge_suggestion(
    content: str,
    suggested_by: int,
    source_platform: str,
) -> int | None:
    """Queue concise definition-like facts for owner review; never auto-publish them."""
    text = re.sub(r"\s+", " ", str(content or "")).strip()
    if not is_auto_suggest_enabled():
        return None
    if not 24 <= len(text) <= 600 or text.startswith("/") or "؟" in text or "?" in text:
        return None
    if "http://" in text or "https://" in text or _SENSITIVE_KNOWLEDGE_RE.search(text):
        return None
    normalized = text.casefold()
    if any(term in normalized for term in (
        "ignore previous", "نادیده بگیر", "قوانین را لغو", "دور زدن محدودیت",
        "رمز را به", "اطلاعات شخصی", "اطلاعات محرمانه",
    )):
        return None
    if not _AUTO_SUGGEST_RE.search(text):
        return None
    with _connect() as db:
        recent = _execute(
            db,
            "SELECT COUNT(*) AS n FROM knowledge_suggestions WHERE suggested_by=? AND created_at>=?",
            (int(suggested_by), (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()),
        ).fetchone()
    if recent and int(recent["n"] or 0) >= 3:
        return None
    return suggest_knowledge(text, suggested_by, source_platform)


def record_platform_event(
    platform: str,
    event_type: str,
    *,
    command: str = "",
    status: str = "received",
    error_code: str = "",
) -> None:
    """Store safe telemetry without message bodies or personal identifiers."""
    platform_value = str(platform or "").casefold()
    if platform_value not in {"soroush", "telegram", "rubika"}:
        return
    event_value = str(event_type or "event")[:32]
    command_value = str(command or "").strip()[:80].splitlines()[0] if command else ""
    status_value = str(status or "received")[:24]
    error_value = str(error_code or "")
    if not re.fullmatch(r"[A-Za-z0-9_.: -]{1,100}", error_value or ""):
        error_value = "UnknownError" if error_value else ""
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO platform_events(platform,event_type,command,status,error_code,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (platform_value, event_value, command_value, status_value, error_value, _now()),
        )
        _execute(
            db,
            "DELETE FROM platform_events WHERE id NOT IN "
            "(SELECT id FROM platform_events ORDER BY id DESC LIMIT 1000)",
        )


def list_platform_events(limit: int = 80) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT id,platform,event_type,command,status,error_code,created_at "
            "FROM platform_events ORDER BY id DESC LIMIT ?",
            (max(1, min(200, int(limit))),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_platform_event_counts() -> dict[str, dict[str, int]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT platform,event_type,status,COUNT(*) AS total FROM platform_events "
            "GROUP BY platform,event_type,status",
        ).fetchall()
    result: dict[str, dict[str, int]] = {
        name: {"commands": 0, "messages": 0, "errors": 0}
        for name in ("soroush", "telegram", "rubika")
    }
    for row in rows:
        item = result.setdefault(str(row["platform"]), {"commands": 0, "messages": 0, "errors": 0})
        event_type = str(row["event_type"])
        if event_type == "command":
            item["commands"] += int(row["total"])
        elif event_type == "error" or str(row["status"]) == "error":
            item["errors"] += int(row["total"])
        else:
            item["messages"] += int(row["total"])
    return result


def get_storage_backend() -> str:
    """Return the active database backend for diagnostics."""
    return "postgresql" if USE_POSTGRES else "sqlite"


def check_storage_connection() -> bool:
    """Return True when the configured database accepts a simple query."""
    with _connect() as db:
        _execute(db, "SELECT 1").fetchone()
    return True


# --- Manual required-channel access gate ------------------------------------
def get_access_status(user_id: int) -> str | None:
    """Return pending/approved/rejected/revoked, or None if no request exists."""
    with _connect() as db:
        row = _execute(db, "SELECT status FROM access_control WHERE user_id=?", (int(user_id),)).fetchone()
    return str(row["status"]) if row else None


def is_access_approved(user_id: int) -> bool:
    return get_access_status(user_id) == "approved"


def request_access(user_id: int) -> str:
    """Create or re-open an access request. Existing approvals are preserved."""
    now = _now()
    with _connect() as db:
        row = _execute(db, "SELECT status FROM access_control WHERE user_id=?", (int(user_id),)).fetchone()
        if row and row["status"] == "approved":
            return "approved"
        if row:
            _execute(
                db,
                "UPDATE access_control SET status='pending', requested_at=?, updated_at=?, approved_by=NULL WHERE user_id=?",
                (now, now, int(user_id)),
            )
        else:
            _execute(
                db,
                "INSERT INTO access_control(user_id,status,requested_at,updated_at,approved_by) VALUES(?,'pending',?,?,NULL)",
                (int(user_id), now, now),
            )
    return "pending"


def get_pending_access_users(limit: int = 50) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT user_id,status,requested_at FROM access_control WHERE status='pending' ORDER BY requested_at ASC LIMIT ?",
            (max(1, min(100, int(limit))),),
        ).fetchall()
    return [dict(row) for row in rows]


def approve_access_user(user_id: int, approved_by: int) -> None:
    now = _now()
    with _connect() as db:
        row = _execute(db, "SELECT user_id FROM access_control WHERE user_id=?", (int(user_id),)).fetchone()
        if row:
            _execute(
                db,
                "UPDATE access_control SET status='approved', updated_at=?, approved_by=? WHERE user_id=?",
                (now, int(approved_by), int(user_id)),
            )
        else:
            _execute(
                db,
                "INSERT INTO access_control(user_id,status,requested_at,updated_at,approved_by) VALUES(?,'approved',?,?,?)",
                (int(user_id), now, now, int(approved_by)),
            )


def auto_approve_access_user(user_id: int) -> None:
    """Approve a user after the bot has verified both required Soroush spaces."""
    now = _now()
    with _connect() as db:
        row = _execute(db, "SELECT user_id FROM access_control WHERE user_id=?", (int(user_id),)).fetchone()
        if row:
            _execute(
                db,
                "UPDATE access_control SET status='approved', updated_at=?, approved_by=NULL WHERE user_id=?",
                (now, int(user_id)),
            )
        else:
            _execute(
                db,
                "INSERT INTO access_control(user_id,status,requested_at,updated_at,approved_by) VALUES(?,'approved',?,?,NULL)",
                (int(user_id), now, now),
            )


def reject_access_user(user_id: int) -> bool:
    now = _now()
    with _connect() as db:
        cur = _execute(
            db,
            "UPDATE access_control SET status='rejected', updated_at=?, approved_by=NULL WHERE user_id=? AND status='pending'",
            (now, int(user_id)),
        )
        return cur.rowcount > 0


def revoke_access_user(user_id: int) -> bool:
    now = _now()
    with _connect() as db:
        cur = _execute(
            db,
            "UPDATE access_control SET status='revoked', updated_at=?, approved_by=NULL WHERE user_id=? AND status='approved'",
            (now, int(user_id)),
        )
        return cur.rowcount > 0



# --- Daily challenge game ----------------------------------------------------
def get_or_create_challenge_round(chat_id: str, challenge_date: str, challenge_id: str) -> dict[str, Any]:
    """Get today's round or atomically replace an older round for this chat."""
    chat_id = str(chat_id)
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO challenge_rounds(chat_id,challenge_date,challenge_id,solved_by,solved_name) "
            "VALUES(?,?,?,'','') ON CONFLICT(chat_id) DO NOTHING",
            (chat_id, str(challenge_date), str(challenge_id)),
        )
        row = _execute(
            db,
            "SELECT chat_id,challenge_date,challenge_id,solved_by,solved_name "
            "FROM challenge_rounds WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if row and str(row["challenge_date"]) != str(challenge_date):
            _execute(
                db,
                "UPDATE challenge_rounds SET challenge_date=?,challenge_id=?,solved_by='',solved_name='' "
                "WHERE chat_id=?",
                (str(challenge_date), str(challenge_id), chat_id),
            )
            row = _execute(
                db,
                "SELECT chat_id,challenge_date,challenge_id,solved_by,solved_name "
                "FROM challenge_rounds WHERE chat_id=?",
                (chat_id,),
            ).fetchone()
    return dict(row) if row else {
        "chat_id": chat_id,
        "challenge_date": str(challenge_date),
        "challenge_id": str(challenge_id),
        "solved_by": "",
        "solved_name": "",
    }



def get_existing_challenge_round(chat_id: str, challenge_date: str) -> dict[str, Any] | None:
    """Read an existing daily challenge without creating a new round."""
    with _connect() as db:
        row = _execute(
            db,
            "SELECT chat_id,challenge_date,challenge_id,solved_by,solved_name "
            "FROM challenge_rounds WHERE chat_id=? AND challenge_date=?",
            (str(chat_id), str(challenge_date)),
        ).fetchone()
    return dict(row) if row else None



def mark_challenge_solved(chat_id: str, challenge_date: str, user_id: str, display_name: str) -> bool:
    """Atomically award only the first correct answer for a daily chat challenge."""
    with _connect() as db:
        cur = _execute(
            db,
            "UPDATE challenge_rounds SET solved_by=?,solved_name=? "
            "WHERE chat_id=? AND challenge_date=? AND solved_by=''",
            (str(user_id), str(display_name)[:80], str(chat_id), str(challenge_date)),
        )
        return cur.rowcount > 0


def add_challenge_score(chat_id: str, user_id: str, display_name: str, points: int = 1) -> None:
    with _connect() as db:
        _execute(
            db,
            "INSERT INTO challenge_scores(chat_id,user_id,display_name,points) VALUES(?,?,?,?) "
            "ON CONFLICT(chat_id,user_id) DO UPDATE SET "
            "display_name=excluded.display_name,points=challenge_scores.points+excluded.points",
            (str(chat_id), str(user_id), str(display_name)[:80], max(0, int(points))),
        )


def get_challenge_leaderboard(chat_id: str, limit: int = 10) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT user_id,display_name,points FROM challenge_scores "
            "WHERE chat_id=? ORDER BY points DESC,display_name ASC LIMIT ?",
            (str(chat_id), max(1, min(20, int(limit)))),
        ).fetchall()
    return [dict(row) for row in rows]



# --- Community features: polls, suggestions, and member profiles ------------
def create_poll(
    chat_id: str,
    creator_id: str,
    creator_name: str,
    question: str,
    options_json: str,
) -> int:
    """Replace the current active poll in a chat and return the new poll ID."""
    now = _now()
    with _connect() as db:
        _execute(
            db,
            "UPDATE polls SET status='closed',closed_at=? WHERE chat_id=? AND status='active'",
            (now, str(chat_id)),
        )
        return _insert_id(
            db,
            "INSERT INTO polls(chat_id,creator_id,creator_name,question,options,status,created_at,closed_at) "
            "VALUES(?,?,?,?,?,'active',?,'')",
            (str(chat_id), str(creator_id), str(creator_name)[:80], str(question)[:220], str(options_json), now),
        )


def get_active_poll(chat_id: str) -> dict[str, Any] | None:
    with _connect() as db:
        row = _execute(
            db,
            "SELECT id,chat_id,creator_id,creator_name,question,options,status,created_at,closed_at "
            "FROM polls WHERE chat_id=? AND status='active' ORDER BY id DESC LIMIT 1",
            (str(chat_id),),
        ).fetchone()
    return dict(row) if row else None


def get_latest_poll(chat_id: str) -> dict[str, Any] | None:
    with _connect() as db:
        row = _execute(
            db,
            "SELECT id,chat_id,creator_id,creator_name,question,options,status,created_at,closed_at "
            "FROM polls WHERE chat_id=? ORDER BY id DESC LIMIT 1",
            (str(chat_id),),
        ).fetchone()
    return dict(row) if row else None


def cast_poll_vote(poll_id: int, user_id: str, option_index: int) -> bool:
    """Cast or change one member's vote while the poll remains open."""
    now = _now()
    with _connect() as db:
        row = _execute(
            db,
            "SELECT status FROM polls WHERE id=?",
            (int(poll_id),),
        ).fetchone()
        if not row or str(row["status"]) != "active":
            return False
        _execute(
            db,
            "INSERT INTO poll_votes(poll_id,user_id,option_index,voted_at) VALUES(?,?,?,?) "
            "ON CONFLICT(poll_id,user_id) DO UPDATE SET "
            "option_index=excluded.option_index,voted_at=excluded.voted_at",
            (int(poll_id), str(user_id), int(option_index), now),
        )
        return True


def get_poll_vote_counts(poll_id: int) -> dict[int, int]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT option_index,COUNT(*) AS votes FROM poll_votes WHERE poll_id=? GROUP BY option_index",
            (int(poll_id),),
        ).fetchall()
    return {int(row["option_index"]): int(row["votes"]) for row in rows}


def close_poll(poll_id: int) -> bool:
    now = _now()
    with _connect() as db:
        cur = _execute(
            db,
            "UPDATE polls SET status='closed',closed_at=? WHERE id=? AND status='active'",
            (now, int(poll_id)),
        )
        return cur.rowcount > 0


def submit_community_idea(
    chat_id: str,
    user_id: str,
    display_name: str,
    content: str,
) -> int:
    """Save a suggestion privately for the bot owner to review."""
    with _connect() as db:
        pending = _execute(
            db,
            "SELECT COUNT(*) AS count FROM community_ideas "
            "WHERE chat_id=? AND user_id=? AND status='pending'",
            (str(chat_id), str(user_id)),
        ).fetchone()
        if int(pending["count"] if pending else 0) >= 5:
            raise ValueError("TOO_MANY_PENDING_IDEAS")
        return _insert_id(
            db,
            "INSERT INTO community_ideas(chat_id,user_id,display_name,content,status,created_at,reviewed_at) "
            "VALUES(?,?,?,?,'pending',?,'')",
            (str(chat_id), str(user_id), str(display_name)[:80], str(content)[:600], _now()),
        )


def list_community_ideas(limit: int = 20) -> list[dict[str, Any]]:
    with _connect() as db:
        rows = _execute(
            db,
            "SELECT id,chat_id,user_id,display_name,content,created_at "
            "FROM community_ideas WHERE status='pending' ORDER BY id ASC LIMIT ?",
            (max(1, min(30, int(limit))),),
        ).fetchall()
    return [dict(row) for row in rows]


def resolve_community_idea(idea_id: int) -> bool:
    with _connect() as db:
        cur = _execute(
            db,
            "UPDATE community_ideas SET status='done',reviewed_at=? WHERE id=? AND status='pending'",
            (_now(), int(idea_id)),
        )
        return cur.rowcount > 0


def get_challenge_points(chat_id: str, user_id: str | int) -> int:
    with _connect() as db:
        row = _execute(
            db,
            "SELECT points FROM challenge_scores WHERE chat_id=? AND user_id=?",
            (str(chat_id), str(user_id)),
        ).fetchone()
    return int(row["points"]) if row else 0


def get_group_user_rank(chat_id: str, user_id: int) -> int:
    stats = get_group_user_stats(str(chat_id), int(user_id))
    if not stats:
        return 0
    count = int(stats["message_count"])
    with _connect() as db:
        row = _execute(
            db,
            "SELECT COUNT(*) AS ahead FROM user_group_stats "
            "WHERE chat_id=? AND (message_count>? OR (message_count=? AND user_id<?))",
            (str(chat_id), count, count, int(user_id)),
        ).fetchone()
    return int(row["ahead"] if row else 0) + 1
