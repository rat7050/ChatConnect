"""WebRTC call signaling (database), legacy media relay helpers, and network settings.

The browser exchanges SDP and ICE candidates through the database-backed signaling
helpers below. Audio and video travel directly between browsers using WebRTC.
"""
import json
import os
import threading
import time
from collections import deque

import firebase_store
from database import get_conn

RING_TIMEOUT = 45        # seconds before an unanswered call is marked 'missed'
HEARTBEAT_TIMEOUT = 30   # seconds without a sign of life before an active call is ended

# Video presets. The browser is asked for this size / frame rate.
PROFILES = {
    "Low Data": {"width": 426, "height": 240, "fps": 12, "fps_max": 15},
    "Balanced": {"width": 640, "height": 360, "fps": 17, "fps_max": 20},
    "Clear": {"width": 854, "height": 480, "fps": 24, "fps_max": 24},
}


# ---------------------------------------------------------------- network settings
def _setting(name, default=""):
    """Read call network settings from environment variables."""
    return str(os.environ.get(name) or default)


def get_rtc_configuration():
    """STUN + (optional) TURN servers. Nothing secret is written in the code."""
    servers = []
    stun = [u.strip() for u in _setting("STUN_URLS", "stun:stun.l.google.com:19302").split(",") if u.strip()]
    if stun:
        servers.append({"urls": stun})
    turn = [u.strip() for u in _setting("TURN_URLS").split(",") if u.strip()]
    if turn:
        servers.append(
            {"urls": turn, "username": _setting("TURN_USERNAME"), "credential": _setting("TURN_CREDENTIAL")}
        )
    return {"iceServers": servers}


def turn_configured():
    return bool(_setting("TURN_URLS"))


def media_constraints(send_video, quality):
    """What the browser camera/microphone should capture."""
    audio = {"echoCancellation": True, "noiseSuppression": True, "autoGainControl": True}
    if not send_video:
        return {"video": False, "audio": audio}
    p = PROFILES[quality]
    video = {
        "width": {"ideal": p["width"]},
        "height": {"ideal": p["height"]},
        "frameRate": {"ideal": p["fps"], "max": p["fps_max"]},
    }
    return {"video": video, "audio": audio}


