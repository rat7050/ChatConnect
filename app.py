"""ChatConnect web application. Run with: python app.py"""
import hashlib
import hmac
import io
import os

# Vercel deployments require persistent database and encryption-key settings.
if os.environ.get("VERCEL"):
    if not os.environ.get("FIREBASE_DATABASE_URL") and not os.environ.get("DATABASE_URL"):
        raise RuntimeError(
            "Set FIREBASE_DATABASE_URL (Firebase) or DATABASE_URL (PostgreSQL) before deploying to Vercel."
        )
    if not os.environ.get("CHATCONNECT_ENCRYPTION_KEY"):
        raise RuntimeError("Set CHATCONNECT_ENCRYPTION_KEY before deploying to Vercel.")

from flask import Flask, jsonify, render_template, request, send_file

import crypto
import database as db
import firebase_store
import messaging
import calling

app = Flask(__name__, template_folder="templates", static_folder="public/static")
app.config["MAX_CONTENT_LENGTH"] = messaging.UPLOAD_CHUNK_BYTES + 512 * 1024
SESSION_COOKIE = "chatconnect_session"
CSRF_HEADER = "X-CSRF-Token"
STICKERS = [{"id": key, "emoji": value[0], "label": value[1]}
            for key, value in messaging.STICKERS.items()]
QUICK_EMOJI = ["😀", "😂", "🥹", "😊", "😍", "😘", "🤔", "😭", "👍", "🙏", "🔥", "❤️"]
CHAT_THEME_IDS = frozenset({
    "classic", "love", "rose", "forest", "meadow", "ocean", "sunset", "aurora", "paper",
})

db.init_db()
if os.environ.get("VERCEL"):
    crypto.master_key()
messaging.cleanup_stale_presence()


def _session_token():
    return request.cookies.get(SESSION_COOKIE, "")


def _current_user():
    return db.get_session_user(_session_token())


def _csrf_for(token):
    return hmac.new(token.encode(), b"chatconnect-csrf-v1", hashlib.sha256).hexdigest()


def _json_error(message, status=400):
    return jsonify({"error": message}), status


@app.errorhandler(413)
def request_too_large(_error):
    return _json_error(
        f"Files must be {messaging.MAX_FILE_MB} MB or smaller on this server.", 413
    )


def _session_description(value, kind):
    return (
        isinstance(value, dict)
        and set(value) == {"type", "sdp"}
        and value.get("type") == kind
        and isinstance(value.get("sdp"), str)
        and 0 < len(value["sdp"]) <= 128 * 1024
    )


def _call_payload(call, user_id):
    is_caller = call["caller_id"] == user_id
    peer_id = call["callee_id"] if is_caller else call["caller_id"]
    peer = db.get_user(peer_id)
    return {
        "id": call["id"],
        "caller_id": call["caller_id"],
        "callee_id": call["callee_id"],
        "peer_id": peer_id,
        "peer_name": (peer.get("display_name") or peer["username"]) if peer else "Unknown",
        "kind": call["kind"],
        "status": call["status"],
        "offer": call["offer"],
        "answer": call["answer"],
        "remote_candidates": call["callee_candidates"] if is_caller else call["caller_candidates"],
    }


@app.before_request
def enforce_csrf():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    if request.path in ("/api/login", "/api/register"):
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            return _json_error("Request origin was not accepted.", 403)
        return None
    token = _session_token()
    if not token:
        return _json_error("Please log in again.", 401)
    expected = _csrf_for(token)
    supplied = request.headers.get(CSRF_HEADER, "")
    if not hmac.compare_digest(expected, supplied):
        return _json_error("Your session expired. Refresh the page and try again.", 403)
    return None


@app.get("/")
def home():
    user = _current_user()
    return render_template(
        "index.html",
        user=user,
        app_asset_version=os.environ.get("VERCEL_GIT_COMMIT_SHA") or str(os.path.getmtime(__file__)),
        rtc_configuration=calling.get_rtc_configuration() if user else None,
        csrf=_csrf_for(_session_token()) if user else "",
        firebase_config=firebase_store.web_config() if user else None,
        stickers=STICKERS,
        quick_emoji=QUICK_EMOJI,
        messaging_max_file_bytes=messaging.MAX_FILE_BYTES,
    )


