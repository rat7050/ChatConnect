"""messaging.py - text, emoji, stickers, files, reactions and automatic deletion.

Every function receives the user_id taken from the server-side login session.
The client never tells us who it is, and every query checks that user_id.

When is a message deleted?
  1. The receiver opens the chat  -> the message is marked "viewed" (both people can see it).
  2. When either person leaves the chat, viewed messages are deleted together with their
     reactions and any attached file.
  Messages the receiver has not viewed yet are never deleted (offline delivery).
"""
import mimetypes
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import crypto
import emoji as emoji_lib
import firebase_store
from database import get_conn, get_user, now_iso

ALLOWED_REACTIONS = frozenset(emoji_lib.EMOJI_DATA)
REACTION_FAVORITES = ("😀", "😂", "😭", "😢", "🥹", "😊", "❤️", "👍", "👎", "🔥", "🥳", "🙏")
_REACTION_FAVORITE_SET = frozenset(REACTION_FAVORITES)
REACTION_EMOJI_CHOICES = tuple(
    (
        glyph,
        emoji_lib.EMOJI_DATA[glyph].get("en", "").strip(":").replace("_", " "),
    )
    for glyph in (
        *REACTION_FAVORITES,
        *(glyph for glyph in emoji_lib.EMOJI_DATA if glyph not in _REACTION_FAVORITE_SET),
    )
)


def _contains_reaction_term(normalized, terms):
    return any(f" {term} " in normalized for term in terms)


def _reaction_category(glyph, name):
    normalized = " " + re.sub(r"[^a-z0-9]+", " ", name.casefold()).strip() + " "
    if _contains_reaction_term(normalized, ("flag", "regional indicator")) or any(
        0x1F1E6 <= ord(character) <= 0x1F1FF for character in glyph
    ):
        return "Flags"
    if " cat face " in normalized or " cat with " in normalized:
        return "Smileys & People"
    if _contains_reaction_term(normalized, (
        "food", "drink", "beverage", "fruit", "vegetable", "meal", "cooking", "bread", "cheese",
        "meat", "candy", "cake", "cookie", "rice", "noodle", "sushi", "bento", "pie", "juice",
        "beer", "wine", "coffee", "tea", "pizza", "hamburger", "sandwich", "hot dog", "popcorn",
        "cup", "takeout", "fork", "spoon", "chopsticks", "taco", "burrito", "salad", "ice cream",
        "pretzel", "bagel", "waffle", "pancake", "dumpling", "lollipop", "cocktail", "olive",
        "avocado", "coconut", "mushroom", "sweet potato",
    )):
        return "Food & Drink"
    if _contains_reaction_term(normalized, (
        "animal", "bear", "cat", "dog", "bird", "fish", "mammal", "reptile", "turtle", "snake",
        "lizard", "frog", "crab", "lobster", "shrimp", "octopus", "whale", "dolphin", "butterfly",
        "bee", "bug", "spider", "ant", "wolf", "fox", "lion", "tiger", "horse", "unicorn",
        "monkey", "rabbit", "penguin", "duck", "chicken", "pig", "cow", "mouse", "rat", "bat",
        "dragon", "insect", "snail", "worm", "beetle", "seal", "otter", "koala", "panda", "sloth",
        "hedgehog", "skunk", "raccoon", "swan", "eagle", "owl", "parrot", "flamingo", "peacock",
        "dinosaur", "mammoth", "plant", "flower", "blossom", "tree", "leaf", "rose", "tulip",
        "sun", "moon", "cloud", "weather", "rainbow", "snowflake", "lightning", "fire", "droplet",
        "water", "wind", "tornado", "earth", "volcano", "seedling", "herb", "cactus",
    )):
        return "Animals & Nature"
    if _contains_reaction_term(normalized, (
        "face", "person", "people", "family", "woman", "man", "child", "baby", "adult", "hand",
        "thumb", "thumbs", "palm", "fist", "foot", "body", "hair", "eye", "ear", "nose", "mouth", "brain",
        "heart", "hearts", "kiss", "hug", "pregnant", "deaf", "blind", "wheelchair", "dancer",
        "ballet", "walking", "running", "smile", "smiling", "grinning", "crying", "laughing",
        "emotion", "alien", "ghost", "skull", "star struck", "skin tone",
    )):
        return "Smileys & People"
    if _contains_reaction_term(normalized, (
        "medal", "trophy", "sport", "ball", "game", "playing", "art", "arts", "artist", "musical", "music",
        "theater", "circus", "performing", "ticket", "fireworks", "party", "confetti", "juggling",
        "ski", "snowboard", "surf", "swimming", "soccer", "basketball", "baseball", "tennis",
        "volleyball", "football", "rugby", "cricket", "badminton", "hockey", "billiards", "golf",
        "bowling", "dart", "chess", "cards", "dice", "fishing", "kite", "boxing", "wrestling",
    )):
        return "Activities"
    if _contains_reaction_term(normalized, (
        "vehicle", "car", "automobile", "truck", "bus", "taxi", "airplane", "aircraft", "helicopter",
        "train", "railway", "station", "ship", "boat", "ferry", "bicycle", "motorcycle", "road",
        "bridge", "building", "house", "hotel", "castle", "city", "mountain", "beach", "island",
        "map", "compass", "airport", "camping", "sunrise", "sunset", "lighthouse", "park", "globe",
    )):
        return "Travel & Places"
    if _contains_reaction_term(normalized, (
        "symbol", "arrow", "sign", "button", "zodiac", "cross", "check mark", "question mark",
        "exclamation", "currency", "number", "letter", "religion", "peace", "infinity", "recycling",
        "warning", "prohibited", "radioactive", "biohazard", "punctuation", "transgender",
    )):
        return "Symbols"
    return "Objects"


REACTION_CATEGORY_ICONS = (
    ("Smileys & People", "😀"),
    ("Animals & Nature", "🐻"),
    ("Food & Drink", "🍔"),
    ("Activities", "⚽"),
    ("Travel & Places", "🚗"),
    ("Objects", "💡"),
    ("Symbols", "🔣"),
    ("Flags", "🏳️"),
)
_reaction_groups = {name: [] for name, _ in REACTION_CATEGORY_ICONS}
for _glyph, _name in REACTION_EMOJI_CHOICES:
    _reaction_groups[_reaction_category(_glyph, _name)].append((_glyph, _name))
REACTION_EMOJI_CATEGORIES = {
    name: tuple(_reaction_groups[name]) for name, _ in REACTION_CATEGORY_ICONS
}
MAX_LENGTH = 1000
if os.environ.get("VERCEL"):
    MAX_FILE_MB = 18
else:
    MAX_FILE_MB = 50
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
UPLOAD_CHUNK_BYTES = 3 * 1024 * 1024
STORY_LIFETIME = timedelta(hours=24)
STORY_MIME_TYPES = frozenset({
    "image/jpeg", "image/png", "image/webp", "image/gif",
    "video/mp4", "video/webm", "video/ogg", "video/quicktime",
})
STORY_UPLOAD_TIMEOUT = timedelta(hours=1)
MESSAGE_EDIT_WINDOW = timedelta(minutes=5)
PRESENCE_TIMEOUT = 30  # seconds without a sign of life = the user has left the chat
TYPING_TIMEOUT = 4  # seconds without a typing update = the user stopped typing

# Stickers: id -> (big emoji, label). Anyone can also send an image file as a custom sticker.
STICKERS = {
    "party": ("🥳", "Party!"), "cool": ("😎", "Cool"), "wow": ("🤩", "Wow!"), "love": ("😍", "Love it"),
    "lol": ("😂", "LOL"), "hug": ("🤗", "Hug"), "cry": ("😭", "So sad"), "angry": ("😡", "Angry"),
    "thanks": ("🙏", "Thank you"), "yes": ("👍", "Yes"), "heart": ("❤️", "Love"), "fire": ("🔥", "Fire"),
    "congrats": ("🎉", "Congrats"), "hundred": ("💯", "100%"), "deal": ("🤝", "Deal"), "sleepy": ("😴", "Sleepy"),
    "hi": ("👋", "Hi!"), "clap": ("👏", "Well done"), "think": ("🤔", "Hmm..."), "angel": ("😇", "Innocent"),
}

MIME_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[A-Za-z0-9][\w.+-]*$")


def clean_text(text):
    """Return a cleaned message, or None if it is empty / too long / not text."""
    if not isinstance(text, str):
        return None
    text = "".join(ch for ch in text if ch.isprintable() or ch == "\n").strip()
    if not text or len(text) > MAX_LENGTH:
        return None
    return text


def _clean_filename(name):
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = "".join(ch for ch in name if ch.isprintable()).strip()[:100]
    return name or "file"


def _firebase_upload_chunks(upload_id, collection):
    chunks = firebase_store.get(f"{collection}/{upload_id}", {})
    if not isinstance(chunks, dict):
        return None
    expected = [str(index) for index in range(len(chunks))]
    if sorted(chunks, key=int) != expected:
        return None
    return firebase_store.join_blob_chunks(chunks)


