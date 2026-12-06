"""Firebase Realtime Database access and JSON-safe value helpers."""

import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading

DATA_CHUNK_BYTES = 3 * 1024 * 1024

_APP = None
_APP_LOCK = threading.Lock()


def enabled():
    return bool(os.environ.get("FIREBASE_DATABASE_URL"))


def assert_configured():
    if not os.environ.get("VERCEL"):
        return
    required = (
        "FIREBASE_DATABASE_URL",
        "FIREBASE_PROJECT_ID",
        "FIREBASE_SERVICE_ACCOUNT_JSON",
        "FIREBASE_WEB_API_KEY",
        "FIREBASE_APP_ID",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError("Set the Firebase production settings: " + ", ".join(missing))


def init():
    """Initialize the Admin SDK once, failing explicitly on invalid credentials."""
    global _APP
    if not enabled():
        return

    import firebase_admin
    from firebase_admin import credentials

    with _APP_LOCK:
        if _APP is not None:
            return
        existing = firebase_admin._apps.get("[DEFAULT]")
        if existing is not None:
            _APP = existing
            return

        service_account_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
        if not service_account_json:
            if os.environ.get("VERCEL"):
                assert_configured()
            raise RuntimeError("Set FIREBASE_SERVICE_ACCOUNT_JSON for Firebase Admin access.")
        try:
            service_account = json.loads(service_account_json)
        except json.JSONDecodeError as exc:
            raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON must contain valid JSON.") from exc

        project_id = os.environ.get("FIREBASE_PROJECT_ID") or service_account.get("project_id")
        if not project_id:
            raise RuntimeError("Set FIREBASE_PROJECT_ID or include project_id in the service account.")
        credential = credentials.Certificate(service_account)
        _APP = firebase_admin.initialize_app(
            credential,
            {
                "databaseURL": os.environ["FIREBASE_DATABASE_URL"],
                "projectId": project_id,
            },
        )


def web_config():
    """Return the public Firebase client configuration, never Admin credentials."""
    if not enabled():
        return None
    init()
    project_id = os.environ.get("FIREBASE_PROJECT_ID") or _APP.project_id
    missing = [
        name for name in ("FIREBASE_WEB_API_KEY", "FIREBASE_APP_ID")
        if not os.environ.get(name)
    ]
    if missing:
        raise RuntimeError("Set the Firebase web settings: " + ", ".join(missing))
    return {
        "apiKey": os.environ["FIREBASE_WEB_API_KEY"],
        "authDomain": os.environ.get("FIREBASE_AUTH_DOMAIN", project_id + ".firebaseapp.com"),
        "databaseURL": os.environ["FIREBASE_DATABASE_URL"],
        "projectId": project_id,
        "appId": os.environ["FIREBASE_APP_ID"],
    }


def create_custom_token(user_id):
    if not enabled():
        raise RuntimeError("Firebase is not configured.")
    init()
    from firebase_admin import auth

    token = auth.create_custom_token(user_id, app=_APP)
    return token.decode("utf-8") if isinstance(token, bytes) else token


def _reference(path=""):
    if not enabled():
        raise RuntimeError("Firebase is not configured.")
    init()
    from firebase_admin import db

    normalized = "/" + path.strip("/") if path else "/"
    return db.reference(normalized, app=_APP)


def get(path, default=None):
    value = _reference(path).get()
    return default if value is None else value


def get_many(paths, default=None):
    """Fetch multiple Firebase paths concurrently, returning a {path: value} mapping."""
    unique_paths = list(dict.fromkeys(paths))
    if not unique_paths:
        return {}
    if len(unique_paths) == 1:
        path = unique_paths[0]
        return {path: get(path, default)}
    with ThreadPoolExecutor(max_workers=min(8, len(unique_paths))) as executor:
        futures = {path: executor.submit(get, path, default) for path in unique_paths}
        return {path: future.result() for path, future in futures.items()}


def set_value(path, value):
    _reference(path).set(value)


def update_values(values):
    if values:
        _reference().update({key.strip("/"): value for key, value in values.items()})


def delete(path):
    _reference(path).delete()


def transaction(path, update_function):
    return _reference(path).transaction(update_function)


def reserve_username(username, user_id):
    def claim(current):
        return user_id if current is None else current

    return transaction("username_index/" + username, claim) == user_id


def usernames_starting_with(prefix, limit=50):
    ref = _reference("username_index").order_by_key().start_at(prefix).end_at(prefix + "\uf8ff")
    values = ref.limit_to_first(limit).get()
    return values if isinstance(values, dict) else {}


def search_users(term, limit=50):
    values = get("username_search/" + term, {})
    if not isinstance(values, dict):
        return []
    return list(values.keys())[:limit]


def encode_blob(value):
    return base64.b64encode(bytes(value)).decode("ascii")


def decode_blob(value):
    if not value:
        return b""
    if not isinstance(value, str):
        raise ValueError("Stored Firebase binary data is not valid base64 text.")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Stored Firebase binary data is corrupt.") from exc


def split_blob(value, chunk_size):
    data = bytes(value)
    return [
        encode_blob(data[offset:offset + chunk_size])
        for offset in range(0, len(data), chunk_size)
    ]


def join_blob_chunks(chunks):
    if not isinstance(chunks, dict):
        return b""
    try:
        ordered = sorted(chunks.items(), key=lambda item: int(item[0]))
    except (TypeError, ValueError) as exc:
        raise ValueError("Stored Firebase chunk indexes are invalid.") from exc
    return b"".join(decode_blob(value) for _, value in ordered)


def pair_key(user_a, user_b):
    first, second = sorted((user_a, user_b))
    return first + "|" + second


def notify_conversation(user_a, user_b):
    """Publish non-sensitive change versions for read-only per-user listeners."""
    import time
    import uuid

    version = str(time.time_ns()) + "-" + uuid.uuid4().hex
    update_values({
        f"events/{user_a}/{user_b}/version": version,
        f"events/{user_b}/{user_a}/version": version,
    })


def update_conversation_activity(user_a, user_b, activity):
    for owner_id, peer_id in ((user_a, user_b), (user_b, user_a)):
        path = f"conversations/{owner_id}/{peer_id}"

        def update_record(current):
            current = current or {}
            return {
                **current,
                "created_at": current.get("created_at", activity),
                "last_activity": activity,
            }

        transaction(path, update_record)


def ensure_conversation(user_a, user_b, timestamp):
    for owner_id, peer_id in ((user_a, user_b), (user_b, user_a)):
        path = f"conversations/{owner_id}/{peer_id}"

        def create_record(current):
            return current or {"created_at": timestamp, "last_activity": timestamp}

        transaction(path, create_record)


def message_path(user_a, user_b, message_id):
    return f"messages/{pair_key(user_a, user_b)}/{message_id}"


def get_message(message_id):
    conversation_id = get("message_index/" + message_id)
    if not conversation_id:
        return None
    return get(f"messages/{conversation_id}/{message_id}")


def decode_pair_messages(messages):
    if not isinstance(messages, dict):
        return []
    result = []
    for message_id, message in messages.items():
        if not isinstance(message, dict) or message.get("status") == "pending":
            continue
        row = dict(message)
        row["id"] = message_id
        if row.get("kind") in ("text", "file"):
            row["body"] = decode_blob(row.get("body"))
        result.append(row)
    return sorted(result, key=lambda row: (row.get("created_at", ""), row["id"]))


def get_pair_messages(user_a, user_b):
    return decode_pair_messages(get("messages/" + pair_key(user_a, user_b), {}))


def insert_message(row):
    """Persist a message and indexes; return an existing idempotent insert as success."""
    sender_id = row["sender_id"]
    receiver_id = row["receiver_id"]
    message_id = row["id"]
    client_message_id = row.get("client_message_id")
    client_index = (
        f"client_message_index/{sender_id}/{client_message_id}"
        if client_message_id else None
    )
    if client_index:
        existing_id = get(client_index)
        if existing_id:
            existing = get_message(existing_id)
            if existing and existing.get("receiver_id") == receiver_id:
                return True, ""
            return False, "This message ID was already used."
        reserved_id = transaction(
            client_index,
            lambda current: message_id if current is None else current,
        )
        if reserved_id != message_id:
            existing = get_message(reserved_id)
            if existing and existing.get("receiver_id") == receiver_id:
                return True, ""
            return False, "This message ID was already used."

    record = dict(row)
    file_data = record.pop("file_data", None)
    if isinstance(record.get("body"), (bytes, bytearray, memoryview)):
        record["body"] = encode_blob(record["body"])
    if file_data:
        chunks = split_blob(file_data, DATA_CHUNK_BYTES)
        record["file_chunk_count"] = len(chunks)
        record["status"] = "pending"
    else:
        chunks = []
    path = message_path(sender_id, receiver_id, message_id)
    set_value(path, record)
    if chunks:
        for index, chunk in enumerate(chunks):
            set_value(f"message_files/{message_id}/{index}", chunk)
        set_value(path + "/status", "sent")

    update_values({
        f"message_index/{message_id}": pair_key(sender_id, receiver_id),
        f"user_messages/{sender_id}/{message_id}": True,
        f"user_messages/{receiver_id}/{message_id}": True,
    })
    update_conversation_activity(sender_id, receiver_id, record["created_at"])
    notify_conversation(sender_id, receiver_id)
    return True, ""


def update_message_record(user_a, user_b, message_id, values):
    update_values({
        f"{message_path(user_a, user_b, message_id)}/{key}": (
            encode_blob(value) if isinstance(value, (bytes, bytearray, memoryview)) else value
        )
        for key, value in values.items()
    })
    notify_conversation(user_a, user_b)


def _delete_message_updates(message):
    message_id = message["id"]
    sender_id = message["sender_id"]
    receiver_id = message["receiver_id"]
    updates = {
        message_path(sender_id, receiver_id, message_id): None,
        "message_index/" + message_id: None,
        f"user_messages/{sender_id}/{message_id}": None,
        f"user_messages/{receiver_id}/{message_id}": None,
        "message_files/" + message_id: None,
        "reactions/" + message_id: None,
    }
    client_message_id = message.get("client_message_id")
    if client_message_id:
        updates[f"client_message_index/{sender_id}/{client_message_id}"] = None
    return updates


def delete_message_records(messages):
    """Batch-delete multiple Firebase message records and notify affected conversations."""
    if not messages:
        return
    updates = {}
    pairs = set()
    for message in messages:
        updates.update(_delete_message_updates(message))
        pairs.add((message["sender_id"], message["receiver_id"]))
    update_values(updates)
    for sender_id, receiver_id in pairs:
        notify_conversation(sender_id, receiver_id)


def delete_message_record(message):
    delete_message_records([message])


def get_message_file(message_id):
    return join_blob_chunks(get("message_files/" + message_id, {}))
