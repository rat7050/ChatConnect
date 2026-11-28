# ChatConnect

A basic one-to-one messaging and audio/video calling website built only with Python and Streamlit.

## Files
- `app.py` - screens (login, chat list, chat, call). Draws the interface only.
- `database.py` - SQLite tables, password hashing, login sessions.
- `messaging.py` - text, emoji, stickers, files, reactions, automatic deletion, with permission checks.
- `calling.py` - call signaling, audio/video relay, STUN/TURN config, network indicator.
- `.streamlit/secrets.toml` - STUN/TURN settings (no secrets are in the code).

## 1. Install
Python 3.10+ is needed.
```
python -m venv venv
venv\Scripts\activate        # Windows   (Mac/Linux: source venv/bin/activate)
pip install -r requirements.txt
```

## 2. Run
```
streamlit run app.py
```
Open http://localhost:8501. The file `chatconnect.db` is created automatically (change its place with the `CHATCONNECT_DB` environment variable).
After logging in, use the sidebar to edit your profile and switch between light and dark themes. The theme choice is saved to your account.

## 3. Test with two users
1. Open the site in a normal window and register `alice` with a user ID, name, and password. Open a private/incognito window (or a second browser, or a phone) and register `bob` the same way.
2. The chat list shows only users you have started a conversation with; search by username to find a new account, then open it to add it to your chat list. Conversations remain in the list after disappearing messages are deleted. The chat list and chat header show each person's saved profile name; the chat header also shows their @username, and search matches usernames only. Use **↩ Reply** on a text, file, or sticker message to quote it in your reply. Messaging: alice opens bob and sends "hello". Both people see every message, with name and time. Alice sees "✓ Sent", "✓✓ Delivered" and then "👁 Seen" when bob has the chat open.
3. When are messages deleted? A message is deleted only after the receiver has seen it AND both people have left the chat (pressed **←**, logged out, or closed the page). While either of you is still inside the chat, nothing is deleted. Messages the receiver has not seen yet stay stored (offline delivery) - test it: bob logs out, alice sends a message, bob logs in and opens the chat, the message is there. Restart the server first if you like.
4. Reactions: tap the small **😊** beside a message to select it, then open the emoji button in the message bar and choose from categories, recent emoji, or search. Selecting the same emoji again removes the reaction. Both users see reaction counts. Reactions are deleted with the message.
5. Files: use the 📎 button inside the message box. Any file type works (photo, video, PDF, zip ...), up to 50 MB. Photos, videos and audio show inside the chat; every file also has an **Open / Save** button.
6. Emoji and stickers: press the **😊** inside the message bar. The Emoji tab sends an emoji, or reacts to the selected message; the Stickers tab sends a big sticker. You can also type emoji with your keyboard, or send any image file as your own sticker.
7. Calls: alice presses 📞 or 🎥. Bob sees "Incoming call" and presses Accept. **Both people tap START** on the call screen and allow microphone/camera. Camera and mic switches, quality choice, timer and End call are on the same screen. Messages are kept while you are in a call.
   Testing on one computer: two browsers cannot always share one camera - use an audio call, or use a phone for the second user. Use headphones to avoid echo. Camera/microphone work on `localhost` or on HTTPS only.

## 4. Configure STUN and TURN
STUN is free and already set. TURN is needed when users are behind strict networks (mobile data, college Wi-Fi). Get TURN details from a provider (for example Metered or Twilio) or run your own coturn, then put them in `.streamlit/secrets.toml` (or environment variables):
```
TURN_URLS = "turn:your.host:3478,turns:your.host:5349"
TURN_USERNAME = "your-username"
TURN_CREDENTIAL = "your-password"
```
Never commit real credentials. On a host, add them as secrets / environment variables instead of the file.

## 5. Deploy online
- Calls need **HTTPS**. Most hosts (Render, Railway, Fly.io, a VPS with Caddy/Nginx + Let's Encrypt) provide it.
- Start command: `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`
- Use a **persistent disk/volume** for the SQLite file and set `CHATCONNECT_DB` to a path on it. Free hosts with temporary storage will lose accounts and unread messages on restart.
- Run **one instance only** (see limits below). Add the TURN values as secrets.

## How the call works (plain words)
Streamlit and streamlit-webrtc connect each browser to the server. The `calls` table in SQLite is the signaling (ringing, accepted, ended). While a call is active the server hands each person's audio and video to the other person (`CallRelay` in `calling.py`).

## Modes
| Mode | Video | Frame rate |
|---|---|---|
| Low Data | 240p | about 10-15 FPS |
| Balanced | 360p | about 15-20 FPS |
| Clear | 480p | about 24 FPS |

Audio-only is available during a video call. If your network indicator turns red, the app offers Low Data, then Audio only. Clear video cannot be guaranteed on extremely weak internet.

## Honest limits
- Calls go through the server (not direct phone-to-phone), because streamlit-webrtc connects a browser to the server. So calling needs one server instance and uses server bandwidth.
- Bitrate: the browser's built-in WebRTC congestion control adapts it automatically. streamlit-webrtc cannot set a fixed bitrate cap, so resolution and FPS limits are the main saving.
- Files are stored inside SQLite (up to 50 MB each) and are deleted with their message. Very large files make the database and the page slower, so keep to photos, short videos and documents. Videos only play inline if the browser supports the format (MP4/WebM); other formats can still be saved with Open / Save.
- "Left the chat" is detected by a 30-second timer, so if someone just closes the browser, their messages are removed about 30 seconds later.
- Refreshing the browser page logs you out (sessions are kept on the server, tied to the open tab).
- No sounds are played by the app. The only audio is the other person's voice during a call.