def _firebase_visible_story(user_id, story_id, now):
    story = firebase_store.get("stories/" + story_id)
    if story is None or story.get("expires_at", "") <= now:
        return None
    conversations = firebase_store.get("conversations/" + user_id, {})
    if story.get("owner_id") != user_id and not (
        isinstance(conversations, dict) and story.get("owner_id") in conversations
    ):
        return None
    return story


def _remember_conversation(conn, user_id, peer_id, activity=None):
    timestamp = activity or now_iso()
    for owner_id, other_id in ((user_id, peer_id), (peer_id, user_id)):
        if activity is None:
            conn.execute(
                "INSERT INTO conversations (user_id, peer_id, created_at, last_activity) "
                "VALUES (?,?,?,?) ON CONFLICT(user_id, peer_id) DO NOTHING",
                (owner_id, other_id, timestamp, timestamp),
            )
        else:
            conn.execute(
                "INSERT INTO conversations (user_id, peer_id, created_at, last_activity) VALUES (?,?,?,?) "
                "ON CONFLICT(user_id, peer_id) DO UPDATE SET last_activity = excluded.last_activity",
                (owner_id, other_id, timestamp, timestamp),
            )


def _insert(receiver_id, sender_id, **fields):
    """Insert one message after checking both users exist. Returns (ok, error)."""
    if sender_id == receiver_id:
        return False, "You cannot message yourself."
    if firebase_store.enabled():
        if get_user(receiver_id) is None:
            return False, "That user does not exist."
        reply_to_id = fields.get("reply_to_id")
        if reply_to_id is not None:
            original = firebase_store.get_message(reply_to_id)
            if (
                original is None
                or firebase_store.pair_key(original.get("sender_id"), original.get("receiver_id"))
                != firebase_store.pair_key(sender_id, receiver_id)
            ):
                return False, "The message you are replying to is no longer available."
        row = {
            "id": str(uuid.uuid4()),
            "sender_id": sender_id,
            "receiver_id": receiver_id,
            "created_at": now_iso(),
            "status": "sent",
            "body": "",
            "kind": "text",
            "reply_to_id": None,
            "client_message_id": None,
        }
        row.update(fields)
        return firebase_store.insert_message(row)
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (receiver_id,)).fetchone() is None:
            return False, "That user does not exist."
        reply_to_id = fields.get("reply_to_id")
        if reply_to_id is not None:
            original = conn.execute(
                "SELECT 1 FROM messages WHERE id = ? AND "
                "((sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?))",
                (reply_to_id, sender_id, receiver_id, receiver_id, sender_id),
            ).fetchone()
            if original is None:
                return False, "The message you are replying to is no longer available."
        row = {"id": str(uuid.uuid4()), "sender_id": sender_id, "receiver_id": receiver_id,
               "created_at": now_iso(), "status": "sent", "body": "", "kind": "text",
               "reply_to_id": None, "client_message_id": None}
        row.update(fields)
        columns = ", ".join(row)
        marks = ", ".join(":" + key for key in row)
        statement = f"INSERT INTO messages ({columns}) VALUES ({marks})"
        if row["client_message_id"]:
            statement += " ON CONFLICT(sender_id, client_message_id) DO NOTHING"
        inserted = conn.execute(statement, row)
        if row["client_message_id"] and inserted.rowcount == 0:
            existing = conn.execute(
                "SELECT receiver_id FROM messages WHERE sender_id = ? AND client_message_id = ?",
                (sender_id, row["client_message_id"]),
            ).fetchone()
            if existing and existing["receiver_id"] == receiver_id:
                return True, ""
            return False, "This message ID was already used."
        _remember_conversation(conn, sender_id, receiver_id, row["created_at"])
    return True, ""


def send_message(sender_id, receiver_id, text, reply_to_id=None, client_message_id=None):
    """Text or emoji — body is AES-256-GCM encrypted before storage."""
    text = clean_text(text)
    if text is None:
        return False, f"Message must be 1-{MAX_LENGTH} characters."
    if client_message_id is not None:
        try:
            if str(uuid.UUID(client_message_id)) != client_message_id:
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            return False, "Invalid message ID."
    encrypted_body = crypto.encrypt_text(text, sender_id, receiver_id)
    return _insert(
        receiver_id, sender_id, body=encrypted_body, kind="text",
        reply_to_id=reply_to_id, client_message_id=client_message_id,
    )


def edit_message(user_id, message_id, text):
    cleaned = clean_text(text)
    if cleaned is None:
        return False, f"Message must be 1-{MAX_LENGTH} characters."
    cutoff = (
        datetime.now(timezone.utc) - MESSAGE_EDIT_WINDOW
    ).isoformat()
    if firebase_store.enabled():
        message = firebase_store.get_message(message_id)
        if message is None or message.get("sender_id") != user_id or message.get("kind") != "text":
            return False, "You can only edit your own text messages."
        if message["created_at"] < cutoff:
            return False, "Messages can only be edited within 5 minutes."
        edited_at = now_iso()
        path = firebase_store.message_path(user_id, message["receiver_id"], message_id)

        def update_record(current):
            if (
                current is None
                or current.get("sender_id") != user_id
                or current.get("kind") != "text"
                or current.get("created_at", "") < cutoff
            ):
                return current
            return {
                **current,
                "body": firebase_store.encode_blob(
                    crypto.encrypt_text(cleaned, user_id, message["receiver_id"])
                ),
                "edited_at": edited_at,
            }

        updated = firebase_store.transaction(path, update_record)
        if not updated or updated.get("edited_at") != edited_at:
            return False, "Messages can only be edited within 5 minutes."
        firebase_store.notify_conversation(user_id, message["receiver_id"])
        return True, ""
    with get_conn() as conn:
        message = conn.execute(
            "SELECT receiver_id, created_at FROM messages "
            "WHERE id = ? AND sender_id = ? AND kind = 'text'",
            (message_id, user_id),
        ).fetchone()
        if message is None:
            return False, "You can only edit your own text messages."
        if message["created_at"] < cutoff:
            return False, "Messages can only be edited within 5 minutes."
        edited_at = now_iso()
        result = conn.execute(
            "UPDATE messages SET body = ?, edited_at = ? "
            "WHERE id = ? AND sender_id = ? AND kind = 'text' AND created_at >= ?",
            (
                crypto.encrypt_text(cleaned, user_id, message["receiver_id"]),
                edited_at, message_id, user_id, cutoff,
            ),
        )
        if result.rowcount != 1:
            return False, "Messages can only be edited within 5 minutes."
    return True, ""


def send_sticker(sender_id, receiver_id, sticker_id, reply_to_id=None):
    # Sticker IDs are plain ASCII keys — no user content, not encrypted.
    if sticker_id not in STICKERS:
        return False, "Unknown sticker."
    return _insert(receiver_id, sender_id, body=sticker_id, kind="sticker", reply_to_id=reply_to_id)


def send_file(sender_id, receiver_id, name, mime, data, reply_to_id=None):
    """Any file type (photo, video, document ...) up to MAX_FILE_MB.
    The binary payload is AES-256-GCM encrypted before storage.
    """
    if not data:
        return False, "The file is empty."
    if len(data) > MAX_FILE_BYTES:
        return False, f"The file is too big (maximum {MAX_FILE_MB} MB)."
    name = _clean_filename(name)
    if not mime or not MIME_RE.match(mime) or mime == "application/octet-stream":
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    encrypted_data = crypto.encrypt_bytes(data, sender_id, receiver_id)
    return _insert(receiver_id, sender_id, kind="file", file_name=name, file_mime=mime,
                   file_size=len(data), file_data=encrypted_data, reply_to_id=reply_to_id)


def create_file_upload(sender_id, receiver_id, name, mime, size, reply_to_id=None):
    if sender_id == receiver_id:
        return False, "You cannot message yourself.", None
    if not isinstance(size, int) or not 0 < size <= MAX_FILE_BYTES:
        return False, f"Files must be 1 byte-{MAX_FILE_MB} MB.", None
    name = _clean_filename(name)
    if not mime or not MIME_RE.match(mime) or mime == "application/octet-stream":
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    upload_id = str(uuid.uuid4())
    chunk_count = (size + UPLOAD_CHUNK_BYTES - 1) // UPLOAD_CHUNK_BYTES
    if firebase_store.enabled():
        if get_user(receiver_id) is None:
            return False, "That user does not exist.", None
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
        uploads = firebase_store.get("message_uploads", {})
        active = 0
        if isinstance(uploads, dict):
            for existing_id, upload in uploads.items():
                if upload.get("created_at", "") < cutoff:
                    firebase_store.delete("message_uploads/" + existing_id)
                    firebase_store.delete("message_upload_chunks/" + existing_id)
                elif upload.get("sender_id") == sender_id:
                    active += 1
        if active >= 3:
            return False, "Too many unfinished uploads. Try sending again shortly.", None
        firebase_store.set_value(
            "message_uploads/" + upload_id,
            {
                "id": upload_id,
                "sender_id": sender_id,
                "receiver_id": receiver_id,
                "file_name": name,
                "file_mime": mime,
                "file_size": size,
                "chunk_count": chunk_count,
                "reply_to_id": reply_to_id,
                "created_at": now_iso(),
            },
        )
        return True, "", upload_id
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (receiver_id,)).fetchone() is None:
            return False, "That user does not exist.", None
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
        conn.execute("DELETE FROM message_uploads WHERE created_at < ?", (cutoff,))
        active = conn.execute(
            "SELECT COUNT(*) AS count FROM message_uploads WHERE sender_id = ?", (sender_id,)
        ).fetchone()["count"]
        if active >= 3:
            return False, "Too many unfinished uploads. Try sending again shortly.", None
        conn.execute(
            "INSERT INTO message_uploads "
            "(id, sender_id, receiver_id, file_name, file_mime, file_size, chunk_count, reply_to_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (upload_id, sender_id, receiver_id, name, mime, size, chunk_count, reply_to_id, now_iso()),
        )
    return True, "", upload_id