@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or request.form
    user = db.authenticate(data.get("username"), data.get("password"))
    if user is None:
        return _json_error("That username and password don't match.", 401)
    token = db.create_session(user["id"])
    response = jsonify({"ok": True})
    response.set_cookie(
        SESSION_COOKIE, token, max_age=db.SESSION_HOURS * 60 * 60,
        httponly=True, secure=request.is_secure, samesite="Lax", path="/",
    )
    return response


@app.get("/api/firebase-token")
def firebase_token():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if not firebase_store.enabled():
        return _json_error("Firebase realtime updates are not configured.", 503)
    return jsonify({"token": firebase_store.create_custom_token(user["id"])})


@app.post("/api/register")
def register():
    data = request.get_json(silent=True) or request.form
    name = (data.get("name") or "").strip()
    if not name:
        return _json_error("Please enter your name.")
    if data.get("password") != data.get("password_again"):
        return _json_error("Passwords don't match.")
    ok, message = db.create_user(data.get("username"), data.get("password"), display_name=name)
    if not ok:
        return _json_error(message)
    return jsonify({"ok": True, "message": "Account created. You can log in now."}), 201


@app.post("/api/logout")
def logout():
    user = _current_user()
    if user:
        messaging.leave_all_chats(user["id"])
        messaging.clear_user_status(user["id"])
        calling.end_all_calls(user["id"])
        db.delete_session(_session_token())
    response = jsonify({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="Lax")
    return response


@app.get("/api/calls/current")
def current_call():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    call = calling.get_active_call(user["id"])
    return jsonify({"call": _call_payload(call, user["id"]) if call else None})


@app.get("/api/calls/<call_id>")
def get_call(call_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    call = calling.get_call(call_id, user["id"])
    if call is None:
        return _json_error("This call is no longer available.", 404)
    return jsonify({"call": _call_payload(call, user["id"])})


@app.post("/api/calls")
def start_call():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True) or {}
    peer_id = data.get("peer_id")
    kind = data.get("kind")
    offer = data.get("offer")
    if not isinstance(peer_id, str) or not peer_id or kind not in ("audio", "video"):
        return _json_error("Choose a valid person and call type.")
    if not _session_description(offer, "offer"):
        return _json_error("The browser could not prepare the call.")
    ok, error, call_id = calling.start_call(user["id"], peer_id, kind, offer)
    if not ok:
        return _json_error(error, 409 if "already in a call" in error else 400)
    return jsonify({"call_id": call_id})


@app.post("/api/calls/<call_id>/answer")
def answer_call(call_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True) or {}
    answer = data.get("answer")
    if not _session_description(answer, "answer"):
        return _json_error("The browser could not prepare the call answer.")
    if not calling.accept_call(call_id, user["id"], answer):
        return _json_error("This call is no longer ringing.", 409)
    return jsonify({"ok": True})


@app.post("/api/calls/<call_id>/candidate")
def add_call_candidate(call_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    candidate = (request.get_json(silent=True) or {}).get("candidate")
    if (
        not isinstance(candidate, dict)
        or not set(candidate).issubset({"candidate", "sdpMid", "sdpMLineIndex", "usernameFragment"})
        or not isinstance(candidate.get("candidate"), str)
        or len(candidate["candidate"]) > 4096
        or (candidate.get("sdpMid") is not None and not isinstance(candidate.get("sdpMid"), str))
        or (candidate.get("sdpMLineIndex") is not None and not isinstance(candidate.get("sdpMLineIndex"), int))
        or (candidate.get("usernameFragment") is not None
            and not isinstance(candidate.get("usernameFragment"), str))
    ):
        return _json_error("Invalid network candidate.")
    if not calling.add_candidate(call_id, user["id"], candidate):
        return _json_error("This call is no longer available.", 404)
    return jsonify({"ok": True})


@app.post("/api/calls/<call_id>/reject")
def reject_call(call_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if not calling.reject_call(call_id, user["id"]):
        return _json_error("This call is no longer ringing.", 409)
    return jsonify({"ok": True})


@app.post("/api/calls/<call_id>/end")
def end_call(call_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if not calling.end_call(call_id, user["id"]):
        return _json_error("This call has already ended.", 409)
    return jsonify({"ok": True})


@app.post("/api/calls/<call_id>/heartbeat")
def call_heartbeat(call_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    call = calling.get_call(call_id, user["id"])
    if call is None or call["status"] != "active":
        return _json_error("This call is no longer active.", 409)
    calling.heartbeat(call_id, user["id"])
    return jsonify({"ok": True})


@app.post("/api/presence")
def update_presence():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_error("Invalid presence update.")
    peer_id = data.get("peer_id")
    typing = data.get("typing", False)
    if (
        not set(data).issubset({"peer_id", "typing"})
        or (peer_id is not None and (not isinstance(peer_id, str) or not peer_id))
        or not isinstance(typing, bool)
        or (typing and not peer_id)
    ):
        return _json_error("Invalid presence update.")
    if not messaging.update_user_status(user["id"], peer_id, typing):
        return _json_error("Open this conversation before sending typing status.", 409)
    return jsonify({"ok": True})


@app.get("/api/presence/<peer_id>")
def get_presence(peer_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if peer_id == user["id"] or db.get_user(peer_id) is None:
        return _json_error("That user does not exist.", 404)
    return jsonify(messaging.get_user_status(user["id"], peer_id))


@app.get("/api/contacts")
def contacts():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    messaging.mark_delivered(user["id"])
    fields = (
        "id", "username", "display_name", "has_avatar", "online", "online_since", "status_last_seen", "is_contact",
        "last_at", "unread", "last_preview",
    )
    results = messaging.list_contacts(user["id"], request.args.get("q", ""))
    return jsonify([{key: contact[key] for key in fields} for contact in results])


@app.route("/api/conversations/<peer_id>/theme", methods=["GET", "PUT"])
def conversation_theme(peer_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if peer_id == user["id"]:
        return _json_error("You cannot set a theme for a conversation with yourself.")
    if db.get_user(peer_id) is None:
        return _json_error("That user does not exist.", 404)

    if request.method == "GET":
        return jsonify({"theme_id": db.get_conversation_theme(user["id"], peer_id)})

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _json_error("Choose a valid chat theme.")
    theme_id = data.get("theme_id")
    if not isinstance(theme_id, str) or theme_id not in CHAT_THEME_IDS:
        return _json_error("Choose a valid chat theme.")
    db.set_conversation_theme(user["id"], peer_id, theme_id)
    return jsonify({"ok": True, "theme_id": theme_id})


@app.post("/api/conversations/<peer_id>/open")
def open_conversation(peer_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if peer_id == user["id"]:
        return _json_error("You cannot open a conversation with yourself.")
    messages = messaging.open_conversation(user["id"], peer_id)
    if not messages and db.get_user(peer_id) is None:
        return _json_error("That user does not exist.", 404)
    reactions = messaging.get_reactions([message["id"] for message in messages])
    fields = (
        "id", "sender_id", "receiver_id", "kind", "body", "created_at", "edited_at", "can_edit", "status", "viewed_at",
        "file_name", "file_mime", "file_size", "reply_to_id", "reply_sender_id", "reply_preview",
    )
    for message in messages:
        message["reactions"] = reactions.get(message["id"], {"counts": {}, "by_user": {}})
    return jsonify({"messages": [{key: message.get(key) for key in fields} | {
        "reactions": message["reactions"],
    } for message in messages], "peer_status": messaging.get_user_status(user["id"], peer_id)})


@app.post("/api/conversations/<peer_id>/leave")
def leave_conversation(peer_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    messaging.leave_chat(user["id"], peer_id)
    return jsonify({"ok": True})


@app.post("/api/conversations/<peer_id>/messages")
def send_message(peer_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True) or request.form
    sticker_id = data.get("sticker_id")
    reply_to_id = data.get("reply_to_id") or None
    if sticker_id:
        ok, error = messaging.send_sticker(user["id"], peer_id, sticker_id, reply_to_id=reply_to_id)
        if not ok:
            return _json_error(error)
        return jsonify({"sent": 1, "errors": []})
    text = data.get("text", "")
    sent = 0
    text_sent = False
    errors = []
    if text.strip():
        ok, error = messaging.send_message(
            user["id"], peer_id, text, reply_to_id=reply_to_id,
            client_message_id=data.get("client_message_id") or None,
        )
        if ok:
            sent += 1
            text_sent = True
        else:
            errors.append(error)
    failed_file_indexes = []
    for file_index, upload in enumerate(request.files.getlist("files")):
        if not upload.filename:
            continue
        payload = upload.read(messaging.MAX_FILE_BYTES + 1)
        ok, error = messaging.send_file(
            user["id"], peer_id, upload.filename, upload.mimetype, payload, reply_to_id=reply_to_id
        )
        if ok:
            sent += 1
        else:
            errors.append(f"{upload.filename}: {error}")
            failed_file_indexes.append(file_index)
    if not sent and not errors:
        return _json_error("Write a message or attach a file.")
    return jsonify({
        "sent": sent,
        "errors": errors,
        "text_sent": text_sent,
        "failed_file_indexes": failed_file_indexes,
    }), (400 if not sent else 200)


@app.post("/api/conversations/<peer_id>/uploads")
def start_file_upload(peer_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or not set(data).issubset({"name", "mime", "size", "reply_to_id"})
        or not isinstance(data.get("name"), str)
        or not isinstance(data.get("mime"), str)
        or not isinstance(data.get("size"), int)
        or (data.get("reply_to_id") is not None and not isinstance(data.get("reply_to_id"), str))
    ):
        return _json_error("Invalid file upload.")
    ok, error, upload_id = messaging.create_file_upload(
        user["id"], peer_id, data["name"], data["mime"], data["size"],
        reply_to_id=data.get("reply_to_id"),
    )
    if not ok:
        return _json_error(error)
    return jsonify({"upload_id": upload_id, "chunk_size": messaging.UPLOAD_CHUNK_BYTES}), 201


@app.put("/api/uploads/<upload_id>/<int:chunk_index>")
def put_file_upload_chunk(upload_id, chunk_index):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    ok, error = messaging.store_file_upload_chunk(
        user["id"], upload_id, chunk_index, request.get_data(cache=False)
    )
    if not ok:
        return _json_error(error)
    return jsonify({"ok": True})


@app.post("/api/uploads/<upload_id>/complete")
def finish_file_upload(upload_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    ok, error = messaging.complete_file_upload(user["id"], upload_id)
    if not ok:
        return _json_error(error)
    return jsonify({"ok": True})


@app.delete("/api/uploads/<upload_id>")
def cancel_file_upload(upload_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    messaging.cancel_file_upload(user["id"], upload_id)
    return jsonify({"ok": True})


@app.get("/api/files/<message_id>")
def get_file(message_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    item = messaging.get_file(user["id"], message_id)
    if item is None:
        return _json_error("This file is no longer available.", 404)
    name, mime, payload = item
    inline_mimes = {
        "image/jpeg", "image/png", "image/webp", "image/gif",
        "audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "audio/webm",
        "video/mp4", "video/ogg", "video/webm",
    }
    inline = request.args.get("download") != "1" and mime in inline_mimes
    return send_file(
        io.BytesIO(payload), mimetype=mime,
        as_attachment=not inline, download_name=name,
    )


@app.get("/api/stories")
def get_stories():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    return jsonify(messaging.list_stories(user["id"]))


@app.put("/api/stories/<story_id>/like")
def set_story_like(story_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"liked"} or not isinstance(data["liked"], bool):
        return _json_error("Invalid story like.")
    result, error = messaging.set_story_like(user["id"], story_id, data["liked"])
    if result is None:
        return _json_error(error, 404 if "no longer available" in error else 400)
    return jsonify(result)


@app.post("/api/stories/<story_id>/reply")
def reply_to_story(story_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True)
    if data is None:
        data = request.form
    if not hasattr(data, "get"):
        return _json_error("Invalid story reply.")
    text = data.get("text", "")
    client_message_id = data.get("client_message_id") or None
    ok, error = messaging.reply_to_story(
        user["id"], story_id, text, client_message_id=client_message_id,
    )
    if not ok:
        return _json_error(error, 404 if "no longer available" in error else 400)
    return jsonify({"sent": 1, "errors": []})


@app.post("/api/stories/uploads")
def start_story_upload():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or set(data) != {"name", "mime", "size"}
        or not isinstance(data.get("name"), str)
        or not isinstance(data.get("mime"), str)
        or not isinstance(data.get("size"), int)
        or isinstance(data.get("size"), bool)
    ):
        return _json_error("Invalid story upload.")
    ok, error, upload_id = messaging.create_story_upload(
        user["id"], data["name"], data["mime"], data["size"],
    )
    if not ok:
        return _json_error(error)
    return jsonify({"upload_id": upload_id, "chunk_size": messaging.UPLOAD_CHUNK_BYTES}), 201


@app.put("/api/stories/uploads/<upload_id>/<int:chunk_index>")
def put_story_upload_chunk(upload_id, chunk_index):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    ok, error = messaging.store_story_upload_chunk(
        user["id"], upload_id, chunk_index, request.get_data(cache=False),
    )
    if not ok:
        return _json_error(error)
    return jsonify({"ok": True})


@app.post("/api/stories/uploads/<upload_id>/complete")
def finish_story_upload(upload_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    ok, error = messaging.complete_story_upload(user["id"], upload_id)
    if not ok:
        return _json_error(error)
    return jsonify({"ok": True})


@app.delete("/api/stories/uploads/<upload_id>")
def cancel_story_upload(upload_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    messaging.cancel_story_upload(user["id"], upload_id)
    return jsonify({"ok": True})


@app.get("/api/stories/<story_id>/media")
def get_story_media(story_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    item = messaging.get_story_media(user["id"], story_id)
    if item is None:
        return _json_error("This story is no longer available.", 404)
    name, mime, payload = item
    response = send_file(
        io.BytesIO(payload), mimetype=mime, as_attachment=False, download_name=name,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.delete("/api/stories/<story_id>")
def remove_story(story_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if not messaging.delete_story(user["id"], story_id):
        return _json_error("This story is no longer available.", 404)
    return jsonify({"ok": True})


@app.get("/api/cron/cleanup-stories")
def cleanup_expired_stories():
    cron_secret = os.environ.get("CRON_SECRET")
    if cron_secret and not hmac.compare_digest(
        request.headers.get("Authorization", ""),
        f"Bearer {cron_secret}",
    ):
        return _json_error("Unauthorized.", 401)
    return jsonify(messaging.cleanup_stories())


@app.post("/api/messages/<message_id>/reaction")
def set_reaction(message_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True) or {}
    emoji = data.get("emoji")
    if emoji is not None and (not isinstance(emoji, str) or emoji not in messaging.ALLOWED_REACTIONS):
        return _json_error("Choose a supported emoji.")
    if not messaging.set_reaction(user["id"], message_id, emoji):
        return _json_error("This message is no longer available.", 404)
    return jsonify({"ok": True})


@app.delete("/api/messages/<message_id>")
def delete_message(message_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    if not messaging.delete_message(user["id"], message_id):
        return _json_error("You can only delete your own messages.", 404)
    return jsonify({"ok": True})


@app.put("/api/messages/<message_id>")
def edit_message(message_id):
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"text"} or not isinstance(data.get("text"), str):
        return _json_error("Provide a valid message text.")
    ok, error = messaging.edit_message(user["id"], message_id, data["text"])
    if not ok:
        return _json_error(error, 403 if error.startswith("You can only") else 400)
    return jsonify({"ok": True})


@app.get("/api/avatar/<user_id>")
def get_avatar(user_id):
    if _current_user() is None:
        return _json_error("Please log in again.", 401)
    profile = db.get_profile(user_id)
    if profile is None or not profile.get("avatar_data"):
        return "", 404
    data = bytes(profile["avatar_data"])
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        mime = "image/jpeg"
    return send_file(io.BytesIO(data), mimetype=mime)


@app.post("/api/profile")
def update_profile():
    user = _current_user()
    if user is None:
        return _json_error("Please log in again.", 401)
    name = request.form.get("name")
    if name is not None:
        name = name.strip()
        if not name:
            return _json_error("Name is required.")
        if len(name) > 60:
            return _json_error("Name must be 60 characters or fewer.")
    remove_avatar = request.form.get("remove_avatar")
    if remove_avatar not in (None, "true"):
        return _json_error("Invalid profile photo action.")
    remove_avatar = remove_avatar == "true"
    avatar = request.files.get("avatar")
    avatar_data = None
    if avatar and avatar.filename:
        if remove_avatar:
            return _json_error("Choose a photo or remove the current photo, not both.")
        if avatar.mimetype not in ("image/jpeg", "image/png", "image/webp"):
            return _json_error("Choose a JPG, PNG, or WebP image.")
        avatar_data = avatar.read(5 * 1024 * 1024 + 1)
        if len(avatar_data) > 5 * 1024 * 1024:
            return _json_error("Profile photos must be 5 MB or smaller.")
    if name is not None or avatar_data is not None or remove_avatar:
        db.update_profile(
            user["id"], display_name=name, avatar_data=avatar_data,
            remove_avatar=remove_avatar,
        )
    theme = request.form.get("theme")
    if theme:
        if theme not in ("light", "dark"):
            return _json_error("Choose a valid theme.")
        db.update_theme(user["id"], theme)
    return jsonify({"ok": True})


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        threaded=True,
    )
