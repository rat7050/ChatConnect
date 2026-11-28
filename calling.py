"""calling.py - call signaling (SQLite), media relay (in memory) and network settings.

How a call works (simple version):
  1. Caller starts a call      -> a row in the `calls` table with status 'ringing'.
  2. Callee's app notices it   -> shows Accept / Reject (visual only, no sound).
  3. Callee accepts            -> status becomes 'active'.
  4. Each user's browser connects to this server with WebRTC (streamlit-webrtc).
  5. The server passes each user's audio/video to the other user (RELAY below).
"""
import os
import threading
import time
from collections import deque

import av
import numpy as np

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
    """Read a setting from Streamlit secrets first, then environment variables."""
    value = None
    try:
        import streamlit as st

        value = st.secrets.get(name)
    except Exception:
        value = None
    return str(value or os.environ.get(name) or default)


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
    """Keeps the newest video frame and a short audio buffer for each user in a call.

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


# ---------------------------------------------------------------- call signaling (SQLite)
def _expire_stale(conn):
    now = time.time()
    conn.execute(
        "UPDATE calls SET status = 'missed', ended_ts = ? WHERE status = 'ringing' AND created_ts < ?",
        (now, now - RING_TIMEOUT),
    )
    stale = conn.execute(
        "SELECT id FROM calls WHERE status = 'active' AND (caller_seen < ? OR callee_seen < ?)",
        (now - HEARTBEAT_TIMEOUT, now - HEARTBEAT_TIMEOUT),
    ).fetchall()
    for row in stale:
        conn.execute("UPDATE calls SET status = 'ended', ended_ts = ? WHERE id = ?", (now, row["id"]))
        RELAY.clear_call(row["id"])


def start_call(caller_id, callee_id, kind):
    import uuid

    if kind not in ("audio", "video") or caller_id == callee_id:
        return False, "Invalid call."
    with get_conn() as conn:
        _expire_stale(conn)
        if conn.execute("SELECT 1 FROM users WHERE id = ?", (callee_id,)).fetchone() is None:
            return False, "That user does not exist."
        busy = conn.execute(
            "SELECT 1 FROM calls WHERE status IN ('ringing','active') "
            "AND (caller_id IN (?,?) OR callee_id IN (?,?))",
            (caller_id, callee_id, caller_id, callee_id),
        ).fetchone()
        if busy:
            return False, "One of you is already in a call."
        conn.execute(
            "INSERT INTO calls (id, caller_id, callee_id, kind, status, created_ts) VALUES (?,?,?,?, 'ringing', ?)",
            (str(uuid.uuid4()), caller_id, callee_id, kind, time.time()),
        )
    return True, ""


def get_active_call(user_id):
    """The ringing/active call this user is part of, or None."""
    with get_conn() as conn:
        _expire_stale(conn)
        row = conn.execute(
            "SELECT * FROM calls WHERE status IN ('ringing','active') AND (caller_id = ? OR callee_id = ?) "
            "ORDER BY created_ts DESC LIMIT 1",
            (user_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def get_call(call_id, user_id):
    """One call, only if this user is part of it."""
    with get_conn() as conn:
        _expire_stale(conn)
        row = conn.execute(
            "SELECT * FROM calls WHERE id = ? AND (caller_id = ? OR callee_id = ?)", (call_id, user_id, user_id)
        ).fetchone()
    return dict(row) if row else None


def accept_call(call_id, user_id):
    now = time.time()
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE calls SET status = 'active', answered_ts = ?, caller_seen = ?, callee_seen = ? "
            "WHERE id = ? AND callee_id = ? AND status = 'ringing'",
            (now, now, now, call_id, user_id),
        )
    return cur.rowcount == 1


def reject_call(call_id, user_id):
    with get_conn() as conn:
        conn.execute(
            "UPDATE calls SET status = 'rejected', ended_ts = ? WHERE id = ? AND callee_id = ? AND status = 'ringing'",
            (time.time(), call_id, user_id),
        )


def end_call(call_id, user_id):
    with get_conn() as conn:
        conn.execute(
            "UPDATE calls SET status = 'ended', ended_ts = ? "
            "WHERE id = ? AND (caller_id = ? OR callee_id = ?) AND status IN ('ringing','active')",
            (time.time(), call_id, user_id, user_id),
        )
    RELAY.clear_call(call_id)


def end_all_calls(user_id):
    call = get_active_call(user_id)
    if call:
        end_call(call["id"], user_id)


def heartbeat(call_id, user_id):
    """Each side says 'I am still here' every second; a silent side ends the call."""
    now = time.time()
    with get_conn() as conn:
        conn.execute("UPDATE calls SET caller_seen = ? WHERE id = ? AND caller_id = ?", (now, call_id, user_id))
        conn.execute("UPDATE calls SET callee_seen = ? WHERE id = ? AND callee_id = ?", (now, call_id, user_id))