def store_file_upload_chunk(user_id, upload_id, chunk_index, data):
    if not isinstance(data, bytes):
        return False, "Invalid file data."
    if firebase_store.enabled():
        upload = firebase_store.get("message_uploads/" + upload_id)
        if upload is None or upload.get("sender_id") != user_id:
            return False, "This upload is no longer available."
        if not isinstance(chunk_index, int) or not 0 <= chunk_index < upload["chunk_count"]:
            return False, "Invalid file chunk."
        expected_size = min(
            UPLOAD_CHUNK_BYTES, upload["file_size"] - chunk_index * UPLOAD_CHUNK_BYTES
        )
        if len(data) != expected_size:
            return False, "The uploaded file chunk has an invalid size."
        firebase_store.set_value(
            f"message_upload_chunks/{upload_id}/{chunk_index}",
            firebase_store.encode_blob(data),
        )
        return True, ""
    with get_conn() as conn:
        upload = conn.execute(
            "SELECT file_size, chunk_count FROM message_uploads WHERE id = ? AND sender_id = ?",
            (upload_id, user_id),
        ).fetchone()
        if upload is None:
            return False, "This upload is no longer available."
        if not isinstance(chunk_index, int) or not 0 <= chunk_index < upload["chunk_count"]:
            return False, "Invalid file chunk."
        expected_size = min(
            UPLOAD_CHUNK_BYTES, upload["file_size"] - chunk_index * UPLOAD_CHUNK_BYTES
        )
        if len(data) != expected_size:
            return False, "The uploaded file chunk has an invalid size."
        conn.execute(
            "INSERT INTO message_upload_chunks (upload_id, chunk_index, chunk_data) VALUES (?,?,?) "
            "ON CONFLICT(upload_id, chunk_index) DO UPDATE SET chunk_data = excluded.chunk_data",
            (upload_id, chunk_index, data),
        )
    return True, ""


def complete_file_upload(user_id, upload_id):
    if firebase_store.enabled():
        upload = firebase_store.get("message_uploads/" + upload_id)
        if upload is None or upload.get("sender_id") != user_id:
            return False, "This upload is no longer available."
        chunks = firebase_store.get("message_upload_chunks/" + upload_id, {})
        if not isinstance(chunks, dict) or len(chunks) != upload["chunk_count"] or any(
            str(index) not in chunks for index in range(upload["chunk_count"])
        ):
            return False, "The file upload is incomplete. Please try again."
        payload = firebase_store.join_blob_chunks(chunks)
        if len(payload) != upload["file_size"]:
            return False, "The uploaded file size did not match. Please try again."
        ok, error = send_file(
            user_id, upload["receiver_id"], upload["file_name"], upload["file_mime"],
            payload, reply_to_id=upload.get("reply_to_id"),
        )
        if not ok:
            return False, error
        firebase_store.delete("message_uploads/" + upload_id)
        firebase_store.delete("message_upload_chunks/" + upload_id)
        return True, ""
    with get_conn() as conn:
        upload = conn.execute(
            "SELECT * FROM message_uploads WHERE id = ? AND sender_id = ?",
            (upload_id, user_id),
        ).fetchone()
        if upload is None:
            return False, "This upload is no longer available."
        chunks = conn.execute(
            "SELECT chunk_index, chunk_data FROM message_upload_chunks "
            "WHERE upload_id = ? ORDER BY chunk_index",
            (upload_id,),
        ).fetchall()
    if len(chunks) != upload["chunk_count"] or any(
        chunk["chunk_index"] != index for index, chunk in enumerate(chunks)
    ):
        return False, "The file upload is incomplete. Please try again."
    payload = b"".join(bytes(chunk["chunk_data"]) for chunk in chunks)
    if len(payload) != upload["file_size"]:
        return False, "The uploaded file size did not match. Please try again."
    ok, error = send_file(
        user_id, upload["receiver_id"], upload["file_name"], upload["file_mime"],
        payload, reply_to_id=upload["reply_to_id"],
    )
    if not ok:
        return False, error
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM message_uploads WHERE id = ? AND sender_id = ?", (upload_id, user_id)
        )
    return True, ""


def cancel_file_upload(user_id, upload_id):
    if firebase_store.enabled():
        upload = firebase_store.get("message_uploads/" + upload_id)
        if upload and upload.get("sender_id") == user_id:
            firebase_store.delete("message_uploads/" + upload_id)
            firebase_store.delete("message_upload_chunks/" + upload_id)
        return
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM message_uploads WHERE id = ? AND sender_id = ?", (upload_id, user_id)
        )


def create_story_upload(owner_id, name, mime, size):
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_FILE_BYTES:
        return False, f"Stories must be 1 byte-{MAX_FILE_MB} MB.", None
    if not isinstance(mime, str) or mime not in STORY_MIME_TYPES:
        return False, "Choose a JPG, PNG, WebP, GIF, MP4, WebM, OGG, or MOV file.", None
    name = _clean_filename(name)
    upload_id = str(uuid.uuid4())
    chunk_count = (size + UPLOAD_CHUNK_BYTES - 1) // UPLOAD_CHUNK_BYTES
    cutoff = (datetime.now(timezone.utc) - STORY_UPLOAD_TIMEOUT).isoformat(timespec="seconds")
    if firebase_store.enabled():
        uploads = firebase_store.get("story_uploads", {})
        active = 0
        if isinstance(uploads, dict):
            for existing_id, upload in uploads.items():
                if upload.get("created_at", "") < cutoff:
                    firebase_store.delete("story_uploads/" + existing_id)
                    firebase_store.delete("story_upload_chunks/" + existing_id)
                elif upload.get("owner_id") == owner_id:
                    active += 1
        if active >= 3:
            return False, "Too many unfinished story uploads. Try again shortly.", None
        firebase_store.set_value(
            "story_uploads/" + upload_id,
            {
                "id": upload_id,
                "owner_id": owner_id,
                "file_name": name,
                "file_mime": mime,
                "file_size": size,
                "chunk_count": chunk_count,
                "created_at": now_iso(),
            },
        )
        return True, "", upload_id
    with get_conn() as conn:
        conn.execute("DELETE FROM story_uploads WHERE created_at < ?", (cutoff,))
        active = conn.execute(
            "SELECT COUNT(*) AS count FROM story_uploads WHERE owner_id = ?", (owner_id,)
        ).fetchone()["count"]
        if active >= 3:
            return False, "Too many unfinished story uploads. Try again shortly.", None
        conn.execute(
            "INSERT INTO story_uploads "
            "(id, owner_id, file_name, file_mime, file_size, chunk_count, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (upload_id, owner_id, name, mime, size, chunk_count, now_iso()),
        )
    return True, "", upload_id


def store_story_upload_chunk(owner_id, upload_id, chunk_index, data):
    if not isinstance(data, bytes):
        return False, "Invalid story data."
    if firebase_store.enabled():
        upload = firebase_store.get("story_uploads/" + upload_id)
        if upload is None or upload.get("owner_id") != owner_id:
            return False, "This story upload is no longer available."
        if not isinstance(chunk_index, int) or not 0 <= chunk_index < upload["chunk_count"]:
            return False, "Invalid story chunk."
        expected_size = min(
            UPLOAD_CHUNK_BYTES, upload["file_size"] - chunk_index * UPLOAD_CHUNK_BYTES
        )
        if len(data) != expected_size:
            return False, "The uploaded story chunk has an invalid size."
        firebase_store.set_value(
            f"story_upload_chunks/{upload_id}/{chunk_index}",
            firebase_store.encode_blob(data),
        )
        return True, ""
    with get_conn() as conn:
        upload = conn.execute(
            "SELECT file_size, chunk_count FROM story_uploads WHERE id = ? AND owner_id = ?",
            (upload_id, owner_id),
        ).fetchone()
        if upload is None:
            return False, "This story upload is no longer available."
        if not isinstance(chunk_index, int) or not 0 <= chunk_index < upload["chunk_count"]:
            return False, "Invalid story chunk."
        expected_size = min(
            UPLOAD_CHUNK_BYTES, upload["file_size"] - chunk_index * UPLOAD_CHUNK_BYTES
        )
        if len(data) != expected_size:
            return False, "The uploaded story chunk has an invalid size."
        conn.execute(
            "INSERT INTO story_upload_chunks (upload_id, chunk_index, chunk_data) VALUES (?,?,?) "
            "ON CONFLICT(upload_id, chunk_index) DO UPDATE SET chunk_data = excluded.chunk_data",
            (upload_id, chunk_index, data),
        )
    return True, ""


