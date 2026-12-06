"""SQLite locally, or persistent PostgreSQL when DATABASE_URL is configured.

Tables:
  users          - accounts (unique ID, hashed password)
  sessions       - server-side login sessions
  conversations  - persistent contacts between users
  messages       - text, stickers and files (viewed messages are deleted when either user leaves the chat)
  reactions      - emoji reactions (deleted automatically with their message)
  presence       - which chat each user has open (also supports stale-presence cleanup)
  read_receipts  - tiny "message was read" notes WITHOUT any message text
  calls          - call signaling (ringing / active / ended ...)
"""
import hashlib
import hmac
import os
import re
import secrets
import socket
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, cast

import firebase_store
import psycopg
from psycopg.rows import dict_row

DB_PATH = os.environ.get("CHATCONNECT_DB", "chatconnect.db")
DATABASE_URL = os.environ.get("DATABASE_URL")
SESSION_HOURS = 12
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
DB_SCHEMA_VERSION = 9

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    salt          TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id          TEXT PRIMARY KEY,
    sender_id   TEXT NOT NULL REFERENCES users(id),
    receiver_id TEXT NOT NULL REFERENCES users(id),
    body        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    edited_at   TEXT,
    status      TEXT NOT NULL DEFAULT 'sent',
    kind        TEXT NOT NULL DEFAULT 'text',   -- text | sticker | file
    file_name   TEXT,
    file_mime   TEXT,
    file_size   INTEGER,
    file_data   BLOB,
    viewed_at   TEXT,                           -- set when the receiver opens the chat
    reply_to_id TEXT,
    client_message_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_receiver ON messages(receiver_id, sender_id);
