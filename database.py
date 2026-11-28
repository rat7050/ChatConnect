"""database.py - everything that touches SQLite is set up here.

Tables:
  users          - accounts (unique ID, hashed password)
  sessions       - server-side login sessions
  conversations  - persistent contacts between users
  messages       - text, stickers and files (deleted after the receiver viewed them and both users left the chat)
  reactions      - emoji reactions (deleted automatically with their message)
  presence       - which chat each user has open (decides when messages may be deleted)
  read_receipts  - tiny "message was read" notes WITHOUT any message text
  calls          - call signaling (ringing / active / ended ...)
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

DB_PATH = os.environ.get("CHATCONNECT_DB", "chatconnect.db")
SESSION_HOURS = 12
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
DB_SCHEMA_VERSION = 4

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
    status      TEXT NOT NULL DEFAULT 'sent',
    kind        TEXT NOT NULL DEFAULT 'text',   -- text | sticker | file
    file_name   TEXT,
    file_mime   TEXT,
    file_size   INTEGER,
    file_data   BLOB,
    viewed_at   TEXT,                           -- set when the receiver opens the chat
    reply_to_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_receiver ON messages(receiver_id, sender_id);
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
CREATE TABLE IF NOT EXISTS calls (
    id          TEXT PRIMARY KEY,
    caller_id   TEXT NOT NULL REFERENCES users(id),
    callee_id   TEXT NOT NULL REFERENCES users(id),
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_ts  REAL NOT NULL,
    answered_ts REAL,
    ended_ts    REAL,
    caller_seen REAL,
    callee_seen REAL
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_conn():
    """Open a connection, commit on success, roll back on error, always close."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # needed so reactions are deleted with messages
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode = WAL")  # safer with several users at once
    conn.executescript(SCHEMA)
    # Older databases (before files/stickers) get the new message columns added.
    have_msg = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
    for name, ddl in [("kind", "TEXT NOT NULL DEFAULT 'text'"), ("file_name", "TEXT"), ("file_mime", "TEXT"),
                      ("file_size", "INTEGER"), ("file_data", "BLOB"), ("viewed_at", "TEXT"),
                      ("reply_to_id", "TEXT")]:
        if name not in have_msg:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {ddl}")
    # Clear legacy About values; the application no longer stores this field.
    have_usr = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "about" in have_usr:
        conn.execute("UPDATE users SET about = NULL WHERE about IS NOT NULL")
    for name, ddl in [("display_name", "TEXT"), ("avatar_data", "BLOB"),
                      ("theme", "TEXT NOT NULL DEFAULT 'light'")]:
        if name not in have_usr:
            conn.execute(f"ALTER TABLE users ADD COLUMN {name} {ddl}")
    conn.execute(
        "INSERT OR IGNORE INTO conversations (user_id, peer_id, created_at, last_activity) "
        "SELECT user_id, peer_id, MIN(activity), MAX(activity) FROM ("
        "SELECT sender_id AS user_id, receiver_id AS peer_id, created_at AS activity FROM messages "
        "UNION ALL SELECT receiver_id, sender_id, created_at FROM messages "
        "UNION ALL SELECT sender_id, receiver_id, read_at FROM read_receipts "
        "UNION ALL SELECT receiver_id, sender_id, read_at FROM read_receipts"
        ") WHERE user_id != peer_id GROUP BY user_id, peer_id"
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
    try:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO users (id, username, password_hash, salt, created_at, display_name) "
                "VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), username, _hash(password, salt).hex(), salt.hex(), now_iso(), display_name),
            )
    except sqlite3.IntegrityError:
        return False, "That username is already taken."
    return True, "Account created."


def authenticate(username, password):
    """Return {'id','username'} if the password is right, otherwise None."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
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
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
        conn.execute("INSERT INTO sessions VALUES (?,?,?)", (_token_hash(token), user_id, expires))
    return token


def get_session_user(token):
    if not token:
        return None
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
        with get_conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def get_user(user_id):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, display_name, avatar_data, theme FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def get_profile(user_id):
    """Return profile fields: id, username, display_name, avatar_data, theme."""
    return get_user(user_id)


def update_profile(user_id, display_name=None, avatar_data=None):
    """Update editable profile fields. Pass None to leave a field unchanged."""
    fields, values = [], []
    if display_name is not None:
        display_name = display_name.strip()[:60]
        fields.append("display_name = ?"); values.append(display_name or None)
    if avatar_data is not None:
        fields.append("avatar_data = ?"); values.append(avatar_data)
    if not fields:
        return
    values.append(user_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values)


def update_theme(user_id, theme):
    if theme not in ("light", "dark"):
        raise ValueError("Theme must be 'light' or 'dark'.")
    with get_conn() as conn:
        conn.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, user_id))