def complete_story_upload(owner_id, upload_id):
    if firebase_store.enabled():
        upload = firebase_store.get("story_uploads/" + upload_id)
        if upload is None or upload.get("owner_id") != owner_id:
            return False, "This story upload is no longer available."
        chunks = firebase_store.get("story_upload_chunks/" + upload_id, {})
        if not isinstance(chunks, dict) or len(chunks) != upload["chunk_count"] or any(
            str(index) not in chunks for index in range(upload["chunk_count"])
        ):
            return False, "The story upload is incomplete. Please try again."
        payload = firebase_store.join_blob_chunks(chunks)
        if len(payload) != upload["file_size"]:
            return False, "The uploaded story size did not match. Please try again."
        created_at = datetime.now(timezone.utc)
        story_id = str(uuid.uuid4())
        encrypted = crypto.encrypt_bytes(payload, owner_id, owner_id)
        media_chunks = firebase_store.split_blob(encrypted, firebase_store.DATA_CHUNK_BYTES)
        firebase_store.set_value(
            "stories/" + story_id,
            {
                "id": story_id,
                "owner_id": owner_id,
                "file_name": upload["file_name"],
                "file_mime": upload["file_mime"],
                "file_size": upload["file_size"],
                "chunk_count": len(media_chunks),
                "created_at": created_at.isoformat(timespec="seconds"),
                "expires_at": (created_at + STORY_LIFETIME).isoformat(timespec="seconds"),
            },
        )
        for index, chunk in enumerate(media_chunks):
            firebase_store.set_value(f"story_media/{story_id}/{index}", chunk)
        firebase_store.delete("story_uploads/" + upload_id)
        firebase_store.delete("story_upload_chunks/" + upload_id)
        return True, ""
    with get_conn() as conn:
        upload = conn.execute(
            "SELECT * FROM story_uploads WHERE id = ? AND owner_id = ?",
            (upload_id, owner_id),
        ).fetchone()
        if upload is None:
            return False, "This story upload is no longer available."
        chunks = conn.execute(
            "SELECT chunk_index, chunk_data FROM story_upload_chunks "
            "WHERE upload_id = ? ORDER BY chunk_index",
            (upload_id,),
        ).fetchall()
        if len(chunks) != upload["chunk_count"] or any(
            chunk["chunk_index"] != index for index, chunk in enumerate(chunks)
        ):
            return False, "The story upload is incomplete. Please try again."
        payload = b"".join(bytes(chunk["chunk_data"]) for chunk in chunks)
        if len(payload) != upload["file_size"]:
            return False, "The uploaded story size did not match. Please try again."
        created_at = datetime.now(timezone.utc)
        conn.execute(
            "INSERT INTO stories "
            "(id, owner_id, file_name, file_mime, file_size, media_data, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                str(uuid.uuid4()), owner_id, upload["file_name"], upload["file_mime"],
                upload["file_size"], crypto.encrypt_bytes(payload, owner_id, owner_id),
                created_at.isoformat(timespec="seconds"),
                (created_at + STORY_LIFETIME).isoformat(timespec="seconds"),
            ),
        )
        conn.execute("DELETE FROM story_uploads WHERE id = ?", (upload_id,))
    return True, ""


def cancel_story_upload(owner_id, upload_id):
    if firebase_store.enabled():
        upload = firebase_store.get("story_uploads/" + upload_id)
        if upload and upload.get("owner_id") == owner_id:
            firebase_store.delete("story_uploads/" + upload_id)
            firebase_store.delete("story_upload_chunks/" + upload_id)
        return
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM story_uploads WHERE id = ? AND owner_id = ?", (upload_id, owner_id)
        )


def cleanup_stories():
    now = now_iso()
    upload_cutoff = (
        datetime.now(timezone.utc) - STORY_UPLOAD_TIMEOUT
    ).isoformat(timespec="seconds")
    if firebase_store.enabled():
        stories = firebase_store.get("stories", {})
        uploads = firebase_store.get("story_uploads", {})
        expired_stories = 0
        expired_uploads = 0
        if isinstance(stories, dict):
            for story_id, story in stories.items():
                if story.get("expires_at", "") <= now:
                    firebase_store.delete("stories/" + story_id)
                    firebase_store.delete("story_media/" + story_id)
                    firebase_store.delete("story_likes/" + story_id)
                    expired_stories += 1
        if isinstance(uploads, dict):
            for upload_id, upload in uploads.items():
                if upload.get("created_at", "") < upload_cutoff:
                    firebase_store.delete("story_uploads/" + upload_id)
                    firebase_store.delete("story_upload_chunks/" + upload_id)
                    expired_uploads += 1
        return {"stories": expired_stories, "uploads": expired_uploads}
    with get_conn() as conn:
        expired = conn.execute("DELETE FROM stories WHERE expires_at <= ?", (now,)).rowcount
        uploads = conn.execute(
            "DELETE FROM story_uploads WHERE created_at < ?", (upload_cutoff,)
        ).rowcount
    return {"stories": expired, "uploads": uploads}


def list_stories(user_id):
    now = now_iso()
    upload_cutoff = (
        datetime.now(timezone.utc) - STORY_UPLOAD_TIMEOUT
    ).isoformat(timespec="seconds")
    if firebase_store.enabled():
        fetched = firebase_store.get_many(
            ["conversations/" + user_id, "stories", "story_uploads"], {}
        )
        conversations = fetched.get("conversations/" + user_id, {})
        stories = fetched.get("stories", {})
        uploads = fetched.get("story_uploads", {})

        expired_updates = {}
        if isinstance(stories, dict):
            for story_id, story in list(stories.items()):
                if story.get("expires_at", "") <= now:
                    expired_updates["stories/" + story_id] = None
                    expired_updates["story_media/" + story_id] = None
                    expired_updates["story_likes/" + story_id] = None
                    stories.pop(story_id, None)
        if isinstance(uploads, dict):
            for upload_id, upload in uploads.items():
                if upload.get("created_at", "") < upload_cutoff:
                    expired_updates["story_uploads/" + upload_id] = None
                    expired_updates["story_upload_chunks/" + upload_id] = None
        if expired_updates:
            firebase_store.update_values(expired_updates)

        if not isinstance(stories, dict) or not stories:
            return []
        visible = []
        owner_paths = set()
        like_paths = []
        for story_id, story in stories.items():
            owner_id = story.get("owner_id")
            if story.get("expires_at", "") <= now or (
                owner_id != user_id
                and not (isinstance(conversations, dict) and owner_id in conversations)
            ):
                continue
            visible.append((story_id, story, owner_id))
            owner_paths.add("users/" + owner_id)
            like_paths.append("story_likes/" + story_id)
        if not visible:
            return []
        details = firebase_store.get_many(list(owner_paths) + like_paths)
        result = []
        for story_id, story, owner_id in visible:
            owner = details.get("users/" + owner_id)
            if not isinstance(owner, dict):
                continue
            likes = details.get("story_likes/" + story_id)
            likes = likes if isinstance(likes, dict) else {}
            result.append({
                key: story.get(key)
                for key in ("id", "owner_id", "file_name", "file_mime", "file_size", "created_at", "expires_at")
            } | {
                "username": owner["username"],
                "display_name": owner.get("display_name"),
                "likes_count": len(likes),
                "liked_by_me": user_id in likes,
            })
        return sorted(result, key=lambda story: story["created_at"], reverse=True)
    with get_conn() as conn:
        conn.execute("DELETE FROM stories WHERE expires_at <= ?", (now,))
        conn.execute(
            "DELETE FROM story_uploads WHERE created_at < ?", (upload_cutoff,)
        )
        rows = conn.execute(
            "SELECT s.id, s.owner_id, s.file_name, s.file_mime, s.file_size, "
            "s.created_at, s.expires_at, u.username, u.display_name, "
            "(SELECT COUNT(*) FROM story_likes l WHERE l.story_id = s.id) AS likes_count, "
            "EXISTS (SELECT 1 FROM story_likes l WHERE l.story_id = s.id AND l.user_id = ?) "
            "AS liked_by_me "
            "FROM stories s JOIN users u ON u.id = s.owner_id "
            "WHERE s.expires_at > ? AND (s.owner_id = ? OR EXISTS ("
            "SELECT 1 FROM conversations c WHERE c.user_id = ? AND c.peer_id = s.owner_id)) "
            "ORDER BY s.created_at DESC",
            (user_id, now, user_id, user_id),
        ).fetchall()
    stories = [dict(row) for row in rows]
    for story in stories:
        story["likes_count"] = int(story["likes_count"])
        story["liked_by_me"] = bool(story["liked_by_me"])
    return stories


def _visible_story(conn, user_id, story_id, now):
    return conn.execute(
        "SELECT s.id, s.owner_id, s.file_name, s.file_mime, s.media_data "
        "FROM stories s WHERE s.id = ? AND s.expires_at > ? AND "
        "(s.owner_id = ? OR EXISTS (SELECT 1 FROM conversations c "
        "WHERE c.user_id = ? AND c.peer_id = s.owner_id))",
        (story_id, now, user_id, user_id),
    ).fetchone()