CREATE TABLE IF NOT EXISTS message_uploads (
    id          TEXT PRIMARY KEY,
    sender_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    receiver_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    file_name   TEXT NOT NULL,
    file_mime   TEXT NOT NULL,
    file_size   INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    reply_to_id TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS message_upload_chunks (
    upload_id   TEXT NOT NULL REFERENCES message_uploads(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    chunk_data  BLOB NOT NULL,
    PRIMARY KEY (upload_id, chunk_index)
);
CREATE TABLE IF NOT EXISTS stories (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    file_name   TEXT NOT NULL,
    file_mime   TEXT NOT NULL,
    file_size   INTEGER NOT NULL,
    media_data  BLOB NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stories_expiry ON stories(expires_at);
CREATE TABLE IF NOT EXISTS story_likes (
    story_id   TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (story_id, user_id)
);
CREATE TABLE IF NOT EXISTS story_uploads (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    file_name   TEXT NOT NULL,
    file_mime   TEXT NOT NULL,
    file_size   INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS story_upload_chunks (
    upload_id   TEXT NOT NULL REFERENCES story_uploads(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    chunk_data  BLOB NOT NULL,
    PRIMARY KEY (upload_id, chunk_index)
);
CREATE TABLE IF NOT EXISTS conversations (
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    peer_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    last_activity TEXT NOT NULL,
    PRIMARY KEY (user_id, peer_id),
    CHECK (user_id != peer_id)
);
CREATE INDEX IF NOT EXISTS idx_conversations_activity
    ON conversations(user_id, last_activity DESC);
CREATE TABLE IF NOT EXISTS conversation_themes (
    user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    peer_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    theme_id TEXT NOT NULL DEFAULT 'classic',
    PRIMARY KEY (user_id, peer_id),
    CHECK (user_id != peer_id)
);
CREATE TABLE IF NOT EXISTS reactions (
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL,
    emoji      TEXT NOT NULL,
    PRIMARY KEY (message_id, user_id)
);
CREATE TABLE IF NOT EXISTS read_receipts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id   TEXT NOT NULL,
    receiver_id TEXT NOT NULL,
    read_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS presence (
    user_id   TEXT PRIMARY KEY,                 -- which chat each user has open right now
    peer_id   TEXT NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS user_status (
    user_id        TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    last_seen      REAL NOT NULL,
    online_since   REAL,
    typing_peer_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    typing_seen    REAL
);
CREATE TABLE IF NOT EXISTS calls (
    id          TEXT PRIMARY KEY,
    caller_id   TEXT NOT NULL REFERENCES users(id),
    callee_id   TEXT NOT NULL REFERENCES users(id),
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,
    offer       TEXT,
    answer      TEXT,
    caller_candidates TEXT NOT NULL DEFAULT '[]',
    callee_candidates TEXT NOT NULL DEFAULT '[]',
    created_ts  REAL NOT NULL,
    answered_ts REAL,
    ended_ts    REAL,
    caller_seen REAL,
    callee_seen REAL
);
"""


class _PostgresConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, statement, params=()):
        if isinstance(params, dict):
            statement = re.sub(r":([A-Za-z_][A-Za-z0-9_]*)", r"%(\1)s", statement)
        else:
            statement = statement.replace("?", "%s")
        return self._connection.execute(statement, params)


def _connect_postgres():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required for PostgreSQL.")
    # Neon may return IPv6 addresses that Vercel's serverless runtime cannot
    # route. Supplying hostaddr pins libpq to IPv4 while retaining `host` for
    # TLS certificate verification and the PostgreSQL startup message.
    conninfo = psycopg.conninfo.conninfo_to_dict(DATABASE_URL)
    host = conninfo.get("host", "")
    if host and "," not in host and not conninfo.get("hostaddr"):
        try:
            ipv4 = socket.getaddrinfo(
                host,
                conninfo.get("port") or 5432,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
            )
            if ipv4:
                conninfo["hostaddr"] = ipv4[0][4][0]
        except OSError:
            # Keep libpq's normal resolution behavior if IPv4 DNS is
            # unavailable; this also preserves local development behavior.
            pass
    connection = cast(
        psycopg.Connection[dict[str, Any]],
        psycopg.connect(
            **conninfo,
            connect_timeout=10,
            prepare_threshold=None,
        ),
    )
    connection.row_factory = dict_row
    return connection


_POSTGRES_SCHEMA = (
    SCHEMA.replace(
        "username      TEXT NOT NULL UNIQUE COLLATE NOCASE,",
        "username      TEXT NOT NULL,",
    )
    .replace("body        TEXT NOT NULL DEFAULT '',", "body        BYTEA NOT NULL DEFAULT ''::bytea,")
    .replace("file_data   BLOB,", "file_data   BYTEA,")
    .replace("media_data  BLOB NOT NULL,", "media_data  BYTEA NOT NULL,")
    .replace("chunk_data  BLOB NOT NULL,", "chunk_data  BYTEA NOT NULL,")
    .replace(" REAL", " DOUBLE PRECISION")
    .replace(
        "id          INTEGER PRIMARY KEY AUTOINCREMENT,",
        "id          BIGSERIAL PRIMARY KEY,",
    )
)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_conn():
    """Open a connection, commit on success, roll back on error, always close."""
    if firebase_store.enabled():
        raise RuntimeError("SQL connections are unavailable when Firebase Realtime Database is enabled.")
    if DATABASE_URL:
        raw_conn = _connect_postgres()
        conn = _PostgresConnection(raw_conn)
    else:
        if os.environ.get("VERCEL"):
            raise RuntimeError("Set DATABASE_URL to a persistent PostgreSQL database on Vercel.")
        raw_conn = sqlite3.connect(DB_PATH, timeout=10)
        raw_conn.row_factory = sqlite3.Row
        raw_conn.execute("PRAGMA foreign_keys = ON")
        conn = raw_conn
    try:
        yield conn
        raw_conn.commit()
    except Exception:
        raw_conn.rollback()
        raise
    finally:
        raw_conn.close()


def init_db():
    if firebase_store.enabled():
        firebase_store.assert_configured()
        firebase_store.init()
        return
    if DATABASE_URL:
        statements = [
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_data BYTEA",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS theme TEXT NOT NULL DEFAULT 'light'",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'text'",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS edited_at TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS file_name TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS file_mime TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS file_size INTEGER",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS file_data BYTEA",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS viewed_at TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS reply_to_id TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS client_message_id TEXT",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_sender_client_id "
            "ON messages (sender_id, client_message_id)",
            "ALTER TABLE user_status ADD COLUMN IF NOT EXISTS online_since DOUBLE PRECISION",
            "ALTER TABLE calls ADD COLUMN IF NOT EXISTS offer TEXT",
            "ALTER TABLE calls ADD COLUMN IF NOT EXISTS answer TEXT",
            "ALTER TABLE calls ADD COLUMN IF NOT EXISTS caller_candidates TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE calls ADD COLUMN IF NOT EXISTS callee_candidates TEXT NOT NULL DEFAULT '[]'",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users (LOWER(username))",
        ]
        raw_conn = _connect_postgres()
        conn = _PostgresConnection(raw_conn)
        try:
            for statement in _POSTGRES_SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(statement)
            for statement in statements:
                conn.execute(statement)
            body_column = conn.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'messages' AND column_name = 'body'"
            ).fetchone()
            if body_column and body_column["data_type"] == "text":
                conn.execute("ALTER TABLE messages ALTER COLUMN body DROP DEFAULT")
                conn.execute(
                    "ALTER TABLE messages ALTER COLUMN body TYPE BYTEA USING "
                    "CASE "
                    "WHEN left(body, 2) = chr(92) || 'x' "
                    "AND substr(body, 3) ~ '^([0-9A-Fa-f]{2}){28,}$' "
                    "THEN decode(substr(body, 3), 'hex') "
                    "ELSE convert_to(body, 'UTF8') "
                    "END"
                )
                conn.execute("ALTER TABLE messages ALTER COLUMN body SET DEFAULT ''::bytea")
            raw_conn.commit()
        except Exception:
            raw_conn.rollback()
            raise
        finally:
            raw_conn.close()
        return

    if os.environ.get("VERCEL"):
        raise RuntimeError("Set DATABASE_URL to a persistent PostgreSQL database on Vercel.")
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode = WAL")  # safer with several users at once
    conn.executescript(SCHEMA)
    # Older databases (before files/stickers) get the new message columns added.
    have_msg = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
    for name, ddl in [("kind", "TEXT NOT NULL DEFAULT 'text'"), ("file_name", "TEXT"), ("file_mime", "TEXT"),
                      ("file_size", "INTEGER"), ("file_data", "BLOB"), ("viewed_at", "TEXT"),
                      ("reply_to_id", "TEXT"), ("client_message_id", "TEXT"), ("edited_at", "TEXT")]:
        if name not in have_msg:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_sender_client_id "
        "ON messages (sender_id, client_message_id)"
    )
    have_calls = {row[1] for row in conn.execute("PRAGMA table_info(calls)")}
    for name, ddl in [("offer", "TEXT"), ("answer", "TEXT"),
                      ("caller_candidates", "TEXT NOT NULL DEFAULT '[]'"),
                      ("callee_candidates", "TEXT NOT NULL DEFAULT '[]'")]:
        if name not in have_calls:
            conn.execute(f"ALTER TABLE calls ADD COLUMN {name} {ddl}")
    have_status = {row[1] for row in conn.execute("PRAGMA table_info(user_status)")}
    if "online_since" not in have_status:
        conn.execute("ALTER TABLE user_status ADD COLUMN online_since REAL")
    # Clear legacy About values; the application no longer stores this field.
    have_usr = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "about" in have_usr:
        conn.execute("UPDATE users SET about = NULL WHERE about IS NOT NULL")
    for name, ddl in [("display_name", "TEXT"), ("avatar_data", "BLOB"),
                      ("theme", "TEXT NOT NULL DEFAULT 'light'")]:
        if name not in have_usr:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
    conn.execute(
        "INSERT INTO conversations (user_id, peer_id, created_at, last_activity) "
        "SELECT user_id, peer_id, MIN(activity), MAX(activity) FROM ("
        "SELECT sender_id AS user_id, receiver_id AS peer_id, created_at AS activity FROM messages "
        "UNION ALL SELECT receiver_id, sender_id, created_at FROM messages "
        "UNION ALL SELECT sender_id, receiver_id, read_at FROM read_receipts "
        "UNION ALL SELECT receiver_id, sender_id, read_at FROM read_receipts"
        ") WHERE user_id != peer_id GROUP BY user_id, peer_id "
        "ON CONFLICT(user_id, peer_id) DO NOTHING"
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------- passwords
def _hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8", "ignore"), salt=salt, n=2**14, r=8, p=1, dklen=32)


def create_user(username, password, display_name=None):
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        return False, "Username must be 3-20 letters, numbers or underscores."
    if display_name is not None:
        display_name = display_name.strip()[:60]
        if not display_name:
            return False, "Name is required."
    if not password or not 8 <= len(password) <= 128:
        return False, "Password must be 8-128 characters."
    salt = os.urandom(16)
    if firebase_store.enabled():
        user_id = str(uuid.uuid4())
        normalized_username = username.casefold()
        if not firebase_store.reserve_username(normalized_username, user_id):
            return False, "That username is already taken."
        record = {
                "id": user_id,
                "username": username,
                "username_lower": normalized_username,
                "password_hash": _hash(password, salt).hex(),
                "salt": salt.hex(),
                "created_at": now_iso(),
                "display_name": display_name,
                "avatar_data": None,
                "theme": "light",
            }
        updates = {"users/" + user_id: record}
        for start in range(len(normalized_username)):
            for end in range(start + 1, len(normalized_username) + 1):
                updates[f"username_search/{normalized_username[start:end]}/{user_id}"] = True
        firebase_store.update_values(updates)
        return True, "Account created."
    try:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, salt, created_at, display_name) "
                "VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), username, _hash(password, salt).hex(), salt.hex(), now_iso(), display_name),
            )
    except (sqlite3.IntegrityError, psycopg.errors.UniqueViolation):
        return False, "That username is already taken."
    return True, "Account created."


def authenticate(username, password):
    """Return {'id','username'} if the password is right, otherwise None."""
    if firebase_store.enabled():
        username_id = firebase_store.get("username_index/" + (username or "").strip().casefold())
        row = firebase_store.get("users/" + username_id) if username_id else None
        if row is None:
            _hash(password or "", b"\x00" * 16)
            return None
        actual = _hash(password or "", bytes.fromhex(row["salt"]))
        if hmac.compare_digest(bytes.fromhex(row["password_hash"]), actual):
            return {"id": row["id"], "username": row["username"]}
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = LOWER(?)",
            ((username or "").strip(),),
        ).fetchone()
    if row is None:
        _hash(password or "", b"\x00" * 16)  # same work, so timing does not reveal if the user exists
        return None
    actual = _hash(password or "", bytes.fromhex(row["salt"]))
    if hmac.compare_digest(bytes.fromhex(row["password_hash"]), actual):
        return {"id": row["id"], "username": row["username"]}
    return None


# ---------------------------------------------------------------- sessions
def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id):
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")
    if firebase_store.enabled():
        firebase_store.set_value(
            "sessions/" + _token_hash(token),
            {"user_id": user_id, "expires_at": expires},
        )
        return token
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
        conn.execute("INSERT INTO sessions VALUES (?,?,?)", (_token_hash(token), user_id, expires))
    return token


def get_session_user(token):
    if not token:
        return None
    if firebase_store.enabled():
        session = firebase_store.get("sessions/" + _token_hash(token))
        if not session or session.get("expires_at", "") <= now_iso():
            return None
        row = firebase_store.get("users/" + session["user_id"])
        if row is None:
            return None
        result = {
            key: row.get(key)
            for key in ("id", "username", "display_name", "avatar_data", "theme")
        }
        result["avatar_data"] = (
            firebase_store.decode_blob(result["avatar_data"]) if result["avatar_data"] else None
        )
        return result
    with get_conn() as conn:
        row = conn.execute(
            "SELECT u.id, u.username, u.display_name, u.avatar_data, u.theme "
            "FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.expires_at > ?",
            (_token_hash(token), now_iso()),
        ).fetchone()
    return dict(row) if row else None


def delete_session(token):
    if token:
        if firebase_store.enabled():
            firebase_store.delete("sessions/" + _token_hash(token))
            return
        with get_conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def get_user(user_id):
    if firebase_store.enabled():
        row = firebase_store.get("users/" + user_id)
        if row is None:
            return None
        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row.get("display_name"),
            "avatar_data": firebase_store.decode_blob(row["avatar_data"])
            if row.get("avatar_data") else None,
            "theme": row.get("theme", "light"),
        }
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, display_name, avatar_data, theme FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def get_profile(user_id):
    """Return profile fields: id, username, display_name, avatar_data, theme."""
    return get_user(user_id)


def get_conversation_theme(user_id, peer_id):
    if firebase_store.enabled():
        conversation = firebase_store.get(f"conversations/{user_id}/{peer_id}")
        return (conversation or {}).get("theme_id", "classic")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT theme_id FROM conversation_themes WHERE user_id = ? AND peer_id = ?",
            (user_id, peer_id),
        ).fetchone()
    return row["theme_id"] if row else "classic"


def set_conversation_theme(user_id, peer_id, theme_id):
    if firebase_store.enabled():
        firebase_store.set_value(f"conversations/{user_id}/{peer_id}/theme_id", theme_id)
        return
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO conversation_themes (user_id, peer_id, theme_id) VALUES (?,?,?) "
            "ON CONFLICT(user_id, peer_id) DO UPDATE SET theme_id = excluded.theme_id",
            (user_id, peer_id, theme_id),
        )


def update_profile(user_id, display_name=None, avatar_data=None, remove_avatar=False):
    """Update editable profile fields. Pass None to leave a field unchanged."""
    if firebase_store.enabled():
        values = {}
        if display_name is not None:
            values["display_name"] = display_name.strip()[:60] or None
        if remove_avatar:
            values["avatar_data"] = None
        elif avatar_data is not None:
            values["avatar_data"] = firebase_store.encode_blob(avatar_data)
        if values:
            firebase_store.update_values(
                {"users/" + user_id + "/" + key: value for key, value in values.items()}
            )
        return
    fields, values = [], []
    if display_name is not None:
        display_name = display_name.strip()[:60]
        fields.append("display_name = ?"); values.append(display_name or None)
    if remove_avatar:
        fields.append("avatar_data = NULL")
    elif avatar_data is not None:
        fields.append("avatar_data = ?"); values.append(avatar_data)
    if not fields:
        return
    values.append(user_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)


def update_theme(user_id, theme):
    if theme not in ("light", "dark"):
        raise ValueError("Theme must be 'light' or 'dark'.")
    if firebase_store.enabled():
        firebase_store.set_value("users/" + user_id + "/theme", theme)
        return
    with get_conn() as conn:
        conn.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, user_id))