# ---------------------------------------------------------------- media relay
class CallRelay:
    """Legacy in-memory media relay helpers for the standalone Streamlit interface.

    User A's callback stores A's media here; User B's callback reads it, and the other way round.
    Everything lives in this server's memory, so run ONE server instance.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._video = {}
        self._audio = {}
        self._flags = {}
        self._stats = {}

    def set_flags(self, call_id, user_id, mic, cam):
        with self._lock:
            self._flags[(call_id, user_id)] = {"mic": mic, "cam": cam}

    def get_flags(self, call_id, user_id):
        with self._lock:
            return self._flags.get((call_id, user_id), {"mic": True, "cam": True})

    def put_video(self, call_id, user_id, array):
        with self._lock:
            self._video[(call_id, user_id)] = array

    def get_video(self, call_id, user_id):
        with self._lock:
            return self._video.get((call_id, user_id))

    def push_audio(self, call_id, to_user_id, array):
        with self._lock:
            self._audio.setdefault((call_id, to_user_id), deque(maxlen=10)).append(array)  # ~0.2 s buffer

    def pop_audio(self, call_id, user_id):
        with self._lock:
            buf = self._audio.get((call_id, user_id))
            return buf.popleft() if buf else None

    def tick(self, call_id, user_id, kind):
        """Count arriving frames (kind = 'v' or 'a') to measure how healthy the connection is."""
        now = time.time()
        with self._lock:
            s = self._stats.setdefault(
                (call_id, user_id), {"v_n": 0, "a_n": 0, "t0": now, "v_fps": None, "a_fps": None, "last": now}
            )
            s[kind + "_n"] += 1
            s["last"] = now
            elapsed = now - s["t0"]
            if elapsed >= 3:  # measure over 3-second windows
                s["v_fps"], s["a_fps"] = s["v_n"] / elapsed, s["a_n"] / elapsed
                s["v_n"] = s["a_n"] = 0
                s["t0"] = now

    def get_stats(self, call_id, user_id):
        with self._lock:
            s = self._stats.get((call_id, user_id))
            return dict(s) if s else None

    def is_live(self, call_id, user_id):
        s = self.get_stats(call_id, user_id)
        return bool(s) and time.time() - s["last"] < 3

    def clear_call(self, call_id):
        with self._lock:
            for store in (self._video, self._audio, self._flags, self._stats):
                for key in [k for k in store if k[0] == call_id]:
                    del store[key]


RELAY = CallRelay()


def _frame_to_array(frame, target_height):
    """Shrink a video frame (if it is bigger than the preset) and return a BGR numpy array."""
    w, h = frame.width, frame.height
    if h > target_height:
        w, h = int(w * target_height / h), target_height
    w, h = w - w % 2, h - h % 2
    if (w, h) != (frame.width, frame.height):
        frame = frame.reformat(width=w, height=h)
    return frame.to_ndarray(format="bgr24")


def make_video_callback(call_id, me, peer, quality):
    import av
    import numpy as np

    target_height = PROFILES[quality]["height"]

    def callback(frame):
        flags = RELAY.get_flags(call_id, me)
        mine = _frame_to_array(frame, target_height)
        if not flags["cam"]:
            mine = np.zeros_like(mine)  # camera off -> the other person sees a black picture
        RELAY.put_video(call_id, me, mine)
        RELAY.tick(call_id, me, "v")
        theirs = RELAY.get_video(call_id, peer)
        return av.VideoFrame.from_ndarray(theirs if theirs is not None else np.zeros_like(mine), format="bgr24")

    return callback


def make_audio_callback(call_id, me, peer):
    import av
    import numpy as np

    def callback(frame):
        mine = frame.to_ndarray()
        RELAY.tick(call_id, me, "a")
        RELAY.push_audio(call_id, peer, np.zeros_like(mine) if not RELAY.get_flags(call_id, me)["mic"] else mine)
        theirs = RELAY.pop_audio(call_id, me)
        if theirs is None or theirs.shape != mine.shape or theirs.dtype != mine.dtype:
            theirs = np.zeros_like(mine)  # silence when nothing has arrived yet
        out = av.AudioFrame.from_ndarray(theirs, format=frame.format.name, layout=frame.layout.name)
        out.sample_rate = frame.sample_rate
        return out

    return callback


def network_quality(call_id, user_id, use_video, quality):
    """Simple indicator for YOUR connection, based on how many frames reach the server."""
    s = RELAY.get_stats(call_id, user_id)
    if not s or time.time() - s["last"] > 3:
        return "No signal", "⚪"
    rate = s["v_fps"] if use_video else s["a_fps"]
    if rate is None:
        return "Measuring...", "⚪"
    expected = PROFILES[quality]["fps"] if use_video else 50  # audio arrives in 20 ms pieces
    ratio = rate / expected
    if ratio >= 0.8:
        return "Good", "🟢"
    if ratio >= 0.5:
        return "Fair", "🟡"
    return "Weak", "🔴"


# ---------------------------------------------------------------- call signaling
def _expire_stale(conn):
    now = time.time()
    conn.execute(
        "UPDATE calls SET status = 'missed', ended_ts = ? WHERE status = 'ringing' AND created_ts < ?",
        (now, now - RING_TIMEOUT),
    )
    stale = conn.execute(
        "SELECT id FROM calls WHERE status = 'active' "
        "AND (caller_seen IS NULL OR callee_seen IS NULL OR caller_seen < ? OR callee_seen < ?)",
        (now - HEARTBEAT_TIMEOUT, now - HEARTBEAT_TIMEOUT),
    ).fetchall()
    for row in stale:
        conn.execute("UPDATE calls SET status = 'ended', ended_ts = ? WHERE id = ?", (now, row["id"]))
        RELAY.clear_call(row["id"])


def _firebase_expire_call(call_id, call):
    now = time.time()
    if call["status"] == "ringing" and call["created_ts"] < now - RING_TIMEOUT:
        call = firebase_store.transaction(
            "calls/" + call_id,
            lambda current: (
                {**current, "status": "missed", "ended_ts": now}
                if current and current.get("status") == "ringing"
                and current.get("created_ts", now) < now - RING_TIMEOUT
                else current
            ),
        )
    elif call["status"] == "active" and (
        call.get("caller_seen") is None
        or call.get("callee_seen") is None
        or call["caller_seen"] < now - HEARTBEAT_TIMEOUT
        or call["callee_seen"] < now - HEARTBEAT_TIMEOUT
    ):
        call = firebase_store.transaction(
            "calls/" + call_id,
            lambda current: (
                {**current, "status": "ended", "ended_ts": now}
                if current and current.get("status") == "active"
                and (
                    current.get("caller_seen") is None
                    or current.get("callee_seen") is None
                    or current["caller_seen"] < now - HEARTBEAT_TIMEOUT
                    or current["callee_seen"] < now - HEARTBEAT_TIMEOUT
                )
                else current
            ),
        )
    if call and call.get("status") not in ("ringing", "active"):
        for participant_id in (call.get("caller_id"), call.get("callee_id")):
            firebase_store.transaction(
                "active_calls/" + participant_id,
                lambda current: None if current == call_id else current,
            )
        RELAY.clear_call(call_id)
    return call


def _firebase_active_call(user_id):
    call_id = firebase_store.get("active_calls/" + user_id)
    if not call_id:
        return None
    call = firebase_store.get("calls/" + call_id)
    if call is None:
        firebase_store.delete("active_calls/" + user_id)
        return None
    call = _firebase_expire_call(call_id, call)
    return call if call and call.get("status") in ("ringing", "active") else None


def _decode_call(row):
    if row is None:
        return None
    call = dict(row)
    for field in ("offer", "answer", "caller_candidates", "callee_candidates"):
        value = call.get(field)
        if field.endswith("_candidates"):
            call[field] = json.loads(value or "[]")
        else:
            call[field] = json.loads(value) if value else None
    return call


def start_call(caller_id, callee_id, kind, offer):
    import uuid

    if kind not in ("audio", "video") or caller_id == callee_id or not isinstance(offer, dict):
        return False, "Invalid call.", None
    call_id = str(uuid.uuid4())
    if firebase_store.enabled():
        if firebase_store.get("users/" + callee_id) is None:
            return False, "That user does not exist.", None
        if _firebase_active_call(caller_id) or _firebase_active_call(callee_id):
            return False, "One of you is already in a call.", None
        caller_lock = firebase_store.transaction(
            "active_calls/" + caller_id,
            lambda current: call_id if current is None else current,
        )
        if caller_lock != call_id:
            return False, "One of you is already in a call.", None
        callee_lock = firebase_store.transaction(
            "active_calls/" + callee_id,
            lambda current: call_id if current is None else current,
        )
        if callee_lock != call_id:
            firebase_store.transaction(
                "active_calls/" + caller_id,
                lambda current: None if current == call_id else current,
            )
            return False, "One of you is already in a call.", None
        now = time.time()
        firebase_store.set_value(
            "calls/" + call_id,
            {
                "id": call_id,
                "caller_id": caller_id,
                "callee_id": callee_id,
                "kind": kind,
                "status": "ringing",
                "offer": offer,
                "answer": None,
                "caller_candidates": [],
                "callee_candidates": [],
                "created_ts": now,
                "answered_ts": None,
                "ended_ts": None,
                "caller_seen": now,
                "callee_seen": now,
            },
        )
        return True, "", call_id
    with get_conn() as conn:
        _expire_stale(conn)
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (callee_id,)).fetchone() is None:
            return False, "That user does not exist.", None
        busy = conn.execute(
            "SELECT 1 FROM calls WHERE status IN ('ringing','active') "
            "AND (caller_id IN (?,?) OR callee_id IN (?,?))",
            (caller_id, callee_id, caller_id, callee_id),
        ).fetchone()
        if busy:
            return False, "One of you is already in a call.", None
        conn.execute(
            "INSERT INTO calls "
            "(id, caller_id, callee_id, kind, status, offer, created_ts) "
            "VALUES (?,?,?,?, 'ringing', ?, ?)",
            (call_id, caller_id, callee_id, kind, json.dumps(offer), time.time()),
        )
    return True, "", call_id


def get_active_call(user_id):
    """The ringing/active call this user is part of, or None."""
    if firebase_store.enabled():
        return _firebase_active_call(user_id)
    with get_conn() as conn:
        _expire_stale(conn)
        row = conn.execute(
            "SELECT * FROM calls WHERE status IN ('ringing','active') AND (caller_id = ? OR callee_id = ?) "
            "ORDER BY created_ts DESC LIMIT 1",
            (user_id, user_id),
        ).fetchone()
    return _decode_call(row)


def get_call(call_id, user_id):
    """One call, only if this user is part of it."""
    if firebase_store.enabled():
        call = firebase_store.get("calls/" + call_id)
        if call is None or user_id not in (call.get("caller_id"), call.get("callee_id")):
            return None
        return _firebase_expire_call(call_id, call)
    with get_conn() as conn:
        _expire_stale(conn)
        row = conn.execute(
            "SELECT * FROM calls WHERE id = ? AND (caller_id = ? OR callee_id = ?)", (call_id, user_id, user_id)
        ).fetchone()
    return _decode_call(row)


def accept_call(call_id, user_id, answer):
    now = time.time()
    if firebase_store.enabled():
        def accept(current):
            if (
                current is None
                or current.get("callee_id") != user_id
                or current.get("status") != "ringing"
            ):
                return current
            return {
                **current,
                "status": "active",
                "answer": answer,
                "answered_ts": now,
                "caller_seen": now,
                "callee_seen": now,
            }

        updated = firebase_store.transaction("calls/" + call_id, accept)
        return bool(
            updated and updated.get("callee_id") == user_id
            and updated.get("status") == "active"
            and updated.get("answered_ts") == now
        )
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE calls SET status = 'active', answer = ?, answered_ts = ?, caller_seen = ?, callee_seen = ? "
            "WHERE id = ? AND callee_id = ? AND status = 'ringing'",
            (json.dumps(answer), now, now, now, call_id, user_id),
        )
    return cur.rowcount == 1


def add_candidate(call_id, user_id, candidate):
    if firebase_store.enabled():
        def append_candidate(current):
            if (
                current is None
                or user_id not in (current.get("caller_id"), current.get("callee_id"))
                or current.get("status") not in ("ringing", "active")
            ):
                return current
            field = (
                "caller_candidates"
                if current.get("caller_id") == user_id
                else "callee_candidates"
            )
            candidates = list(current.get(field) or [])
            if candidate in candidates or len(candidates) >= 128:
                return current
            candidates.append(candidate)
            return {**current, field: candidates}

        updated = firebase_store.transaction("calls/" + call_id, append_candidate)
        if (
            updated is None
            or user_id not in (updated.get("caller_id"), updated.get("callee_id"))
            or updated.get("status") not in ("ringing", "active")
        ):
            return False
        field = "caller_candidates" if updated["caller_id"] == user_id else "callee_candidates"
        return candidate in (updated.get(field) or []) and len(updated.get(field) or []) <= 128
    with get_conn() as conn:
        row = conn.execute(
            "SELECT caller_id, callee_id, status, caller_candidates, callee_candidates "
            "FROM calls WHERE id = ? AND (caller_id = ? OR callee_id = ?)",
            (call_id, user_id, user_id),
        ).fetchone()
        if row is None or row["status"] not in ("ringing", "active"):
            return False
        field = "caller_candidates" if row["caller_id"] == user_id else "callee_candidates"
        candidates = json.loads(row[field] or "[]")
        if candidate in candidates:
            return True
        if len(candidates) >= 128:
            return False
        candidates.append(candidate)
        conn.execute(
            f"UPDATE calls SET {field} = ? WHERE id = ?",
            (json.dumps(candidates), call_id),
        )
    return True


def reject_call(call_id, user_id):
    if firebase_store.enabled():
        now = time.time()
        updated = firebase_store.transaction(
            "calls/" + call_id,
            lambda current: (
                {**current, "status": "rejected", "ended_ts": now}
                if current and current.get("callee_id") == user_id
                and current.get("status") == "ringing"
                else current
            ),
        )
        if not (
            updated and updated.get("status") == "rejected"
            and updated.get("ended_ts") == now
        ):
            return False
        _firebase_expire_call(call_id, updated)
        return True
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE calls SET status = 'rejected', ended_ts = ? WHERE id = ? AND callee_id = ? AND status = 'ringing'",
            (time.time(), call_id, user_id),
        )
    return cur.rowcount == 1


def end_call(call_id, user_id):
    if firebase_store.enabled():
        now = time.time()
        updated = firebase_store.transaction(
            "calls/" + call_id,
            lambda current: (
                {**current, "status": "ended", "ended_ts": now}
                if current and user_id in (current.get("caller_id"), current.get("callee_id"))
                and current.get("status") in ("ringing", "active")
                else current
            ),
        )
        if not (
            updated and updated.get("status") == "ended"
            and updated.get("ended_ts") == now
        ):
            return False
        _firebase_expire_call(call_id, updated)
        RELAY.clear_call(call_id)
        return True
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE calls SET status = 'ended', ended_ts = ? "
            "WHERE id = ? AND (caller_id = ? OR callee_id = ?) AND status IN ('ringing','active')",
            (time.time(), call_id, user_id, user_id),
        )
    RELAY.clear_call(call_id)
    return cur.rowcount == 1


def end_all_calls(user_id):
    if firebase_store.enabled():
        call = get_active_call(user_id)
        if call:
            end_call(call["id"], user_id)
        return
    call = get_active_call(user_id)
    if call:
        end_call(call["id"], user_id)


def heartbeat(call_id, user_id):
    """Each side says 'I am still here' every second; a silent side ends the call."""
    now = time.time()
    if firebase_store.enabled():
        def update_seen(current):
            if (
                current is None
                or user_id not in (current.get("caller_id"), current.get("callee_id"))
                or current.get("status") != "active"
            ):
                return current
            field = "caller_seen" if current["caller_id"] == user_id else "callee_seen"
            return {**current, field: now}

        firebase_store.transaction("calls/" + call_id, update_seen)
        return
    with get_conn() as conn:
        conn.execute("UPDATE calls SET caller_seen = ? WHERE id = ? AND caller_id = ?", (now, call_id, user_id))
        conn.execute("UPDATE calls SET callee_seen = ? WHERE id = ? AND callee_id = ?", (now, call_id, user_id))