def get_story_media(user_id, story_id):
    now = now_iso()
    if firebase_store.enabled():
        story = firebase_store.get("stories/" + story_id)
        conversations = firebase_store.get("conversations/" + user_id, {})
        if (
            story is None
            or story.get("expires_at", "") <= now
            or (
                story.get("owner_id") != user_id
                and not (isinstance(conversations, dict) and story.get("owner_id") in conversations)
            )
        ):
            if story and story.get("expires_at", "") <= now:
                firebase_store.delete("stories/" + story_id)
                firebase_store.delete("story_media/" + story_id)
                firebase_store.delete("story_likes/" + story_id)
            return None
        media_chunks = firebase_store.get("story_media/" + story_id, {})
        if not isinstance(media_chunks, dict) or len(media_chunks) != story.get("chunk_count"):
            return None
        encrypted = firebase_store.join_blob_chunks(media_chunks)
        payload = crypto.decrypt_bytes(encrypted, story["owner_id"], story["owner_id"])
        return story["file_name"], story["file_mime"], payload
    with get_conn() as conn:
        conn.execute("DELETE FROM stories WHERE expires_at <= ?", (now,))
        row = _visible_story(conn, user_id, story_id, now)
    if row is None:
        return None
    payload = crypto.decrypt_bytes(bytes(row["media_data"]), row["owner_id"], row["owner_id"])
    return row["file_name"], row["file_mime"], payload


def set_story_like(user_id, story_id, liked):
    now = now_iso()
    if firebase_store.enabled():
        story = _firebase_visible_story(user_id, story_id, now)
        if story is None:
            return None, "This story is no longer available."
        if story["owner_id"] == user_id:
            return None, "You cannot like your own story."
        like_path = f"story_likes/{story_id}/{user_id}"
        if liked:
            firebase_store.set_value(like_path, now)
        else:
            firebase_store.delete(like_path)
        likes = firebase_store.get("story_likes/" + story_id, {})
        return {"liked": bool(liked), "likes_count": len(likes) if isinstance(likes, dict) else 0}, ""
    with get_conn() as conn:
        conn.execute("DELETE FROM stories WHERE expires_at <= ?", (now,))
        story = _visible_story(conn, user_id, story_id, now)
        if story is None:
            return None, "This story is no longer available."
        if story["owner_id"] == user_id:
            return None, "You cannot like your own story."
        if liked:
            conn.execute(
                "INSERT INTO story_likes (story_id, user_id, created_at) VALUES (?,?,?) "
                "ON CONFLICT(story_id, user_id) DO NOTHING",
                (story_id, user_id, now),
            )
        else:
            conn.execute(
                "DELETE FROM story_likes WHERE story_id = ? AND user_id = ?",
                (story_id, user_id),
            )
        likes_count = conn.execute(
            "SELECT COUNT(*) AS count FROM story_likes WHERE story_id = ?",
            (story_id,),
        ).fetchone()["count"]
    return {"liked": bool(liked), "likes_count": int(likes_count)}, ""


def reply_to_story(user_id, story_id, text, client_message_id=None):
    now = now_iso()
    if firebase_store.enabled():
        story = _firebase_visible_story(user_id, story_id, now)
        if story is None:
            return False, "This story is no longer available."
        if story["owner_id"] == user_id:
            return False, "You cannot reply to your own story."
        return send_message(
            user_id, story["owner_id"], text, client_message_id=client_message_id,
        )
    with get_conn() as conn:
        conn.execute("DELETE FROM stories WHERE expires_at <= ?", (now,))
        story = _visible_story(conn, user_id, story_id, now)
    if story is None:
        return False, "This story is no longer available."
    if story["owner_id"] == user_id:
        return False, "You cannot reply to your own story."
    return send_message(
        user_id, story["owner_id"], text, client_message_id=client_message_id,
    )


def delete_story(owner_id, story_id):
    if firebase_store.enabled():
        story = firebase_store.get("stories/" + story_id)
        if story is None or story.get("owner_id") != owner_id:
            return False
        firebase_store.delete("stories/" + story_id)
        firebase_store.delete("story_media/" + story_id)
        firebase_store.delete("story_likes/" + story_id)
        return True
    with get_conn() as conn:
        result = conn.execute(
            "DELETE FROM stories WHERE id = ? AND owner_id = ?",
            (story_id, owner_id),
        )
    return result.rowcount > 0


# ---------------------------------------------------------------- deletion
def delete_message(user_id, message_id):
    """Delete one of the user's messages and its reactions or attachment."""
    if firebase_store.enabled():
        message = firebase_store.get_message(message_id)
        if message is None or message.get("sender_id") != user_id:
            return False
        message["id"] = message_id
        firebase_store.delete_message_record(message)
        return True
    with get_conn() as conn:
        cursor = conn.execute(
            "DELETE FROM messages WHERE id = ? AND sender_id = ?",
            (message_id, user_id),
        )
        return cursor.rowcount > 0


def _sweep(conn):
    """Delete viewed messages when nobody has the chat open, including after presence expires."""
    conn.execute("DELETE FROM presence WHERE last_seen < ?", (time.time() - PRESENCE_TIMEOUT,))
    ready = (
        "viewed_at IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM presence p WHERE p.user_id = messages.sender_id AND p.peer_id = messages.receiver_id) "
        "AND NOT EXISTS (SELECT 1 FROM presence p WHERE p.user_id = messages.receiver_id AND p.peer_id = messages.sender_id)"
    )
    # A tiny note (no message text) so the sender can still see that the messages were read.
    conn.execute(
        "INSERT INTO read_receipts (sender_id, receiver_id, read_at) "
        f"SELECT sender_id, receiver_id, viewed_at FROM messages WHERE {ready}"
    )
    conn.execute(f"DELETE FROM messages WHERE {ready}")  # reactions are removed by ON DELETE CASCADE
    conn.execute("DELETE FROM reactions WHERE message_id NOT IN (SELECT id FROM messages)")


def _firebase_delete_viewed_messages(user_a, user_b, messages=None):
    """Delete all viewed messages (plus attachments, reactions, and indexes) in a Firebase chat."""
    if messages is None:
        messages = firebase_store.get_pair_messages(user_a, user_b)
    viewed = [message for message in messages if message.get("viewed_at") is not None]
    if viewed:
        firebase_store.delete_message_records(viewed)
    return [message for message in messages if message.get("viewed_at") is None]


def _firebase_sweep_conversation(user_a, user_b):
    now = time.time()
    presences = firebase_store.get_many(["presence/" + user_a, "presence/" + user_b])
    presence_a = presences.get("presence/" + user_a)
    presence_b = presences.get("presence/" + user_b)
    stale_updates = {}
    if presence_a and presence_a.get("last_seen", 0) < now - PRESENCE_TIMEOUT:
        stale_updates["presence/" + user_a] = None
        presence_a = None
    if presence_b and presence_b.get("last_seen", 0) < now - PRESENCE_TIMEOUT:
        stale_updates["presence/" + user_b] = None
        presence_b = None
    if stale_updates:
        firebase_store.update_values(stale_updates)
    if (
        presence_a and presence_a.get("peer_id") == user_b
        or presence_b and presence_b.get("peer_id") == user_a
    ):
        return
    _firebase_delete_viewed_messages(user_a, user_b)


def _delete_viewed_messages(conn, condition, parameters):
    where = f"viewed_at IS NOT NULL AND ({condition})"
    conn.execute(
        "INSERT INTO read_receipts (sender_id, receiver_id, read_at) "
        f"SELECT sender_id, receiver_id, viewed_at FROM messages WHERE {where}",
        parameters,
    )
    conn.execute(f"DELETE FROM messages WHERE {where}", parameters)


