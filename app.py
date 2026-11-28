"""app.py - ChatConnect UI (Streamlit). Run with: streamlit run app.py"""
import base64
import html
import io
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import streamlit as st
from streamlit_webrtc import WebRtcMode, webrtc_streamer

import calling
import database as db
import messaging
import ui_theme

st.set_page_config(page_title="ChatConnect", page_icon="💬", layout="centered")
ui_theme.inject_base()

MAX_VISIBLE_MESSAGES = 40      # only render the latest N messages (big speed-up)
CHAT_REFRESH_SECONDS = 4
LIST_REFRESH_SECONDS = 5


# ─────────────────────────────────────────── setup
@st.cache_resource
def setup(db_schema_version):
    db.init_db()
    messaging.cleanup_stale_presence()
    return True

# Bump DB_SCHEMA_VERSION when adding migrations so cached setup runs again.
setup(db.DB_SCHEMA_VERSION)

for key, value in {"token": None, "peer_id": None, "file_cache": {}, "notice": None,
                   "unread_seen": 0, "reply_target": None, "reaction_target": None,
                   "show_picker": False, "avatar_done": None}.items():
    st.session_state.setdefault(key, value)

CALL_WIDGET_KEYS = ("mic_on", "cam_on", "quality", "audio_only")


# ─────────────────────────────────────────── helpers
def _local_tz():
    try:
        return ZoneInfo(st.context.timezone)
    except Exception:
        return timezone.utc


def fmt_time(iso):
    try:
        return datetime.fromisoformat(iso).astimezone(_local_tz()).strftime("%H:%M")
    except Exception:
        return ""


def fmt_day(iso):
    """Return 'Today', 'Yesterday', or weekday name."""
    try:
        local = datetime.fromisoformat(iso).astimezone(_local_tz())
        today = datetime.now(local.tzinfo).date()
        d = local.date()
        if d == today:
            return "Today"
        if (today - d).days == 1:
            return "Yesterday"
        return d.strftime("%A")
    except Exception:
        return ""


def safe_html(text):
    return html.escape(text or "")


def avatar_letter(username):
    return (username or "?")[0].upper()


def current_user():
    token = st.session_state.token
    if not token:
        return None
    user = db.get_session_user(token)
    if user is None:
        st.session_state.token = None
        st.session_state.notice = "Session expired. Please log in again."
    return user


def apply_theme(theme):
    if theme == "dark":
        ui_theme.inject_dark()


