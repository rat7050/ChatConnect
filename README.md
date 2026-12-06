# ChatConnect

A private one-to-one messaging and audio/video calling project. The browser app is served by Flask and has a responsive WhatsApp Web-inspired layout.

## Files

- `app.py` - Flask routes for sign-in, profiles, contacts, conversations, files, and reactions.
- `templates/index.html`, `static/` - responsive browser interface and client-side interactions.
- `database.py` - SQLite schema, password hashing, and login sessions.
- `messaging.py` - encrypted messages and files, stickers, reactions, disappearing-message rules, and presence.
- `calling.py` - call signaling and media relay helpers.

## Install and run

Python 3.10+ is required.

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. The SQLite database and encryption key are created automatically. Set `CHATCONNECT_DB` to change the database location; `CHATCONNECT_KEYFILE` can set a separate key path. Keep the key file private and backed up with the database.

To expose the app on a network, set `HOST=0.0.0.0` and `PORT` as needed. Use HTTPS in production; camera and microphone access in browsers requires localhost or a secure connection.

## Use

Create an account with a display name, a 3-20 character username, and a password of at least 8 characters. Search for a username to start a conversation. The interface supports text, emoji, stickers, file attachments (up to 50 MB each), replies, reactions, profile photos, and light/dark appearance. Your own text messages can be edited for five minutes after sending; files, stickers, and other people's messages cannot be edited. Status stories support photos and videos up to the configured attachment limit, are shared with existing chat contacts, expire after 24 hours, and can receive private replies and likes.

Messages are marked as seen when the recipient opens the conversation. Viewed messages are removed when either person leaves the chat; unseen messages remain available for offline delivery. Files and reactions are removed with their messages.

The chat list and conversation header show whether a user is online and when their current online session started. While composing a message, the other participant sees a temporary typing indicator. You can delete your own messages from their message actions; attached files and reactions are deleted with them. Local installs support attachments up to 50 MB; Vercel supports attachments up to 18 MB using chunked uploads.

Audio/video calls use browser WebRTC with database-backed signaling. Media travels directly between the two browsers; the Flask server does not relay call audio or video. Calls require HTTPS and microphone/camera permission. STUN is configured by default; a TURN server may be needed on restrictive networks.

## Network settings

Set optional STUN/TURN configuration with environment variables:

```powershell
$env:STUN_URLS = "stun:stun.l.google.com:19302"
$env:TURN_URLS = "turn:your.host:3478,turns:your.host:5349"
$env:TURN_USERNAME = "your-username"
$env:TURN_CREDENTIAL = "your-password"
```

Never commit real credentials. TURN settings are passed to authenticated browsers for WebRTC; prefer short-lived TURN credentials from your provider.

## Deployment notes

- Use HTTPS for a public deployment and set a strong, private `SECRET_KEY` only if you later enable Flask-managed sessions; the current login tokens are stored server-side.
- Use a persistent disk for the SQLite database and encryption key, and run a single app instance.
- Use a reverse proxy for TLS and set `HOST=0.0.0.0` plus the platform-provided `PORT`.
- Browser calls use the persistent database for signaling. Configure TURN credentials in Vercel for reliable calls across restrictive networks.

### Vercel deployment

Import this repository into Vercel and deploy with the default Python/Flask settings. Vercel detects the Flask app in `app.py`; static assets are in `public/static`.

Vercel requires a persistent database and `CHATCONNECT_ENCRYPTION_KEY`. The app supports either PostgreSQL (`DATABASE_URL`) or Firebase Realtime Database (`FIREBASE_DATABASE_URL`). If both database URLs are set, Firebase is selected. When Firebase is not configured, PostgreSQL stores accounts, sessions, conversations, messages, stories, and call signaling; realtime browser updates fall back to polling.

Choose one database setup:

- **Neon/PostgreSQL:** connect a Neon database and add its connection string as `DATABASE_URL` in the Vercel environment. Do not set `FIREBASE_DATABASE_URL` if you want PostgreSQL selected.
- **Firebase:** create a Firebase project and Realtime Database, and deploy `database.rules.json` to it. Add `FIREBASE_DATABASE_URL`, `FIREBASE_PROJECT_ID`, and the complete service account JSON as `FIREBASE_SERVICE_ACCOUNT_JSON`. Register a Firebase web app and add `FIREBASE_WEB_API_KEY` and `FIREBASE_APP_ID`; `FIREBASE_AUTH_DOMAIN` is optional and defaults to `<project-id>.firebaseapp.com`.

Add `CHATCONNECT_ENCRYPTION_KEY` as a Vercel secret containing exactly 64 hexadecimal characters. Generate one with `python -c "import secrets; print(secrets.token_hex(32))"`. Set the variables in the environment used by the deployment (Production, Preview, or Development), then redeploy. Keep the encryption key backed up and unchanged; encrypted messages and files cannot be decrypted with a different key. Passwords remain scrypt-hashed.

Vercel runs the configured daily story cleanup job. Expired stories are excluded and purged whenever the story list or media is requested; the scheduled cleanup also removes expired media when nobody opens the app.

The existing local SQLite database is not imported automatically. Existing local accounts and data will not appear in the selected Vercel database unless they are deliberately migrated. Vercel's request-body limits may also be lower than the app's 50 MB attachment limit.