def open_conversation(user_id, peer_id):
    """Called every couple of seconds while this chat is open on screen.

    Marks the user as present, marks incoming messages as viewed, runs the cleanup and returns
    all stored messages between the two users (files are NOT included here, see get_file).
    """
    if firebase_store.enabled():
        pair_messages_path = "messages/" + firebase_store.pair_key(user_id, peer_id)
        conversation_path = f"conversations/{user_id}/{peer_id}"
        peer_path = "users/" + peer_id
        fetched = firebase_store.get_many([peer_path, conversation_path, pair_messages_path])
        if fetched.get(peer_path) is None:
            return []
        timestamp = now_iso()
        if fetched.get(conversation_path) is None:
            firebase_store.ensure_conversation(user_id, peer_id, timestamp)
        rows = firebase_store.decode_pair_messages(fetched.get(pair_messages_path) or {})
        read_at = now_iso()
        updates = {
            "presence/" + user_id: {"peer_id": peer_id, "last_seen": time.time()},
        }
        changed = False
        for row in rows:
            if (
                row["receiver_id"] == user_id
                and row["sender_id"] == peer_id
                and row.get("viewed_at") is None
            ):
                msg_path = firebase_store.message_path(user_id, peer_id, row["id"])
                updates[msg_path + "/viewed_at"] = read_at
                updates[msg_path + "/status"] = "delivered"
                row["viewed_at"] = read_at
                row["status"] = "delivered"
                changed = True
        firebase_store.update_values(updates)
        if changed:
            firebase_store.notify_conversation(user_id, peer_id)
        messages_by_id = {row["id"]: row for row in rows}
        result = []
        edit_cutoff = (
            datetime.now(timezone.utc) - MESSAGE_EDIT_WINDOW
        ).isoformat()
        for message in rows:
            if message["kind"] == "text":
                message["body"] = crypto.decrypt_text(
                    message["body"], message["sender_id"], message["receiver_id"]
                )
            elif message["kind"] == "file":
                message["body"] = ""
            message["can_edit"] = (
                message["sender_id"] == user_id
                and message["kind"] == "text"
                and message["created_at"] >= edit_cutoff
            )
            reply = messages_by_id.get(message.get("reply_to_id"))
            message["reply_sender_id"] = (
                reply["sender_id"] if reply else None
            )
            message["reply_receiver_id"] = (
                reply["receiver_id"] if reply else None
            )
            if message.get("reply_to_id"):
                if reply is None:
                    message["reply_preview"] = "Message is no longer available."
                elif reply["kind"] == "text":
                    message["reply_preview"] = crypto.decrypt_text(
                        reply["body"], reply["sender_id"], reply["receiver_id"]
                    )
                elif reply["kind"] == "file":
                    message["reply_preview"] = "📎 " + (reply.get("file_name") or "File")
                elif reply["kind"] == "sticker":
                    emoji, label = STICKERS.get(reply["body"], ("🎭", "Sticker"))
                    message["reply_preview"] = f"{emoji} {label}"
                else:
                    message["reply_preview"] = "Message is no longer available."
            result.append(message)
        return result
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (peer_id,)).fetchone() is None:
            return []
        _remember_conversation(conn, user_id, peer_id)
        conn.execute(
            "INSERT INTO presence (user_id, peer_id, last_seen) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET peer_id = excluded.peer_id, last_seen = excluded.last_seen",
            (user_id, peer_id, time.time()),
        )
        conn.execute(
            "UPDATE messages SET viewed_at = ?, status = 'delivered' "
            "WHERE receiver_id = ? AND sender_id = ? AND viewed_at IS NULL",
            (now_iso(), user_id, peer_id),
        )
        _sweep(conn)
        rows = conn.execute(
            "SELECT m.id, m.sender_id, m.receiver_id, m.kind, m.body, m.created_at, m.edited_at, m.status, m.viewed_at, "
            "m.file_name, m.file_mime, m.file_size, m.reply_to_id, "
            "r.sender_id AS reply_sender_id, r.receiver_id AS reply_receiver_id, "
            "r.kind AS reply_kind, r.body AS reply_body, r.file_name AS reply_file_name "
            "FROM messages m LEFT JOIN messages r ON r.id = m.reply_to_id "
            "AND ((r.sender_id = m.sender_id AND r.receiver_id = m.receiver_id) "
            "OR (r.sender_id = m.receiver_id AND r.receiver_id = m.sender_id)) "
            "WHERE (m.sender_id = :me AND m.receiver_id = :peer) "
            "OR (m.sender_id = :peer AND m.receiver_id = :me) "
            "ORDER BY m.created_at, m.id",
            {"me": user_id, "peer": peer_id},
        ).fetchall()
    result = []
    edit_cutoff = (
        datetime.now(timezone.utc) - MESSAGE_EDIT_WINDOW
    ).isoformat()
    for r in rows:
        m = dict(r)
        # Decrypt text bodies (sticker IDs are plain strings — decrypt_text handles that gracefully)
        if m["kind"] == "text":
            m["body"] = crypto.decrypt_text(m["body"], m["sender_id"], m["receiver_id"])
        elif m["kind"] == "file":
            # PostgreSQL returns the empty BYTEA body as bytes; it is not shown to clients.
            m["body"] = ""
        m["can_edit"] = (
            m["sender_id"] == user_id
            and m["kind"] == "text"
            and m["created_at"] >= edit_cutoff
        )
        if m["reply_to_id"]:
            if m["reply_kind"] == "text":
                m["reply_preview"] = crypto.decrypt_text(
                    m["reply_body"], m["reply_sender_id"], m["reply_receiver_id"]
                )
            elif m["reply_kind"] == "file":
                m["reply_preview"] = "📎 " + (m["reply_file_name"] or "File")
            elif m["reply_kind"] == "sticker":
                emoji, label = STICKERS.get(m["reply_body"], ("🎭", "Sticker"))
                m["reply_preview"] = f"{emoji} {label}"
            else:
                m["reply_preview"] = "Message is no longer available."
        result.append(m)
    return result


def leave_chat(user_id, peer_id):
    """Delete viewed messages in this conversation when either user leaves."""
    if firebase_store.enabled():
        presence = firebase_store.get("presence/" + user_id)
        if presence and presence.get("peer_id") == peer_id:
            firebase_store.delete("presence/" + user_id)
        status = firebase_store.get("user_status/" + user_id)
        if status and status.get("typing_peer_id") == peer_id:
            firebase_store.update_values({
                f"user_status/{user_id}/typing_peer_id": None,
                f"user_status/{user_id}/typing_seen": None,
            })
        _firebase_delete_viewed_messages(user_id, peer_id)
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM presence WHERE user_id = ? AND peer_id = ?", (user_id, peer_id))
        conn.execute(
            "UPDATE user_status SET typing_peer_id = NULL, typing_seen = NULL "
            "WHERE user_id = ? AND typing_peer_id = ?",
            (user_id, peer_id),
        )
        _delete_viewed_messages(
            conn,
            "(sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?)",
            (user_id, peer_id, peer_id, user_id),
        )
        _sweep(conn)


def leave_all_chats(user_id):
    """Remove this user's presence and delete their viewed messages from all chats."""
    if firebase_store.enabled():
        fetched = firebase_store.get_many(
            ["presence/" + user_id, "user_status/" + user_id, "conversations/" + user_id]
        )
        presence = fetched.get("presence/" + user_id)
        status = fetched.get("user_status/" + user_id)
        conversation_map = fetched.get("conversations/" + user_id)
        updates = {"presence/" + user_id: None}
        if status:
            updates[f"user_status/{user_id}/typing_peer_id"] = None
            updates[f"user_status/{user_id}/typing_seen"] = None
        firebase_store.update_values(updates)

        peer_ids = set()
        if isinstance(presence, dict) and presence.get("peer_id"):
            peer_ids.add(presence["peer_id"])
        if isinstance(conversation_map, dict):
            peer_ids.update(conversation_map.keys())
        if peer_ids:
            msg_paths = ["messages/" + firebase_store.pair_key(user_id, peer_id) for peer_id in peer_ids]
            all_pair_msgs = firebase_store.get_many(msg_paths, {})
            to_delete = []
            for path in msg_paths:
                for message in firebase_store.decode_pair_messages(all_pair_msgs.get(path) or {}):
                    if message.get("viewed_at") is not None:
                        to_delete.append(message)
            if to_delete:
                firebase_store.delete_message_records(to_delete)
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM presence WHERE user_id = ?", (user_id,))
        conn.execute(
            "UPDATE user_status SET typing_peer_id = NULL, typing_seen = NULL WHERE user_id = ?",
            (user_id,),
        )
        _delete_viewed_messages(
            conn,
            "sender_id = ? OR receiver_id = ?",
            (user_id, user_id),
        )
        _sweep(conn)


def touch_presence(user_id):
    """Keeps the chat 'open' while the user is busy with a call."""
    if firebase_store.enabled():
        presence = firebase_store.get("presence/" + user_id)
        if presence:
            firebase_store.set_value(
                "presence/" + user_id,
                {"peer_id": presence["peer_id"], "last_seen": time.time()},
            )
        return
    with get_conn() as conn:
        conn.execute("UPDATE presence SET last_seen = ? WHERE user_id = ?", (time.time(), user_id))


def update_user_status(user_id, peer_id=None, typing=False):
    """Refresh online status and, when requested, typing status for an open conversation."""
    now = time.time()
    if firebase_store.enabled():
        previous = firebase_store.get("user_status/" + user_id)
        online_since = (
            previous.get("online_since")
            if previous and previous.get("online_since")
            and previous.get("last_seen", 0) >= now - PRESENCE_TIMEOUT
            else now
        )
        if typing:
            presence = firebase_store.get("presence/" + user_id)
            if (
                not presence
                or presence.get("peer_id") != peer_id
                or presence.get("last_seen", 0) < now - PRESENCE_TIMEOUT
            ):
                return False
        firebase_store.set_value(
            "user_status/" + user_id,
            {
                "last_seen": now,
                "online_since": online_since,
                "typing_peer_id": peer_id if typing else None,
                "typing_seen": now if typing else None,
            },
        )
        return True
    with get_conn() as conn:
        previous = conn.execute(
            "SELECT last_seen, online_since FROM user_status WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        online_since = (
            previous["online_since"]
            if previous and previous["online_since"] and previous["last_seen"] >= now - PRESENCE_TIMEOUT
            else now
        )
        if typing:
            open_chat = conn.execute(
                "SELECT 1 FROM presence WHERE user_id = ? AND peer_id = ? AND last_seen >= ?",
                (user_id, peer_id, now - PRESENCE_TIMEOUT),
            ).fetchone()
            if open_chat is None:
                return False
        conn.execute(
            "INSERT INTO user_status (user_id, last_seen, online_since, typing_peer_id, typing_seen) VALUES (?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET last_seen = excluded.last_seen, "
            "online_since = excluded.online_since, "
            "typing_peer_id = excluded.typing_peer_id, typing_seen = excluded.typing_seen",
            (user_id, now, online_since, peer_id if typing else None, now if typing else None),
        )
    return True


