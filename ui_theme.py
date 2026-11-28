"""ui_theme.py - WhatsApp-style look for ChatConnect (light + dark)."""
import streamlit as st

_AVATAR_SVG = (
    "url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 212 212'>"
    "<path fill='%23fff' d='M106 106c18 0 33-15 33-33s-15-33-33-33-33 15-33 33 15 33 33 33zm0 "
    "17c-22 0-66 11-66 33v17h132v-17c0-22-44-33-66-33z'/></svg>\")"
)

BASE_CSS = """
<style>
:root{
  --wa-green:#00a884; --wa-teal:#008069; --wa-bg:#ffffff; --wa-panel:#f0f2f5;
  --chat-bg:#efeae2; --wa-out:#d9fdd3; --wa-in:#ffffff; --wa-text:#111b21;
  --wa-sub:#667781; --wa-border:#e9edef; --wa-tick:#53bdeb; --wa-hover:#f5f6f6;
  --wa-shadow:0 1px .5px rgba(11,20,26,.13);
}
html, body, [class*="css"]{ font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif; color:var(--wa-text); }
.block-container{ padding:0 0 4rem !important; max-width:520px !important; }
#MainMenu, footer{ visibility:hidden; }
header[data-testid="stHeader"]{ background:transparent !important; }
header[data-testid="stHeader"] button:not([data-testid="stExpandSidebarButton"]){ visibility:hidden !important; }

/* ── LOGIN ── */
.login-logo{ font-size:3.2rem; text-align:center; margin-top:2rem; }
.login-title{ font-size:1.7rem; font-weight:700; color:var(--wa-teal); text-align:center; }
.login-sub{ text-align:center; color:var(--wa-sub); font-size:.85rem; margin-bottom:1.4rem; }

/* ── HEADERS ── */
.wa-header{
  background:var(--wa-teal); color:#fff; padding:.75rem 1rem;
  display:flex; align-items:center; justify-content:space-between;
  position:sticky; top:0; z-index:100; box-shadow:0 1px 3px rgba(0,0,0,.2);
}
.wa-header-title{ font-size:1.35rem; font-weight:700; letter-spacing:.2px; }
.wa-header-right{ display:flex; align-items:center; gap:.3rem; }
.ig-header-avatar{
  width:40px; height:40px; border-radius:50%; background:#25d366; color:#fff;
  display:flex; align-items:center; justify-content:center; font-weight:700; flex-shrink:0;
}
.ig-header-name{ font-size:1rem; font-weight:600; color:#fff; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.ig-header-sub{ font-size:.72rem; color:rgba(255,255,255,.78); }

/* ── SEARCH ── */
div[data-testid="stTextInput"] input{
  border-radius:10px !important; border:none !important; background:var(--wa-panel) !important;
  color:var(--wa-text) !important; font-size:.9rem !important; padding:.55rem .9rem !important; box-shadow:none !important;
}
div[data-testid="stTextInput"] input:focus{ box-shadow:0 0 0 2px var(--wa-green) !important; }

/* ── CHAT LIST ROWS (button keyed open_<id>) ── */
div[class*="st-key-open_"] button{
  width:100% !important; min-height:72px !important; justify-content:flex-start !important;
  gap:.9rem; padding:.6rem 1rem !important; text-align:left !important;
  background:var(--wa-bg) !important; color:var(--wa-text) !important;
  border:none !important; border-bottom:1px solid var(--wa-border) !important;
  border-radius:0 !important; box-shadow:none !important; font-size:1rem !important; font-weight:500 !important;
}
div[class*="st-key-open_"] button::before{
  content:""; flex:0 0 49px; height:49px; border-radius:50%;
  background:#dfe5e7 """ + _AVATAR_SVG + """ center/80% no-repeat;
}
div[class*="st-key-open_"] button:hover{ background:var(--wa-hover) !important; }
div[class*="st-key-open_"] button p{ font-weight:500; margin:0; }

/* ── MESSAGES ── */
.msg-day-sep{
  width:fit-content; margin:.9rem auto .5rem; padding:.2rem .7rem; border-radius:8px;
  background:rgba(255,255,255,.92); color:var(--wa-sub); font-size:.72rem; font-weight:500; box-shadow:var(--wa-shadow);
}
.bubble-row-mine{ display:flex; justify-content:flex-end; padding:1px .8rem; }
.bubble-row-theirs{ display:flex; justify-content:flex-start; padding:1px .8rem; }
.bubble{
  max-width:78%; padding:.4rem .6rem .25rem; font-size:.92rem; line-height:1.4;
  word-break:break-word; box-shadow:var(--wa-shadow); color:var(--wa-text);
}
.bubble-mine{ background:var(--wa-out); border-radius:10px 0 10px 10px; }
.bubble-theirs{ background:var(--wa-in); border-radius:0 10px 10px 10px; }
.bubble-meta{ font-size:.66rem; color:var(--wa-sub); margin-top:1px; text-align:right; white-space:nowrap; }
.tick{ letter-spacing:-3px; margin-left:4px; font-size:.78rem; }
.tick.seen{ color:var(--wa-tick); }
.seen-label{ text-align:right; padding:0 1rem .3rem; font-size:.72rem; color:var(--wa-sub); }

.reply-quote, .reply-composer{
  border-left:4px solid var(--wa-green); background:rgba(11,20,26,.06);
  border-radius:8px; padding:.35rem .6rem; margin:.25rem .8rem 0; font-size:.78rem; color:var(--wa-sub);
}
.reply-composer{ background:var(--wa-panel); margin:.3rem .5rem; }
.reply-quote-author, .reply-composer-author{ color:var(--wa-green); font-weight:600; margin-bottom:.1rem; }
div[class*="st-key-reply-action-"]{ display:flex; justify-content:flex-end; padding:0 .8rem; }
div[class*="st-key-reply-action-"] button{
  width:auto !important; min-height:unset !important; padding:0 .4rem !important;
  border:0 !important; background:transparent !important; box-shadow:none !important;
  color:var(--wa-sub) !important; font-size:.68rem !important; opacity:.7;
}
div[class*="st-key-reply-cancel-action"] button, div[class*="st-key-reaction-target-cancel-action"] button{
  width:2rem !important; min-height:2rem !important; padding:0 !important; border-radius:50% !important;
}

.sticker-wrap{ font-size:64px; line-height:1.1; padding:.3rem 1rem; }
.sticker-wrap.mine{ text-align:right; }
.rxn-row{ display:flex; gap:4px; flex-wrap:wrap; padding:0 1rem 4px; }
.rxn-row.mine{ justify-content:flex-end; }
.rxn-chip{ background:var(--wa-in); border:1px solid var(--wa-border); border-radius:20px; padding:1px 8px; font-size:.75rem; box-shadow:var(--wa-shadow); }
div[class*="st-key-reaction-picker-trigger-"]{ display:flex; justify-content:flex-end; padding:0 .8rem; }
div[class*="st-key-reaction-picker-trigger-"] button{
  width:1.8rem !important; height:1.8rem !important; min-height:1.8rem !important; padding:0 !important;
  border:0 !important; border-radius:50% !important; background:transparent !important;
  font-size:.85rem !important; opacity:.55; box-shadow:none !important;
}

/* ── EMOJI PICKER ── */
.reaction-category-title{ padding:.35rem .25rem; color:var(--wa-sub); font-size:.82rem; font-weight:600; }
div[class*="st-key-emoji-picker-categories"] button{
  width:100% !important; min-height:2.4rem !important; padding:0 !important; border:0 !important;
  border-radius:8px !important; background:transparent !important; box-shadow:none !important; font-size:1.15rem !important;
}
div[class*="st-key-emoji-picker-categories"] button[data-testid="stBaseButton-primary"]{
  background:#e7fce3 !important; border-bottom:2px solid var(--wa-green) !important;
}
div[class*="st-key-emoji-picker-grid"]{ max-height:15rem !important; overflow-y:auto !important; overflow-x:hidden !important; }
div[class*="st-key-emoji-picker-grid"] button{
  width:100% !important; min-height:2.2rem !important; padding:0 !important; border:0 !important;
  border-radius:8px !important; background:transparent !important; font-size:1.25rem !important; box-shadow:none !important;
}
div[class*="st-key-emoji-picker-grid"] button:hover{ background:var(--wa-panel) !important; }
div[class*="st-key-emoji-picker-nav"] button{ width:auto !important; min-height:2rem !important; padding:.2rem .6rem !important; border-radius:18px !important; }
div[data-testid="stPopoverBody"]{ width:min(480px, calc(100vw - 20px)) !important; max-height:70vh !important; overflow-y:auto !important; }

/* floating emoji button next to the input */
.emoji-bar-wrap{
  position:fixed; bottom:1rem; left:50%; transform:translateX(-50%);
  width:min(520px,100vw); display:flex; align-items:center; padding:0 .6rem; z-index:999; pointer-events:none;
}
.emoji-bar-wrap > div{ pointer-events:all; }
.emoji-bar-wrap div[data-testid="stPopover"] button{
  background:transparent !important; border:none !important; box-shadow:none !important;
  width:2.4rem !important; height:2.4rem !important; min-height:unset !important; padding:0 !important; border-radius:50% !important;
}

/* ── COMPOSER ── */
div[data-testid="stChatInput"]{ background:var(--wa-panel) !important; padding:.5rem !important; }
div[data-testid="stChatInput"] > div{
  border-radius:24px !important; border:none !important; background:var(--wa-bg) !important;
  box-shadow:var(--wa-shadow) !important; margin:0 !important;
}
div[data-testid="stChatInput"] textarea{ color:var(--wa-text) !important; }
button[data-testid="stChatInputSubmitButton"]{
  background:var(--wa-green) !important; color:#fff !important; border-radius:50% !important;
}

/* ── EMPTY / CALL ── */
.empty-chat{ text-align:center; color:var(--wa-sub); padding:3rem 1rem; }
.empty-chat .big{ font-size:2.5rem; margin-bottom:.5rem; }
.empty-chat .txt{ font-size:.85rem; }
.call-card{
  margin:1rem; border-radius:18px; color:#fff; text-align:center; padding:2.5rem 1.5rem 2rem;
  background:linear-gradient(160deg,#0b141a,#075e54 60%,#128c7e); box-shadow:0 8px 28px rgba(0,0,0,.25);
}
.call-av{
  width:84px; height:84px; border-radius:50%; background:rgba(255,255,255,.18); border:3px solid rgba(255,255,255,.4);
  display:flex; align-items:center; justify-content:center; font-size:2rem; font-weight:700; margin:0 auto 1rem;
}
.call-name{ font-size:1.3rem; font-weight:700; }
.call-status{ font-size:.85rem; opacity:.8; margin-top:.2rem; }

/* ── GENERIC WIDGETS ── */
.stButton > button{ border-radius:10px !important; font-weight:600 !important; }
.stButton > button[kind="primary"]{ background:var(--wa-green) !important; border-color:var(--wa-green) !important; color:#fff !important; }
.stTabs [data-baseweb="tab-list"]{ gap:0 !important; background:var(--wa-panel) !important; border-radius:10px !important; padding:3px !important; }
.stTabs [data-baseweb="tab"]{ border-radius:8px !important; font-weight:600 !important; }
.stTabs [aria-selected="true"]{ background:var(--wa-bg) !important; box-shadow:var(--wa-shadow) !important; }
div[data-testid="stChatMessage"]{ background:transparent !important; padding:0 !important; box-shadow:none !important; }

/* ── SIDEBAR PROFILE ── */
section[data-testid="stSidebar"]{ background:var(--wa-bg) !important; border-right:1px solid var(--wa-border) !important; }
section[data-testid="stSidebar"] > div:first-child{ padding:0 !important; }
.profile-header{ background:var(--wa-teal); padding:2.5rem 1.5rem 1.5rem; text-align:center; }
.profile-av-wrap{
  width:110px; height:110px; border-radius:50%; margin:0 auto .8rem; overflow:hidden;
  display:flex; align-items:center; justify-content:center; font-size:2.8rem; font-weight:700; color:#fff;
  border:3px solid rgba(255,255,255,.5);
}
.profile-av-wrap img{ width:100%; height:100%; object-fit:cover; }
.profile-username{ font-size:1.1rem; font-weight:700; color:#fff; }
.profile-section-label{ font-size:.72rem; color:var(--wa-green); font-weight:600; padding:1rem 1.2rem .2rem; letter-spacing:.5px; text-transform:uppercase; }
.profile-field{ padding:.6rem 1.2rem .8rem; border-bottom:1px solid var(--wa-border); font-size:.93rem; }
.profile-field-hint{ font-size:.72rem; color:var(--wa-sub); margin-top:.15rem; }
</style>
"""