def human_size(n):
    for unit in ("B", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def shrink_avatar(raw):
    """Resize uploaded photo to 256px JPEG so the sidebar loads fast."""
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((256, 256))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return raw


def do_logout(user):
    calling.end_all_calls(user["id"])
    messaging.leave_all_chats(user["id"])
    db.delete_session(st.session_state.token)
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.rerun()


# ─────────────────────────────────────────── auth
def show_auth():
    st.markdown("""
    <div class="login-logo">💬</div>
    <div class="login-title">ChatConnect</div>
    <div class="login-sub">Private · Fast · Disappearing messages</div>
    """, unsafe_allow_html=True)

    tab_login, tab_register = st.tabs(["🔑  Log in", "✨  Register"])
    with tab_login:
        with st.form("login_form"):
            username  = st.text_input("Username", placeholder="Your username")
            password  = st.text_input("Password", type="password", placeholder="Password")
            submitted = st.form_submit_button("Log in", use_container_width=True, type="primary")
        if submitted:
            user = db.authenticate(username, password)
            if user:
                st.session_state.token = db.create_session(user["id"])
                st.rerun()
            time.sleep(1)
            st.error("Wrong username or password.")
    with tab_register:
        with st.form("register_form"):
            username  = st.text_input("User ID (username)", placeholder="3–20 letters, numbers or _")
            name      = st.text_input("Name", placeholder="Your name", max_chars=60)
            password  = st.text_input("Password", type="password", placeholder="At least 8 characters")
            again     = st.text_input("Repeat password", type="password")
            submitted = st.form_submit_button("Create account", use_container_width=True, type="primary")
        if submitted:
            if not name.strip():
                st.error("Please enter your name.")
            elif password != again:
                st.error("Passwords don't match.")
            else:
                ok, msg = db.create_user(username, password, display_name=name)
                (st.success if ok else st.error)(msg + (" Now log in." if ok else ""))


# ─────────────────────────────────────────── chat open/close
def open_chat(peer_id):
    st.session_state.peer_id = peer_id
    st.session_state.file_cache = {}
    st.session_state.unread_seen = 0
    st.session_state.reply_target = None
    st.session_state.reaction_target = None
    st.session_state.show_picker = False


def close_chat(user_id):
    if st.session_state.peer_id:
        messaging.leave_chat(user_id, st.session_state.peer_id)
    st.session_state.peer_id = None
    st.session_state.file_cache = {}
    st.session_state.reply_target = None
    st.session_state.reaction_target = None
    st.session_state.show_picker = False


_AVATAR_COLORS = ["green", "teal", "blue", "purple", "pink", "orange"]
_COLOR_HEX = {"green": "#25d366", "teal": "#008069", "blue": "#34b7f1",
              "purple": "#9c27b0", "pink": "#e91e63", "orange": "#ff9800"}


def _avatar_color(username):
    return _AVATAR_COLORS[sum(ord(c) for c in (username or "?")) % len(_AVATAR_COLORS)]


# ─────────────────────────────────────────── sidebar profile
def show_profile_sidebar(user):
    with st.sidebar:
        profile = db.get_profile(user["id"])
        bg      = _COLOR_HEX[_avatar_color(user["username"])]
        theme   = profile.get("theme") or "light"

        if profile.get("avatar_data"):
            b64 = base64.b64encode(bytes(profile["avatar_data"])).decode()
            av_html = f'<img src="data:image/jpeg;base64,{b64}" />'
        else:
            av_html = avatar_letter(user["username"])

        st.markdown(f"""
        <div class="profile-header">
            <div class="profile-av-wrap" style="background:{bg}">{av_html}</div>
            <div class="profile-username">{safe_html(profile.get('display_name') or user['username'])}</div>
            <div style="color:rgba(255,255,255,.8);font-size:.8rem">@{safe_html(user['username'])}</div>
        </div>
        """, unsafe_allow_html=True)

        photo = st.file_uploader("Change photo", type=["jpg", "jpeg", "png", "webp"],
                                 label_visibility="collapsed", key="avatar_upload")
        # Only save once per uploaded file (otherwise the rerun re-saves forever)
        if photo is not None and st.session_state.avatar_done != photo.file_id:
            db.update_profile(user["id"], avatar_data=shrink_avatar(photo.read()))
            st.session_state.avatar_done = photo.file_id
            st.rerun()

        st.markdown('<div class="profile-section-label">Name</div>', unsafe_allow_html=True)
        with st.form("profile_details_form", clear_on_submit=False):
            new_name = st.text_input("Name", value=profile.get("display_name") or "",
                                     placeholder="Your name", label_visibility="collapsed",
                                     key="edit_name", max_chars=60)
            saved = st.form_submit_button("Save profile", use_container_width=True, type="primary")
        if saved:
            db.update_profile(user["id"], display_name=new_name)
            st.toast("Profile saved")
            st.rerun()

        st.markdown('<div class="profile-section-label">Username</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="profile-field">@ {safe_html(user["username"])}'
                    f'<div class="profile-field-hint">Cannot be changed</div></div>',
                    unsafe_allow_html=True)

        st.markdown('<div class="profile-section-label">Settings</div>', unsafe_allow_html=True)
        dark_theme = st.toggle("Dark theme", value=theme == "dark", key=f"dark_theme_{user['id']}")
        selected_theme = "dark" if dark_theme else "light"
        if selected_theme != theme:
            db.update_theme(user["id"], selected_theme)
            st.toast("Theme saved")
            st.rerun()

        st.divider()
        if st.button("⏻  Log out", use_container_width=True, key="sidebar_logout"):
            do_logout(user)


# ─────────────────────────────────────────── chat list
def show_chat_list(user):
    st.markdown(f"""
    <div class="wa-header">
        <div class="wa-header-title">ChatConnect</div>
        <div class="wa-header-right">
            <span style="color:rgba(255,255,255,.85);font-size:.82rem;font-weight:500">
                {safe_html(user['username'])}
            </span>
        </div>
    </div>
    """, unsafe_allow_html=True)

    col_s, col_out = st.columns([7, 1])
    with col_s:
        search = st.text_input("s", placeholder="🔍  Search or start new chat",
                               label_visibility="collapsed", key="search_input")
    with col_out:
        if st.button("⏻", help="Log out", key="logout_btn"):
            do_logout(user)

    chat_list_fragment(user, search)


@st.fragment(run_every=LIST_REFRESH_SECONDS)
def chat_list_fragment(user, search):
    if calling.get_active_call(user["id"]):
        st.rerun()
    messaging.mark_delivered(user["id"])
    contacts = messaging.list_contacts(user["id"], search)
    if not search.strip():
        total = sum(c["unread"] for c in contacts)
        if total > st.session_state.unread_seen:
            st.toast(f"💬 {total} new message(s)")
        st.session_state.unread_seen = total

    if not contacts:
        message = ("No users found — search by username to start a chat." if search.strip()
                   else "No chats yet — search for a username to start a conversation.")
        st.markdown(f"""
        <div class="empty-chat">
            <div class="big">👥</div>
            <div class="txt">{message}</div>
        </div>""", unsafe_allow_html=True)
        return

    for c in contacts:
        display_name = c.get("display_name") or c["username"]
        badge = f"  ({c['unread']} new)" if c["unread"] else (
            "  · Start chat" if search.strip() and not c["is_contact"] else ""
        )
        if st.button(f"{display_name}{badge}", key=f"open_{c['id']}", use_container_width=True):
            open_chat(c["id"])
            st.rerun()


# ─────────────────────────────────────────── chat window helpers
def start_call(user, peer, kind):
    ok, error = calling.start_call(user["id"], peer["id"], kind)
    if ok:
        for k in CALL_WIDGET_KEYS:
            st.session_state.pop(k, None)
        st.rerun()
    st.error(error)


def send_quick(user_id, peer_id, kind, value):
    reply_target = st.session_state.get("reply_target")
    reply_to_id = reply_target["id"] if reply_target else None
    if kind == "sticker":
        ok, error = messaging.send_sticker(user_id, peer_id, value, reply_to_id=reply_to_id)
    else:
        ok, error = messaging.send_message(user_id, peer_id, value, reply_to_id=reply_to_id)
    if ok:
        st.session_state.reply_target = None
        st.session_state.reaction_target = None
        st.session_state.show_picker = False
    else:
        st.error(error)


def select_reaction_target(message_id, sender, preview):
    current = st.session_state.get("reaction_target")
    if current and current["id"] == message_id:
        st.session_state.reaction_target = None
        return
    st.session_state.reaction_target = {"id": message_id, "sender": sender, "preview": preview}
    st.session_state.reply_target = None
    st.session_state.show_picker = True
    st.session_state.emoji_picker_category = "Recent"
    st.session_state.emoji_picker_page = 0
    st.session_state.emoji_picker_search = ""


def remember_emoji(selected_emoji):
    recent = st.session_state.get("recent_reaction_emojis", [])
    st.session_state.recent_reaction_emojis = [
        selected_emoji, *(v for v in recent if v != selected_emoji)
    ][:32]


def choose_composer_emoji(user_id, peer_id, selected_emoji):
    target = st.session_state.get("reaction_target")
    if target:
        current = messaging.get_reactions([target["id"]]).get(target["id"], {}).get("by_user", {}).get(user_id)
        reaction = None if current == selected_emoji else selected_emoji
        if not messaging.set_reaction(user_id, target["id"], reaction):
            st.error("This message is no longer available.")
            return
    else:
        reply_target = st.session_state.get("reply_target")
        reply_to_id = reply_target["id"] if reply_target else None
        ok, error = messaging.send_message(user_id, peer_id, selected_emoji, reply_to_id=reply_to_id)
        if not ok:
            st.error(error)
            return
        st.session_state.reply_target = None
    remember_emoji(selected_emoji)


def reset_emoji_picker_page():
    st.session_state.emoji_picker_page = 0


def move_emoji_picker_page(delta, page_count):
    page = st.session_state.get("emoji_picker_page", 0)
    st.session_state.emoji_picker_page = min(max(page + delta, 0), page_count - 1)


def select_emoji_category(category):
    st.session_state.emoji_picker_category = category
    st.session_state.emoji_picker_page = 0
    st.session_state.emoji_picker_search = ""


def toggle_picker():
    st.session_state.show_picker = not st.session_state.show_picker
    if not st.session_state.show_picker:
        st.session_state.reaction_target = None


def show_emoji_picker(user, peer):
    categories = [("Recent", "🕘"), *messaging.REACTION_CATEGORY_ICONS]
    category = st.session_state.get("emoji_picker_category", "Smileys & People")
    with st.container(key="emoji-picker-categories"):
        for index, (column, (name, icon)) in enumerate(zip(st.columns(len(categories)), categories)):
            column.button(icon, key=f"emoji-category-{index}", help=name,
                          type="primary" if category == name else "secondary",
                          on_click=select_emoji_category, args=(name,))
    st.text_input("Search emoji", key="emoji_picker_search", placeholder="Search reaction",
                  label_visibility="collapsed", on_change=reset_emoji_picker_page)
    query = st.session_state.get("emoji_picker_search", "").strip().casefold()
    choices = messaging.REACTION_EMOJI_CHOICES
    if query:
        choices = tuple((g, n) for g, n in choices if query in n.casefold() or query in g)
        title = "Search results"
    elif category == "Recent":
        names = dict(messaging.REACTION_EMOJI_CHOICES)
        recent = st.session_state.get("recent_reaction_emojis", [])
        choices = tuple((g, names[g]) for g in recent if g in names)
        if not choices:
            choices = tuple((g, names[g]) for g in messaging.REACTION_FAVORITES)
            title = "Frequently used"
        else:
            title = "Recent"
    else:
        choices = messaging.REACTION_EMOJI_CATEGORIES.get(category, ())
        title = category

    st.markdown(f'<div class="reaction-category-title">{safe_html(title)}</div>', unsafe_allow_html=True)
    st.caption("Choose an emoji to react to the selected message."
               if st.session_state.get("reaction_target") else "Choose an emoji to send.")

    page_size = 40
    page_count = max(1, (len(choices) + page_size - 1) // page_size)
    page = min(max(st.session_state.get("emoji_picker_page", 0), 0), page_count - 1)
    st.session_state.emoji_picker_page = page
    if not choices:
        st.caption("No matching emoji.")
        return

    first = page * page_size
    page_choices = choices[first:first + page_size]
    with st.container(key="emoji-picker-grid"):
        for start in range(0, len(page_choices), 8):
            row = page_choices[start:start + 8]
            for col, (offset, (glyph, name)) in zip(st.columns(8), enumerate(row, start=first + start)):
                col.button(glyph, key=f"composer-emoji-{offset}", help=name or glyph,
                           on_click=choose_composer_emoji, args=(user["id"], peer["id"], glyph))

    if page_count > 1:
        with st.container(key="emoji-picker-nav"):
            previous, status, following = st.columns([1, 4, 1])
            previous.button("‹", key="emoji-page-prev", disabled=page == 0,
                            on_click=move_emoji_picker_page, args=(-1, page_count))
            status.caption(f"{first + 1}–{first + len(page_choices)} of {len(choices)}")
            following.button("›", key="emoji-page-next", disabled=page == page_count - 1,
                             on_click=move_emoji_picker_page, args=(1, page_count))


def show_file(user, m):
    cache = st.session_state.file_cache
    if m["id"] not in cache:
        cache[m["id"]] = messaging.get_file(user["id"], m["id"])
    item = cache[m["id"]]
    if item is None:
        st.caption("File no longer available.")
        return
    name, mime, data = item
    shown = False
    try:
        if mime.startswith("image/"):
            st.image(data); shown = True
        elif mime.startswith("video/"):
            st.video(data, format=mime); shown = True
        elif mime.startswith("audio/"):
            st.audio(data, format=mime); shown = True
    except Exception:
        shown = False
    if not shown:
        st.markdown(f"📄 **{html.escape(name)}**")
    st.caption(f"{name} · {human_size(m['file_size'])}")
    st.download_button("⬇️ Save", data=data, file_name=name, mime=mime,
                       key=f"dl_{m['id']}", on_click="ignore")


def show_reactions(message, reactions, mine, sender, preview):
    message_id = message["id"]
    info = reactions.get(message_id, {"counts": {}, "by_user": {}})
    if info["counts"]:
        chips = "".join(f'<span class="rxn-chip">{e} {n}</span>' for e, n in info["counts"].items())
        st.markdown(f'<div class="rxn-row {"mine" if mine else ""}">{chips}</div>', unsafe_allow_html=True)
    target = st.session_state.get("reaction_target")
    selected = target is not None and target["id"] == message_id
    with st.container(key=f"reaction-picker-trigger-{message_id}"):
        if st.button("✅" if selected else "😊", key=f"reaction-picker-toggle-{message_id}",
                     help="Selected for reaction" if selected else "React to this message"):
            select_reaction_target(message_id, sender, preview)
            st.rerun()


def message_reply_preview(message):
    if message["kind"] == "file":
        return "📎 " + (message.get("file_name") or "File")
    if message["kind"] == "sticker":
        emoji, label = messaging.STICKERS.get(message["body"], ("🎭", "Sticker"))
        return f"{emoji} {label}"
    body = message.get("body") or ""
    return body[:120] + ("…" if len(body) > 120 else "")


def show_message(user, peer, m, reactions, show_day):
    mine     = m["sender_id"] == user["id"]
    time_str = fmt_time(m["created_at"])
    tick     = ui_theme.tick_html(m) if mine else ""
    align    = "mine" if mine else ""

    if show_day:
        st.markdown(f'<div class="msg-day-sep">{fmt_day(m["created_at"])}</div>', unsafe_allow_html=True)

    if m.get("reply_to_id"):
        if m.get("reply_sender_id") is None:
            reply_author = "Unavailable"
        elif m["reply_sender_id"] == user["id"]:
            reply_author = "You"
        else:
            reply_author = peer.get("display_name") or peer["username"]
        reply_preview = m.get("reply_preview") or "Message is no longer available."
        st.markdown(
            '<div class="reply-quote">'
            f'<div class="reply-quote-author">{safe_html(reply_author)}</div>'
            f'<div>{safe_html(reply_preview)}</div></div>', unsafe_allow_html=True)

    row   = "bubble-row-mine" if mine else "bubble-row-theirs"
    btype = "bubble-mine" if mine else "bubble-theirs"

    if m["kind"] == "sticker" and m["body"] in messaging.STICKERS:
        emoji_ch, label = messaging.STICKERS[m["body"]]
        st.markdown(f"""
        <div class="sticker-wrap {align}">
            {html.escape(emoji_ch)}
            <div style="font-size:.7rem;color:#8696a0;text-align:{'right' if mine else 'left'}">{label} · {time_str}</div>
        </div>""", unsafe_allow_html=True)

    elif m["kind"] == "file":
        st.markdown(f'<div class="{row}"><div class="bubble {btype}">', unsafe_allow_html=True)
        show_file(user, m)
        st.markdown(f'<div class="bubble-meta">{time_str}{tick}</div></div></div>', unsafe_allow_html=True)

    else:
        body = m["body"] or ""
        if len(body) <= 6 and all(ord(ch) > 0x2000 or ch.isspace() for ch in body):
            st.markdown(f"""
            <div class="sticker-wrap {align}">
                <span style="font-size:44px">{html.escape(body)}</span>
                <div style="font-size:.7rem;color:#8696a0;text-align:{'right' if mine else 'left'}">{time_str}</div>
            </div>""", unsafe_allow_html=True)
        else:
            st.markdown(f"""
            <div class="{row}">
                <div class="bubble {btype}">
                    <div style="white-space:pre-wrap">{html.escape(body)}</div>
                    <div class="bubble-meta">{time_str}{tick}</div>
                </div>
            </div>""", unsafe_allow_html=True)

    reply_sender = "You" if mine else (peer.get("display_name") or peer["username"])
    with st.container(key=f"reply-action-{m['id']}"):
        if st.button("↩ Reply", key=f"reply_{m['id']}", type="secondary"):
            st.session_state.reaction_target = None
            st.session_state.reply_target = {
                "id": m["id"], "sender": reply_sender, "preview": message_reply_preview(m),
            }
            st.rerun()

    show_reactions(m, reactions, mine, reply_sender, message_reply_preview(m))


def _target_bar(label, target, cancel_key, cancel_help, state_key):
    preview_col, cancel_col = st.columns([10, 1])
    with preview_col:
        st.markdown(
            '<div class="reply-composer">'
            f'<div class="reply-composer-author">{label} {safe_html(target["sender"])}</div>'
            f'<div>{safe_html(target["preview"])}</div></div>', unsafe_allow_html=True)
    with cancel_col:
        with st.container(key=f"{cancel_key}-action"):
            if st.button("×", key=cancel_key, help=cancel_help):
                st.session_state[state_key] = None
                st.rerun()


def show_chat(user, peer):
    ui_theme.inject_chat_bg()
    peer_name = peer.get("display_name") or peer["username"]
    color = _COLOR_HEX[_avatar_color(peer["username"])]
    st.markdown(f"""
    <div class="wa-header chat-header" style="gap:.6rem;justify-content:flex-start">
        <div class="ig-header-avatar" style="background:{color}">{avatar_letter(peer_name)}</div>
        <div style="flex:1;min-width:0">
            <div class="ig-header-name">{safe_html(peer_name)}</div>
            <div class="ig-header-sub">@{safe_html(peer['username'])}</div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    col_back, _sp, col_phone, col_vid = st.columns([2, 4, 1, 1])
    with col_back:
        if st.button("← Back", key="back_btn"):
            close_chat(user["id"])
            st.rerun()
    with col_phone:
        if st.button("📞", key="audio_btn", help="Audio call"):
            start_call(user, peer, "audio")
    with col_vid:
        if st.button("🎥", key="video_btn", help="Video call"):
            start_call(user, peer, "video")

    chat_fragment(user, peer)

    if st.session_state.get("reply_target"):
        _target_bar("Replying to", st.session_state.reply_target,
                    "cancel_reply", "Cancel reply", "reply_target")
    if st.session_state.get("reaction_target"):
        _target_bar("Reacting to", st.session_state.reaction_target,
                    "cancel_reaction_target", "Cancel reaction", "reaction_target")

    # Emoji / sticker panel: only built when opened (it used to render on every run)
    st.button("😊 Emoji & stickers" if not st.session_state.show_picker else "✖ Close",
              key="picker_toggle", on_click=toggle_picker)
    if st.session_state.show_picker:
        tab_emoji, tab_stickers = st.tabs(["Emoji", "Stickers"])
        with tab_emoji:
            show_emoji_picker(user, peer)
        with tab_stickers:
            items = list(messaging.STICKERS.items())
            for start in range(0, len(items), 3):
                for col, (sid, (em, lbl)) in zip(st.columns(3), items[start:start + 3]):
                    col.button(f"{em}\n{lbl}", key=f"sticker_{sid}", on_click=send_quick,
                               args=(user["id"], peer["id"], "sticker", sid))

    value = st.chat_input("Message...", accept_file="multiple",
                          max_upload_size=messaging.MAX_FILE_MB)
    if value:
        problems, sent_any = [], False
        reply_target = st.session_state.get("reply_target")
        reply_to_id = reply_target["id"] if reply_target else None
        if value["text"]:
            ok, err = messaging.send_message(user["id"], peer["id"], value["text"], reply_to_id=reply_to_id)
            if ok:
                sent_any = True
            else:
                problems.append(err)
        for f in value["files"]:
            ok, err = messaging.send_file(user["id"], peer["id"], f.name, f.type,
                                          f.getvalue(), reply_to_id=reply_to_id)
            if ok:
                sent_any = True
            else:
                problems.append(f"{f.name}: {err}")
        if sent_any:
            st.session_state.reply_target = None
            st.session_state.reaction_target = None
        for p in problems:
            st.error(p)
        if sent_any and not problems:
            st.rerun()


@st.fragment(run_every=CHAT_REFRESH_SECONDS)
def chat_fragment(user, peer):
    if calling.get_active_call(user["id"]):
        st.rerun()
    messaging.mark_delivered(user["id"])
    messages = messaging.open_conversation(user["id"], peer["id"])
    if not messages:
        st.markdown("""
        <div class="empty-chat">
            <div class="big">👋</div>
            <div class="txt">No messages yet — say hi!</div>
        </div>""", unsafe_allow_html=True)
        return

    messages = messages[-MAX_VISIBLE_MESSAGES:]
    reactions = messaging.get_reactions([m["id"] for m in messages])
    last_day = None
    for m in messages:
        day = fmt_day(m["created_at"])
        show_message(user, peer, m, reactions, day != last_day)
        last_day = day


# ─────────────────────────────────────────── calls
NOTICES = {"rejected": "📵 Call declined", "missed": "📵 Missed call", "ended": "📞 Call ended"}


@st.fragment(run_every=1)
def watch_call(call_id, user_id, expected_status):
    row = calling.get_call(call_id, user_id)
    messaging.touch_presence(user_id)
    if row is not None and row["status"] == expected_status:
        if expected_status == "active":
            calling.heartbeat(call_id, user_id)
        return
    if row is not None and row["status"] in NOTICES:
        st.session_state.notice = NOTICES[row["status"]]
    st.rerun()


def show_call(user, call):
    is_caller = call["caller_id"] == user["id"]
    peer      = db.get_user(call["callee_id"] if is_caller else call["caller_id"])
    kind      = "video" if call["kind"] == "video" else "audio"
    letter    = avatar_letter(peer["username"])

    if call["status"] == "ringing":
        st.markdown(f"""
        <div class="call-card">
            <div class="call-av">{letter}</div>
            <div class="call-name">{safe_html(peer['username'])}</div>
            <div class="call-status">{"📞 Calling…" if is_caller else f"📲 Incoming {kind} call"}</div>
        </div>""", unsafe_allow_html=True)
        if is_caller:
            if st.button("🔴 Cancel", use_container_width=True):
                calling.end_call(call["id"], user["id"]); st.rerun()
        else:
            a, b = st.columns(2)
            if a.button("✅ Accept", type="primary", use_container_width=True):
                for k in CALL_WIDGET_KEYS: st.session_state.pop(k, None)
                calling.accept_call(call["id"], user["id"]); st.rerun()
            if b.button("❌ Decline", use_container_width=True):
                calling.reject_call(call["id"], user["id"]); st.rerun()
        watch_call(call["id"], user["id"], "ringing")
    else:
        show_active_call(user, call, peer)


@st.fragment(run_every=1)
def call_status(call, user_id, peer, send_video, quality):
    row = calling.get_call(call["id"], user_id)
    if row is None or row["status"] != "active":
        if row is not None and row["status"] in NOTICES:
            st.session_state.notice = NOTICES[row["status"]]
        st.rerun()
    calling.heartbeat(call["id"], user_id)
    messaging.touch_presence(user_id)
    secs = int(time.time() - row["answered_ts"])
    if   not calling.RELAY.is_live(call["id"], user_id):     state = "🟡 Tap START to join"
    elif not calling.RELAY.is_live(call["id"], peer["id"]):  state = f"🟡 Waiting for {peer['username']}"
    else:                                                     state = "🟢 Connected"
    st.markdown(f"⏱ **{secs//60:02d}:{secs%60:02d}** · {state}")
    label, icon = calling.network_quality(call["id"], user_id, send_video, quality)
    st.markdown(f"{icon} Network: **{label}**")
    if label == "Weak" and send_video:
        st.warning("Weak connection — lower video quality.")
        if quality != "Low Data":
            if st.button("Switch to Low Data", on_click=lambda: st.session_state.update(quality="Low Data")):
                st.rerun()
        elif st.button("Switch to audio only", on_click=lambda: st.session_state.update(audio_only=True)):
            st.rerun()


def show_active_call(user, call, peer):
    is_video = call["kind"] == "video"
    st.markdown(f"""
    <div class="call-card">
        <div class="call-av">{avatar_letter(peer['username'])}</div>
        <div class="call-name">{safe_html(peer['username'])}</div>
        <div class="call-status">{'🎥 Video' if is_video else '📞 Audio'} call</div>
    </div>""", unsafe_allow_html=True)

    quality, audio_only = "Balanced", False
    if is_video:
        quality    = st.radio("Quality", list(calling.PROFILES), index=1, horizontal=True, key="quality")
        audio_only = st.toggle("Audio only", key="audio_only")
    send_video = is_video and not audio_only

    mc, cc = st.columns(2)
    mic_on = mc.toggle("🎤 Mic",    value=True, key="mic_on")
    cam_on = cc.toggle("📷 Camera", value=True, key="cam_on", disabled=not send_video)
    calling.RELAY.set_flags(call["id"], user["id"], mic=mic_on, cam=cam_on)

    if st.button("🔴 End call", type="primary", use_container_width=True):
        calling.end_call(call["id"], user["id"]); st.rerun()

    call_status(call, user["id"], peer, send_video, quality)
    sk = f"call-{call['id']}-{'video-'+quality if send_video else 'audio'}"
    webrtc_streamer(
        key=sk, mode=WebRtcMode.SENDRECV,
        rtc_configuration=calling.get_rtc_configuration(),
        media_stream_constraints=calling.media_constraints(send_video, quality),
        video_frame_callback=calling.make_video_callback(call["id"], user["id"], peer["id"], quality)
            if send_video else None,
        audio_frame_callback=calling.make_audio_callback(call["id"], user["id"], peer["id"]),
        async_processing=True,
        video_html_attrs={"style": {"width": "100%"}, "controls": False, "autoPlay": True},
    )
    st.caption("Changing quality restarts media — tap START again." if send_video
               else "Tip: use headphones to avoid echo.")


# ─────────────────────────────────────────── main
user = current_user()
if user is None:
    if st.session_state.notice:
        st.warning(st.session_state.notice)
        st.session_state.notice = None
    show_auth()
    st.stop()

if st.session_state.notice:
    st.toast(st.session_state.notice)
    st.session_state.notice = None

apply_theme(user.get("theme"))
show_profile_sidebar(user)

active_call = calling.get_active_call(user["id"])
if active_call:
    show_call(user, active_call)
elif st.session_state.peer_id:
    chat_peer = db.get_user(st.session_state.peer_id)
    if chat_peer is None:
        close_chat(user["id"])
        st.rerun()
    show_chat(user, chat_peer)
else:
    show_chat_list(user)