def get_user_status(user_id, peer_id):
    """Return whether the peer is online and typing in this user's open conversation."""
    now = time.time()
    if firebase_store.enabled():
        row = firebase_store.get("user_status/" + peer_id)
        online = bool(row and row.get("last_seen", 0) >= now - PRESENCE_TIMEOUT)
        typing = bool(
            online and row.get("typing_peer_id") == user_id and row.get("typing_seen")
            and row["typing_seen"] >= now - TYPING_TIMEOUT
        )
        last_seen = (
            datetime.fromtimestamp(row["last_seen"], timezone.utc).isoformat(timespec="seconds")
            if row else None
        )
        online_since = (
            datetime.fromtimestamp(row["online_since"], timezone.utc).isoformat(timespec="seconds")
            if online and row.get("online_since") else None
        )
        return {
            "online": online,
            "online_since": online_since,
            "last_seen": last_seen,
            "typing": typing,
        }
    with get_conn() as conn:
        row = conn.execute(
            "SELECT last_seen, online_since, typing_peer_id, typing_seen FROM user_status WHERE user_id = ?",
            (peer_id,),
        ).fetchone()
    online = bool(row and row["last_seen"] >= now - PRESENCE_TIMEOUT)
    typing = bool(
        online and row["typing_peer_id"] == user_id and row["typing_seen"]
        and row["typing_seen"] >= now - TYPING_TIMEOUT
    )
    last_seen = (
        datetime.fromtimestamp(row["last_seen"], timezone.utc).isoformat(timespec="seconds")
        if row else None
    )
    online_since = (
        datetime.fromtimestamp(row["online_since"], timezone.utc).isoformat(timespec="seconds")
        if online and row and row["online_since"] else None
    )
    return {"online": online, "online_since": online_since, "last_seen": last_seen, "typing": typing}


def clear_user_status(user_id):
    if firebase_store.enabled():
        firebase_store.delete("user_status/" + user_id)
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM user_status WHERE user_id = ?", (user_id,))


def get_file(user_id, message_id):
    """(name, mime, bytes) of an attachment — decrypted, only for sender or receiver."""
    if firebase_store.enabled():
        row = firebase_store.get_message(message_id)
        if (
            row is None
            or row.get("kind") != "file"
            or user_id not in (row.get("sender_id"), row.get("receiver_id"))
        ):
            return None
        if user_id == row["receiver_id"] and row.get("viewed_at") is None:
            return None
        encrypted = firebase_store.get_message_file(message_id)
        return (
            row["file_name"],
            row["file_mime"],
            crypto.decrypt_bytes(encrypted, row["sender_id"], row["receiver_id"]),
        )
    with get_conn() as conn:
        row = conn.execute(
            "SELECT sender_id, receiver_id, viewed_at, file_name, file_mime, file_data "
            "FROM messages WHERE id = ? AND kind = 'file'",
            (message_id,),
        ).fetchone()
    if row is None or user_id not in (row["sender_id"], row["receiver_id"]):
        return None
    if user_id == row["receiver_id"] and row["viewed_at"] is None:
        return None
    decrypted = crypto.decrypt_bytes(bytes(row["file_data"]), row["sender_id"], row["receiver_id"])
    return row["file_name"], row["file_mime"], decrypted


# ---------------------------------------------------------------- chat list
def list_contacts(user_id, search="", deliver=False):
    """List existing conversations, or search usernames to start a new one."""
    search = (search or "").strip()
    if firebase_store.enabled():
        base = firebase_store.get_many(["conversations/" + user_id, "presence/" + user_id])
        conversation_map = base.get("conversations/" + user_id)
        conversation_map = conversation_map if isinstance(conversation_map, dict) else {}
        my_presence = base.get("presence/" + user_id)
        now = time.time()
        batch_updates = {}
        if isinstance(my_presence, dict) and my_presence.get("last_seen", 0) < now - PRESENCE_TIMEOUT:
            batch_updates["presence/" + user_id] = None
            my_presence = None

        if search:
            peer_ids = [
                peer_id for peer_id in firebase_store.search_users(search.casefold(), 50)
                if peer_id != user_id
            ]
        else:
            peer_ids = sorted(
                conversation_map,
                key=lambda peer_id: (
                    conversation_map[peer_id].get("last_activity", ""),
                    peer_id,
                ),
                reverse=True,
            )[:50]

        fetch_paths = []
        for peer_id in peer_ids:
            fetch_paths.append("users/" + peer_id)
            fetch_paths.append("user_status/" + peer_id)
            fetch_paths.append("messages/" + firebase_store.pair_key(user_id, peer_id))
            if peer_id in conversation_map:
                fetch_paths.append("presence/" + peer_id)
        if deliver and search:
            for peer_id in conversation_map:
                fetch_paths.append("messages/" + firebase_store.pair_key(user_id, peer_id))

        details = firebase_store.get_many(fetch_paths)
        to_delete = []
        delivered_pairs = set()

        if deliver and search:
            for peer_id in conversation_map:
                if peer_id in peer_ids:
                    continue
                pair_msgs = firebase_store.decode_pair_messages(
                    details.get("messages/" + firebase_store.pair_key(user_id, peer_id)) or {}
                )
                for message in pair_msgs:
                    if message.get("receiver_id") == user_id and message.get("status") == "sent":
                        batch_updates[
                            firebase_store.message_path(
                                message["sender_id"], message["receiver_id"], message["id"]
                            ) + "/status"
                        ] = "delivered"
                        delivered_pairs.add((message["sender_id"], message["receiver_id"]))

        result = []
        for peer_id in peer_ids:
            peer = details.get("users/" + peer_id)
            if not isinstance(peer, dict):
                continue
            conversation = conversation_map.get(peer_id)
            if not search and conversation is None:
                continue
            status = details.get("user_status/" + peer_id)
            status = status if isinstance(status, dict) else {}
            messages = firebase_store.decode_pair_messages(
                details.get("messages/" + firebase_store.pair_key(user_id, peer_id)) or {}
            )
            if conversation is not None:
                peer_presence = details.get("presence/" + peer_id)
                if isinstance(peer_presence, dict) and peer_presence.get("last_seen", 0) < now - PRESENCE_TIMEOUT:
                    batch_updates["presence/" + peer_id] = None
                    peer_presence = None
                either_open = (
                    (isinstance(my_presence, dict) and my_presence.get("peer_id") == peer_id)
                    or (isinstance(peer_presence, dict) and peer_presence.get("peer_id") == user_id)
                )
                if not either_open:
                    kept = []
                    for message in messages:
                        if message.get("viewed_at") is not None:
                            to_delete.append(message)
                        else:
                            kept.append(message)
                    messages = kept

            if deliver:
                for message in messages:
                    if message.get("receiver_id") == user_id and message.get("status") == "sent":
                        batch_updates[
                            firebase_store.message_path(
                                message["sender_id"], message["receiver_id"], message["id"]
                            ) + "/status"
                        ] = "delivered"
                        message["status"] = "delivered"
                        delivered_pairs.add((message["sender_id"], message["receiver_id"]))

            unread = sum(
                1 for message in messages
                if message["sender_id"] == peer_id
                and message["receiver_id"] == user_id
                and message.get("viewed_at") is None
            )
            latest = messages[-1] if messages else None
            preview = ""
            if latest and latest["kind"] == "text":
                decrypted = crypto.decrypt_text(
                    latest["body"], latest["sender_id"], latest["receiver_id"]
                )
                prefix = "You: " if latest["sender_id"] == user_id else ""
                preview = prefix + (decrypted[:40] + "…" if len(decrypted) > 40 else decrypted)
            elif latest and latest["kind"] == "file":
                preview = ("You: " if latest["sender_id"] == user_id else "") + "📎 File"
            elif latest and latest["kind"] == "sticker":
                preview = ("You: " if latest["sender_id"] == user_id else "") + "🎭 Sticker"
            last_seen = status.get("last_seen")
            result.append({
                "id": peer_id,
                "username": peer["username"],
                "display_name": peer.get("display_name"),
                "has_avatar": bool(peer.get("avatar_data")),
                "online": bool(last_seen and last_seen >= now - PRESENCE_TIMEOUT),
                "online_since": status.get("online_since"),
                "status_last_seen": last_seen,
                "is_contact": conversation is not None,
                "last_at": conversation.get("last_activity") if conversation else None,
                "unread": unread,
                "last_preview": preview,
            })

        if batch_updates:
            firebase_store.update_values(batch_updates)
        if to_delete:
            firebase_store.delete_message_records(to_delete)
        for sender_id, recipient_id in delivered_pairs:
            firebase_store.notify_conversation(sender_id, recipient_id)

        if search:
            result.sort(
                key=lambda contact: (
                    contact["last_at"] is None,
                    contact["last_at"] or "",
                    -contact["unread"],
                    contact["username"].casefold(),
                )
            )
        return result[:50]
    if search:
        like = "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        source = "FROM users u LEFT JOIN conversations c ON c.user_id = :me AND c.peer_id = u.id "
        where = "u.id != :me AND LOWER(u.username) LIKE LOWER(:q) ESCAPE '\\'"
        params = {"me": user_id, "q": like}
    else:
        source = "FROM conversations c JOIN users u ON u.id = c.peer_id "
        where = "c.user_id = :me"
        params = {"me": user_id}

    with get_conn() as conn:
        if deliver:
            conn.execute(
                "UPDATE messages SET status = 'delivered' WHERE receiver_id = ? AND status = 'sent'",
                (user_id,),
            )
        _sweep(conn)
        rows = conn.execute(
            "SELECT u.id, u.username, u.display_name, u.avatar_data IS NOT NULL AS has_avatar, "
            " COALESCE(s.last_seen >= :online_cutoff, FALSE) AS online, "
            "s.online_since, s.last_seen AS status_last_seen, "
            " c.peer_id IS NOT NULL AS is_contact, c.last_activity AS last_at, "
            " (SELECT COUNT(*) FROM messages m WHERE m.sender_id = u.id AND m.receiver_id = :me "
            "  AND m.viewed_at IS NULL) AS unread, "
            " (SELECT m2.body FROM messages m2 "
            "  WHERE (m2.sender_id = u.id AND m2.receiver_id = :me) "
            "     OR (m2.sender_id = :me AND m2.receiver_id = u.id) "
            "  ORDER BY m2.created_at DESC, m2.id DESC LIMIT 1) AS last_body, "
            " (SELECT m2.kind FROM messages m2 "
            "  WHERE (m2.sender_id = u.id AND m2.receiver_id = :me) "
            "     OR (m2.sender_id = :me AND m2.receiver_id = u.id) "
            "  ORDER BY m2.created_at DESC, m2.id DESC LIMIT 1) AS last_kind, "
            " (SELECT m2.sender_id FROM messages m2 "
            "  WHERE (m2.sender_id = u.id AND m2.receiver_id = :me) "
            "     OR (m2.sender_id = :me AND m2.receiver_id = u.id) "
            "  ORDER BY m2.created_at DESC, m2.id DESC LIMIT 1) AS last_sender "
            + source + "LEFT JOIN user_status s ON s.user_id = u.id WHERE " + where
            + " ORDER BY c.last_activity DESC NULLS LAST, unread DESC, LOWER(u.username) LIMIT 50",
            params | {"online_cutoff": time.time() - PRESENCE_TIMEOUT},
        ).fetchall()

    result = []
    for r in rows:
        c = dict(r)
        c["online"] = bool(c["online"])
        c["has_avatar"] = bool(c["has_avatar"])
        # Decrypt last message body if it's a text kind
        preview = ""
        if c["last_kind"] == "text" and c["last_body"]:
            mine = c["last_sender"] == user_id
            a, b = (user_id, c["id"]) if mine else (c["id"], user_id)
            decrypted = crypto.decrypt_text(c["last_body"], a, b)
            prefix = "You: " if mine else ""
            preview = prefix + (decrypted[:40] + "…" if len(decrypted) > 40 else decrypted)
        elif c["last_kind"] == "file":
            prefix = "You: " if c["last_sender"] == user_id else ""
            preview = prefix + "📎 File"
        elif c["last_kind"] == "sticker":
            prefix = "You: " if c["last_sender"] == user_id else ""
            preview = prefix + "🎭 Sticker"
        c["last_preview"] = preview
        result.append(c)
    return result