DARK_CSS = """
<style>
:root{
  --wa-bg:#111b21; --wa-panel:#202c33; --chat-bg:#0b141a; --wa-out:#005c4b; --wa-in:#202c33;
  --wa-text:#e9edef; --wa-sub:#8696a0; --wa-border:#222d34; --wa-hover:#202c33;
}
[data-testid="stAppViewContainer"], [data-testid="stMain"], [data-testid="stMainBlockContainer"]{ background:var(--wa-bg) !important; color:var(--wa-text) !important; }
[data-testid="stSidebar"], [data-testid="stSidebar"] > div:first-child{ background:var(--wa-bg) !important; }
[data-testid="stMarkdownContainer"], [data-testid="stText"], label, p, h1, h2, h3{ color:var(--wa-text) !important; }
.wa-header, .profile-header{ background:#202c33 !important; }
.msg-day-sep{ background:#182229 !important; }
.reply-quote{ background:rgba(0,0,0,.25) !important; }
.stTabs [aria-selected="true"]{ background:#374248 !important; }
div[data-testid="stChatInput"] textarea, [data-baseweb="select"] > div{ background:var(--wa-bg) !important; color:var(--wa-text) !important; }
div[class*="st-key-open_"] button::before{ background-color:#6b7c85; }
</style>
"""


def inject_base():
    st.markdown(BASE_CSS, unsafe_allow_html=True)


def inject_dark():
    st.markdown(DARK_CSS, unsafe_allow_html=True)


def tick_html(m):
    """Single/double/blue tick for my own messages."""
    if m.get("viewed_at"):
        return '<span class="tick seen">✓✓</span>'
    if m.get("status") == "delivered":
        return '<span class="tick">✓✓</span>'
    return '<span class="tick">✓</span>'


def inject_chat_bg():
    """Call once inside show_chat(): beige/dark wallpaper behind messages (no slow :has selector)."""
    st.markdown(
        '<style>[data-testid="stMainBlockContainer"]{background:var(--chat-bg) !important;min-height:100vh}</style>',
        unsafe_allow_html=True,
    )