def mark_delivered(receiver_id):
    """Called while the receiver has the app open: 'sent' becomes 'delivered'."""
    if firebase_store.enabled():
        conversation_map = firebase_store.get("conversations/" + receiver_id, {})
        if not isinstance(conversation_map, dict) or not conversation_map:
            return
        msg_paths = [
            "messages/" + firebase_store.pair_key(receiver_id, peer_id)
            for peer_id in conversation_map
        ]
        all_pair_msgs = firebase_store.get_many(msg_paths, {})
        updates = {}
        changed_pairs = set()
        for path in msg_paths:
            for message in firebase_store.decode_pair_messages(all_pair_msgs.get(path) or {}):
                if message.get("receiver_id") == receiver_id and message.get("status") == "sent":
                    updates[
                        firebase_store.message_path(
                            message["sender_id"], message["receiver_id"], message["id"]
                        ) + "/status"
                    ] = "delivered"
                    changed_pairs.add((message["sender_id"], message["receiver_id"]))
        if updates:
            firebase_store.update_values(updates)
        for sender_id, recipient_id in changed_pairs:
            firebase_store.notify_conversation(sender_id, recipient_id)
        return
    with get_conn() as conn:
        conn.execute(
            "UPDATE messages SET status = 'delivered' WHERE receiver_id = ? AND status = 'sent'", (receiver_id,)
        )
        _sweep(conn)


def cleanup_stale_presence():
    """Remove presence rows that timed out and delete any now-eligible messages.

    Called at app startup so that messages left behind when users closed the
    browser (without pressing Log out / Back) are cleaned up on the next visit.
    """
    if firebase_store.enabled():
        return
    with get_conn() as conn:
        _sweep(conn)


def get_read_receipt(sender_id, receiver_id):
    """(how many of my messages were read and already deleted, time of the last one)."""
    if firebase_store.enabled():
        cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
        receipts = firebase_store.get(f"read_receipts/{sender_id}/{receiver_id}", {})
        valid = []
        if isinstance(receipts, dict):
            for receipt_id, read_at in receipts.items():
                if read_at < cutoff:
                    firebase_store.delete(
                        f"read_receipts/{sender_id}/{receiver_id}/{receipt_id}"
                    )
                else:
                    valid.append(read_at)
        return len(valid), max(valid) if valid else None
    with get_conn() as conn:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
        conn.execute("DELETE FROM read_receipts WHERE read_at < ?", (cutoff,))
        row = conn.execute(
            "SELECT COUNT(*) AS n, MAX(read_at) AS last FROM read_receipts WHERE sender_id = ? AND receiver_id = ?",
            (sender_id, receiver_id),
        ).fetchone()
    return row["n"], row["last"]


# ---------------------------------------------------------------- reactions
def set_reaction(user_id, message_id, emoji):
    """Add / change a reaction, or remove it when emoji is None. Both people can react to any message."""
    if emoji is not None and (not isinstance(emoji, str) or emoji not in ALLOWED_REACTIONS):
        return False
    if firebase_store.enabled():
        message = firebase_store.get_message(message_id)
        if message is None or user_id not in (
            message.get("sender_id"), message.get("receiver_id")
        ):
            return False
        path = f"reactions/{message_id}/{user_id}"
        if emoji is None:
            firebase_store.delete(path)
        else:
            firebase_store.set_value(path, emoji)
        firebase_store.notify_conversation(message["sender_id"], message["receiver_id"])
        return True
    with get_conn() as conn:
        msg = conn.execute(
            "SELECT sender_id, receiver_id FROM messages WHERE id = ?", (message_id,)
        ).fetchone()
        if msg is None or user_id not in (msg["sender_id"], msg["receiver_id"]):
            return False  # message gone, or this user is not part of the conversation
        if emoji is None:
            conn.execute("DELETE FROM reactions WHERE message_id = ? AND user_id = ?", (message_id, user_id))
        else:
            conn.execute(
                "INSERT INTO reactions (message_id, user_id, emoji) VALUES (?,?,?) "
                "ON CONFLICT(message_id, user_id) DO UPDATE SET emoji = excluded.emoji",
                (message_id, user_id, emoji),
            )
    return True


def get_reactions(message_ids):
    """{message_id: {'counts': {emoji: n}, 'by_user': {user_id: emoji}}}"""
    result = {}
    if not message_ids:
        return result
    if firebase_store.enabled():
        reaction_map = firebase_store.get_many(
            ["reactions/" + message_id for message_id in message_ids], {}
        )
        for message_id in message_ids:
            reactions = reaction_map.get("reactions/" + message_id)
            if not isinstance(reactions, dict):
                continue
            entry = {"counts": {}, "by_user": {}}
            for user_id, glyph in reactions.items():
                entry["counts"][glyph] = entry["counts"].get(glyph, 0) + 1
                entry["by_user"][user_id] = glyph
            result[message_id] = entry
        return result
    marks = ",".join("?" * len(message_ids))
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT message_id, user_id, emoji FROM reactions WHERE message_id IN ({marks})",
            tuple(message_ids),
        ).fetchall()
    for r in rows:
        entry = result.setdefault(r["message_id"], {"counts": {}, "by_user": {}})
        entry["counts"][r["emoji"]] = entry["counts"].get(r["emoji"], 0) + 1
        entry["by_user"][r["user_id"]] = r["emoji"]
    return result
