(() => {
  const config = window.CHATCONNECT;
  const shell = document.getElementById("app-shell");
  const list = document.getElementById("contact-list");
  const search = document.getElementById("contact-search");
  const searchWrap = document.querySelector(".search-wrap");
  const welcome = document.getElementById("welcome-screen");
  const chatScreen = document.getElementById("chat-screen");
  const chatSubtitle = document.getElementById("peer-handle");
  const messageArea = document.getElementById("message-area");
  const input = document.getElementById("message-input");
  const sendButton = document.querySelector(".send-button");
  const contextBar = document.getElementById("composer-context");
  const emojiPanel = document.getElementById("emoji-panel");
  const toastNode = document.getElementById("toast");
  const modal = document.getElementById("profile-modal");
  const dayFormatter = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" });
  const timeFormatter = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
  let contacts = [];
  let activePeer = null;
  let currentMessages = [];
  let replyTo = null;
  let pendingFiles = [];
  let activeFilter = "all";
  let searchTimer;
  let toastTimer;
  let emojiTab = "emoji";
  let sendingMessage = false;
  const messageQueue = [];
  let conversationRefreshVersion = 0;
  const refreshingConversations = new Set();
  let typingPeerId = null;
  let typingUntil = 0;
  let lastTypingSentAt = 0;
  let peerIsTyping = false;
  let typingTimer;
  let presenceHeartbeatBusy = false;
  let lastPresenceHeartbeatError = "";
  let peerStatusPolling = false;
  let lastPeerStatusError = "";

  const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
  const avatarColors = ["#d9eee0", "#dce9f4", "#f0e5d7", "#e7e0f2", "#f2e1e4", "#e5eccf"];
  const avatarInk = ["#347d5f", "#397298", "#967044", "#765e9b", "#9c6470", "#687d3b"];

  function initials(name) {
    return [...(name || "?").trim()][0]?.toUpperCase() || "?";
  }

  function avatarHtml(name, username, className = "avatar") {
    let hash = 0;
    for (const char of (username || name || "?")) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
    const colorIndex = hash % avatarColors.length;
    return `<span class="${className}" style="background:${avatarColors[colorIndex]};color:${avatarInk[colorIndex]}">${escapeHtml(initials(name))}</span>`;
  }

  async function api(url, options = {}) {
    const { timeoutMs, ...requestOptions } = options;
    const headers = new Headers(options.headers || {});
    headers.set("X-CSRF-Token", config.csrf);
    const controller = timeoutMs ? new AbortController() : null;
    const timeout = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    let response;
    let result;
    try {
      response = await fetch(url, {
        credentials: "same-origin",
        ...requestOptions,
        headers,
        ...(controller ? { signal: controller.signal } : {}),
      });
      result = response.status === 204 ? {} : await response.json();
    } finally {
      if (timeout !== null) clearTimeout(timeout);
    }
    if (response.status === 401) {
      window.location.reload();
      throw new Error("Please log in again.");
    }
    if (!response.ok) {
      const fallback = response.status === 413
        ? `Files must be ${Math.round((config.maxFileBytes || 0) / (1024 * 1024))} MB or smaller.`
        : "Something went wrong.";
      const error = new Error(result.error || fallback);
      error.status = response.status;
      throw error;
    }
    return result;
  }

  function toast(message) {
    toastNode.textContent = message;
    toastNode.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastNode.classList.remove("show"), 2800);
  }

  function loadProfileAvatar() {
    if (!config.hasAvatar) return;
    const image = new Image();
    image.alt = "Profile photo";
    image.onload = () => {
      ["rail-avatar", "profile-avatar"].forEach((id) => {
        const avatar = document.getElementById(id);
        if (avatar) avatar.replaceChildren(image.cloneNode());
      });
    };
    image.src = `/api/avatar/${encodeURIComponent(config.userId)}`;
  }

  function readableDate(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const today = new Date();
    const yesterday = new Date();
    yesterday.setDate(today.getDate() - 1);
    if (date.toDateString() === today.toDateString()) return timeFormatter.format(date);
    if (date.toDateString() === yesterday.toDateString()) return "Yesterday";
    return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(date);
  }

  function onlineSince(value) {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : timeFormatter.format(date);
  }

  function lastSeenAt(value) {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat(undefined, {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
    }).format(date);
  }

  function filteredContacts() {
    return contacts.filter((contact) => {
      if (activeFilter === "unread" && !contact.unread) return false;
      if (activeFilter === "people" && !contact.is_contact) return false;
      return true;
    });
  }

  function renderContacts() {
    const visible = filteredContacts();
    if (!visible.length) {
      const isSearch = Boolean(search.value.trim());
      const text = isSearch ? "No usernames matched. Check the spelling and try again."
        : activeFilter === "unread" ? "You're all caught up. No unread messages."
          : activeFilter === "people" ? "No conversations yet. Search for someone to say hello."
            : "No chats yet. Search for a username to start a conversation.";
      list.innerHTML = `<div class="contact-empty"><span>✳</span>${escapeHtml(text)}</div>`;
      return;
    }
    list.innerHTML = visible.map((contact) => {
      const name = contact.display_name || contact.username;
      const preview = contact.last_preview || (contact.is_contact ? "Start a conversation" : `@${contact.username} · tap to chat`);
      const selected = activePeer?.id === contact.id ? " active" : "";
      const unread = Number(contact.unread) > 0
        ? `<span class="unread-badge">${Number(contact.unread) > 99 ? "99+" : Number(contact.unread)}</span>` : "";
      const online = Boolean(contact.online);
      const onlineLabel = online
        ? `Online${onlineSince(contact.online_since) ? ` since ${onlineSince(contact.online_since)}` : ""}`
        : `Offline${lastSeenAt(contact.status_last_seen) ? ` · Last online ${lastSeenAt(contact.status_last_seen)}` : ""}`;
      return `<button class="contact-row${selected}" data-peer-id="${escapeHtml(contact.id)}">
        <span class="contact-avatar-wrap">${avatarHtml(name, contact.username)}<span class="online-indicator${online ? " online" : ""}" title="${escapeHtml(onlineLabel)}"></span></span>
        <span class="contact-info">
          <span class="contact-main"><span class="contact-name">${escapeHtml(name)}</span><time class="contact-time">${escapeHtml(readableDate(contact.last_at))}</time></span>
          <span class="contact-preview-row"><span class="contact-preview">${escapeHtml(preview)}</span>${unread}</span>
        </span>
      </button>`;
    }).join("");
  }

  async function loadContacts() {
    try {
      const params = new URLSearchParams();
      if (search.value.trim()) params.set("q", search.value.trim());
      contacts = await api(`/api/contacts?${params}`);
      renderContacts();
    } catch (error) {
      toast(error.message);
    }
  }

  async function deleteMessage(messageId) {
    if (!window.confirm("Delete this message?")) return;
    try {
      await api(`/api/messages/${encodeURIComponent(messageId)}`, { method: "DELETE" });
      if (replyTo?.id === messageId) closeReply();
      await refreshConversation();
      await loadContacts();
    } catch (error) {
      toast(error.message);
    }
  }

  function closeReply() {
    replyTo = null;
    contextBar.classList.add("hidden");
    contextBar.replaceChildren();
  }

  function updatePeerStatus(peerStatus) {
    if (!activePeer) return;
    const typing = Boolean(peerStatus?.typing);
    const online = Boolean(peerStatus?.online);
    peerIsTyping = typing;
    const since = onlineSince(peerStatus?.online_since);
    const lastSeen = lastSeenAt(peerStatus?.last_seen);
    chatSubtitle.textContent = typing
      ? "typing…"
      : online
        ? `Online${since ? ` since ${since}` : ""}`
        : `Offline${lastSeen ? ` · Last online ${lastSeen}` : ""}`;
    chatSubtitle.classList.toggle("typing", typing);
    chatSubtitle.classList.toggle("online", online && !typing);
    renderTypingIndicator();
  }

  function renderTypingIndicator() {
    const indicator = messageArea.querySelector("#typing-indicator");
    if (!activePeer || !peerIsTyping) {
      indicator?.remove();
      return;
    }
    if (indicator) return;
    const nearBottom = messageArea.scrollHeight - messageArea.scrollTop - messageArea.clientHeight < 110;
    const peerName = activePeer.display_name || activePeer.username;
    const avatar = avatarHtml(peerName, activePeer.username, "avatar typing-avatar");
    messageArea.insertAdjacentHTML("beforeend", `
      <div class="typing-row" id="typing-indicator" role="status" aria-label="${escapeHtml(peerName)} is typing">
        ${avatar}
        <span class="typing-bubble" aria-hidden="true">
          <span class="typing-dot"></span><span class="typing-dot"></span><span class="typing-dot"></span>
        </span>
      </div>`);
    if (nearBottom) messageArea.scrollTop = messageArea.scrollHeight;
  }

  async function refreshPeerStatus() {
    if (!activePeer || peerStatusPolling) return;
    const peerId = activePeer.id;
    peerStatusPolling = true;
    try {
      const peerStatus = await api(`/api/presence/${encodeURIComponent(peerId)}`);
      if (activePeer?.id === peerId) updatePeerStatus(peerStatus);
      lastPeerStatusError = "";
    } catch (error) {
      if (activePeer?.id === peerId && error.message !== lastPeerStatusError) {
        lastPeerStatusError = error.message;
        toast(error.message);
      }
    } finally {
      peerStatusPolling = false;
    }
  }

  async function updateTypingStatus(peerId, typing) {
    try {
      await api("/api/presence", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ peer_id: peerId, typing }),
      });
    } catch (error) {
      if (activePeer?.id === peerId) toast(error.message);
    }
  }

  function stopTyping(peerId = activePeer?.id) {
    typingUntil = 0;
    clearTimeout(typingTimer);
    if (peerId && typingPeerId === peerId) {
      typingPeerId = null;
      void updateTypingStatus(peerId, false);
    }
  }

  function announceTyping() {
    if (!activePeer) return;
    const peerId = activePeer.id;
    const now = Date.now();
    typingUntil = now + 3000;
    if (typingPeerId !== peerId || now - lastTypingSentAt >= 1000) {
      typingPeerId = peerId;
      lastTypingSentAt = now;
      void updateTypingStatus(peerId, true);
    }
    clearTimeout(typingTimer);
    typingTimer = setTimeout(() => {
      if (activePeer?.id === peerId && Date.now() >= typingUntil) stopTyping(peerId);
    }, 3200);
  }

  async function sendPresenceHeartbeat() {
    if (presenceHeartbeatBusy) return;
    presenceHeartbeatBusy = true;
    try {
      await api("/api/presence", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          peer_id: activePeer?.id || null,
          typing: Boolean(activePeer && typingUntil > Date.now()),
        }),
      });
      lastPresenceHeartbeatError = "";
    } catch (error) {
      if (error.message !== lastPresenceHeartbeatError) {
        lastPresenceHeartbeatError = error.message;
        toast(error.message);
      }
    } finally {
      presenceHeartbeatBusy = false;
    }
  }

  function setReply(message) {
    const senderName = message.sender_id === config.userId
      ? "You" : (activePeer.display_name || activePeer.username);
    let preview = message.body || "";
    if (message.kind === "file") preview = `📎 ${message.file_name || "File"}`;
    if (message.kind === "sticker") {
      const sticker = config.stickers.find((item) => item.id === message.body);
      preview = sticker ? `${sticker.emoji} ${sticker.label}` : "Sticker";
    }
    replyTo = { id: message.id, sender: senderName, preview: preview.slice(0, 120) };
    contextBar.innerHTML = `<span><span class="context-author">Replying to ${escapeHtml(replyTo.sender)}</span>${escapeHtml(replyTo.preview)}</span><button class="context-close" type="button" aria-label="Cancel reply">×</button>`;
    contextBar.classList.remove("hidden");
    contextBar.querySelector(".context-close").addEventListener("click", closeReply);
    input.focus();
  }

  function messageDay(message) {
    const date = new Date(message.created_at);
    return Number.isNaN(date.getTime()) ? "" : date.toDateString();
  }

  function messagePreview(message) {
    if (message.kind === "file") return `📎 ${message.file_name || "File"}`;
    if (message.kind === "sticker") {
      return config.stickers.find((item) => item.id === message.body)?.emoji || "🎭";
    }
    return message.body || "";
  }

  function formatSize(size) {
    const bytes = Number(size) || 0;
    return bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function fileContent(message) {
    const url = `/api/files/${encodeURIComponent(message.id)}`;
    const mime = message.file_mime || "";
    let preview = "";
    if (["image/jpeg", "image/png", "image/webp", "image/gif"].includes(mime)) {
      preview = `<a href="${url}" target="_blank" rel="noopener"><img class="message-image" src="${url}" alt="${escapeHtml(message.file_name || "Shared image")}" loading="lazy"></a>`;
    } else if (["video/mp4", "video/ogg", "video/webm"].includes(mime)) {
      preview = `<video class="message-video" src="${url}" controls preload="metadata"></video>`;
    } else if (["audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "audio/webm"].includes(mime)) {
      preview = `<audio class="message-audio" src="${url}" controls preload="metadata"></audio>`;
    }
    const isImage = mime.startsWith("image/");
    return `${preview}<div class="file-card"><span class="file-symbol">${isImage ? "▧" : "↗"}</span><span class="file-meta"><span class="file-name">${escapeHtml(message.file_name || "File")}</span><span class="file-size">${escapeHtml(formatSize(message.file_size))}</span></span><a class="file-download" href="${url}?download=1" aria-label="Download file">↓</a></div>`;
  }

  function reactionMarkup(message) {
    const info = message.reactions || { counts: {}, by_user: {} };
    const items = Object.entries(info.counts || {});
    if (!items.length) return "";
    return `<div class="reaction-line">${items.map(([emoji, count]) => {
      const mine = info.by_user?.[config.userId] === emoji;
      return `<button class="reaction-chip${mine ? " mine-reaction" : ""}" data-react-message="${escapeHtml(message.id)}" data-emoji="${escapeHtml(emoji)}">${escapeHtml(emoji)} ${count}</button>`;
    }).join("")}</div>`;
  }

  function renderMessage(message) {
    const mine = message.sender_id === config.userId;
    const rowClass = mine ? "message-row mine" : "message-row";
    const time = timeFormatter.format(new Date(message.created_at));
    const read = Boolean(message.viewed_at);
    const ticks = mine ? `<span class="message-ticks${read ? " seen" : ""}" title="${read ? "Seen" : message.status === "delivered" ? "Delivered" : "Sent"}">${read || message.status === "delivered" ? "✓✓" : "✓"}</span>` : "";
    let quote = "";
    if (message.reply_to_id) {
      const originalAuthor = message.reply_sender_id === config.userId ? "You"
        : message.reply_sender_id ? (activePeer.display_name || activePeer.username) : "Unavailable";
      quote = `<div class="reply-quote"><strong>${escapeHtml(originalAuthor)}</strong>${escapeHtml(message.reply_preview || "Message is no longer available.")}</div>`;
    }
    let body;
    if (message.kind === "file") body = fileContent(message);
    else if (message.kind === "sticker") {
      const sticker = config.stickers.find((item) => item.id === message.body);
      body = `<span class="sticker-message">${escapeHtml(sticker?.emoji || "🎭")}</span>`;
    } else body = escapeHtml(message.body || "");

    return `<article class="${rowClass}" data-message-id="${escapeHtml(message.id)}">
      <div class="message-content"><div class="bubble">${quote}<div class="message-body">${body}</div><span class="bubble-meta">${escapeHtml(time)}${ticks}</span></div>
      ${reactionMarkup(message)}
      <div class="message-actions"><button class="message-action" data-reply-message="${escapeHtml(message.id)}">↩ Reply</button><button class="message-action" data-open-reactions="${escapeHtml(message.id)}">☺ React</button>${mine ? `<button class="message-action message-delete-action" data-delete-message="${escapeHtml(message.id)}">🗑 Delete</button>` : ""}</div></div>
    </article>`;
  }

  function renderMessages(messages, shouldScroll = false) {
    const nearBottom = messageArea.scrollHeight - messageArea.scrollTop - messageArea.clientHeight < 110;
    currentMessages = messages;
    if (!messages.length) {
      messageArea.innerHTML = `<div class="empty-conversation"><strong>A good chat starts with hello.</strong>Send a message, emoji, or little sticker.</div>`;
      renderTypingIndicator();
      return;
    }
    let previousDay = null;
    let html = "";
    for (const message of messages.slice(-40)) {
      const day = messageDay(message);
      if (day !== previousDay) {
        const label = day ? dayFormatter.format(new Date(message.created_at)) : "";
        html += `<div class="day-separator"><span>${escapeHtml(label)}</span></div>`;
        previousDay = day;
      }
      html += renderMessage(message);
    }
    messageArea.innerHTML = html;
    renderTypingIndicator();
    if (shouldScroll || nearBottom) messageArea.scrollTop = messageArea.scrollHeight;
  }

  async function refreshConversation(scroll = false) {
    if (!activePeer) return;
    const currentId = activePeer.id;
    if (refreshingConversations.has(currentId)) return;
    refreshingConversations.add(currentId);
    const refreshVersion = ++conversationRefreshVersion;
    try {
      const result = await api(`/api/conversations/${encodeURIComponent(currentId)}/open`, { method: "POST" });
      if (activePeer?.id === currentId && refreshVersion === conversationRefreshVersion) {
        updatePeerStatus(result.peer_status);
        renderMessages(result.messages, scroll);
        if (scroll) await loadContacts();
      }
    } catch (error) {
      if (activePeer?.id === currentId && refreshVersion === conversationRefreshVersion) toast(error.message);
    } finally {
      refreshingConversations.delete(currentId);
    }
  }

  async function openChat(peer) {
    if (activePeer?.id === peer.id) return;
    if (activePeer) {
      const previousId = activePeer.id;
      stopTyping(previousId);
      activePeer = null;
      try {
        await api(`/api/conversations/${encodeURIComponent(previousId)}/leave`, { method: "POST" });
      } catch (error) {
        toast(error.message);
      }
    }
    activePeer = peer;
    typingUntil = 0;
    typingPeerId = null;
    lastTypingSentAt = 0;
    peerIsTyping = false;
    renderTypingIndicator();
    lastPeerStatusError = "";
    chatSubtitle.textContent = "Offline";
    chatSubtitle.classList.remove("typing");
    chatSubtitle.classList.remove("online");
    closeReply();
    emojiPanel.classList.add("hidden");
    shell.classList.add("chat-open");
    welcome.classList.add("hidden");
    chatScreen.classList.remove("hidden");
    const name = peer.display_name || peer.username;
    document.getElementById("peer-name").textContent = name;
    document.getElementById("peer-handle").textContent = `@${peer.username}`;
    document.getElementById("peer-avatar").textContent = initials(name);
    let hash = 0;
    for (const char of peer.username) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
    document.getElementById("peer-avatar").style.background = avatarColors[hash % avatarColors.length];
    document.getElementById("peer-avatar").style.color = avatarInk[hash % avatarInk.length];
    await refreshConversation(true);
    input.focus();
  }

  function closeChat() {
    if (activePeer) {
      const peerId = activePeer.id;
      stopTyping(peerId);
      api(`/api/conversations/${encodeURIComponent(peerId)}/leave`, { method: "POST" })
        .then(loadContacts).catch((error) => toast(error.message));
    }
    activePeer = null;
    peerIsTyping = false;
    renderTypingIndicator();
    currentMessages = [];
    closeReply();
    emojiPanel.classList.add("hidden");
    shell.classList.remove("chat-open");
    welcome.classList.remove("hidden");
    chatScreen.classList.add("hidden");
  }

  async function sendReaction(messageId, emoji) {
    const message = currentMessages.find((item) => item.id === messageId);
    const selected = message?.reactions?.by_user?.[config.userId];
    try {
      await api(`/api/messages/${encodeURIComponent(messageId)}/reaction`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ emoji: selected === emoji ? null : emoji }),
      });
      emojiPanel.classList.add("hidden");
      await refreshConversation();
    } catch (error) {
      toast(error.message);
    }
  }

  function buildEmojiPanel() {
    const isSticker = emojiTab === "stickers";
    const choices = isSticker
      ? config.stickers.map((sticker) => `<button class="sticker-choice" data-send-sticker="${escapeHtml(sticker.id)}"><span>${escapeHtml(sticker.emoji)}</span><span>${escapeHtml(sticker.label)}</span></button>`).join("")
      : config.quickEmoji.map((emoji) => `<button class="emoji-choice" data-insert-emoji="${escapeHtml(emoji)}">${escapeHtml(emoji)}</button>`).join("");
    emojiPanel.innerHTML = `<div class="emoji-tabs"><button class="emoji-tab${isSticker ? "" : " active"}" data-emoji-tab="emoji">Emoji</button><button class="emoji-tab${isSticker ? " active" : ""}" data-emoji-tab="stickers">Stickers</button></div><div class="emoji-grid${isSticker ? " sticker-grid" : ""}">${choices}</div>`;
  }

  function renderAttachments() {
    const preview = document.getElementById("attachment-preview");
    preview.innerHTML = pendingFiles.map((file, index) => `<span class="attachment-pill"><span>📎 ${escapeHtml(file.name)}</span><button type="button" data-remove-file="${index}" aria-label="Remove ${escapeHtml(file.name)}">×</button></span>`).join("");
    preview.classList.toggle("hidden", !pendingFiles.length);
  }

  async function uploadFile(peerId, file, replyToId) {
    let uploadId;
    try {
      const upload = await api(`/api/conversations/${encodeURIComponent(peerId)}/uploads`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: file.name,
          mime: file.type || "application/octet-stream",
          size: file.size,
          reply_to_id: replyToId || null,
        }),
      });
      uploadId = upload.upload_id;
      const chunkSize = Number(upload.chunk_size);
      if (!chunkSize) throw new Error("The server returned an invalid upload chunk size.");
      for (let offset = 0, index = 0; offset < file.size; offset += chunkSize, index += 1) {
        await api(`/api/uploads/${encodeURIComponent(uploadId)}/${index}`, {
          method: "PUT",
          headers: { "Content-Type": "application/octet-stream" },
          body: file.slice(offset, offset + chunkSize),
        });
      }
      await api(`/api/uploads/${encodeURIComponent(uploadId)}/complete`, { method: "POST" });
    } catch (error) {
      if (uploadId) {
        try {
          await api(`/api/uploads/${encodeURIComponent(uploadId)}`, { method: "DELETE" });
        } catch (cleanupError) {
          throw new Error(`${error.message} Temporary upload cleanup failed: ${cleanupError.message}`);
        }
      }
      throw error;
    }
  }

  function restoreUnsentMessage(message, restoreText, unsentFiles) {
    if (activePeer?.id !== message.peerId) return;
    if (restoreText) {
      input.value = [message.text, input.value].filter(Boolean).join("\n");
      input.dispatchEvent(new Event("input"));
    }
    if (unsentFiles.length) {
      const currentFiles = new Set(pendingFiles);
      pendingFiles = [...unsentFiles.filter((file) => !currentFiles.has(file)), ...pendingFiles];
      renderAttachments();
    }
    if (message.replyToId && !replyTo) {
      const original = currentMessages.find((item) => item.id === message.replyToId);
      if (original) setReply(original);
    }
  }

  async function deliverMessage(message) {
    let textSent = !message.text;
    const sentFiles = new Set();
    try {
      if (message.text) {
        const payload = new FormData();
        payload.append("text", message.text);
        payload.append("client_message_id", message.clientMessageId);
        if (message.replyToId) payload.append("reply_to_id", message.replyToId);
        const result = await sendTextWithRetry(message, payload);
        textSent = Boolean(result.text_sent);
        if (!textSent) throw new Error(result.errors?.join(" · ") || "The message could not be sent.");
      }

      const errors = [];
      for (const file of message.files) {
        try {
          await uploadFile(message.peerId, file, message.replyToId);
          sentFiles.add(file);
        } catch (error) {
          errors.push(`${file.name}: ${error.message}`);
        }
      }
      if (errors.length) toast(errors.join(" · "));

      const unsentFiles = message.files.filter((file) => !sentFiles.has(file));
      restoreUnsentMessage(message, false, unsentFiles);
      if ((textSent || sentFiles.size) && activePeer?.id === message.peerId) {
        await refreshConversation(true);
      }
    } catch (error) {
      toast(error.message);
      restoreUnsentMessage(message, !textSent, message.files.filter((file) => !sentFiles.has(file)));
      if (activePeer?.id === message.peerId) await refreshConversation();
    }
  }

  function isRetryableMessageError(error) {
    return error.name === "TypeError" || error.name === "AbortError"
      || [408, 425, 429].includes(error.status) || error.status >= 500;
  }

  function createClientMessageId() {
    if (window.crypto.randomUUID) return window.crypto.randomUUID();
    const bytes = window.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = [...bytes].map((value) => value.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  async function sendTextWithRetry(message, payload) {
    const maxRetries = 7;
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await api(
          `/api/conversations/${encodeURIComponent(message.peerId)}/messages`,
          { method: "POST", body: payload, timeoutMs: 20000 },
        );
      } catch (error) {
        if (!isRetryableMessageError(error) || attempt >= maxRetries) throw error;
        toast(navigator.onLine
          ? `Connection is slow. Retrying message… (${attempt + 1}/${maxRetries})`
          : "You're offline. The message will retry when you reconnect.");
        await new Promise((resolve) => {
          let timer;
          const retry = () => {
            clearTimeout(timer);
            window.removeEventListener("online", retry);
            resolve();
          };
          timer = setTimeout(retry, Math.min(1000 * (2 ** attempt), 15000));
          window.addEventListener("online", retry, { once: true });
        });
      }
    }
  }

  async function sendQueuedMessages() {
    if (sendingMessage) return;
    sendingMessage = true;
    sendButton.setAttribute("aria-busy", "true");
    try {
      while (messageQueue.length) {
        await deliverMessage(messageQueue.shift());
      }
    } finally {
      sendingMessage = false;
      sendButton.removeAttribute("aria-busy");
      if (messageQueue.length) void sendQueuedMessages();
    }
  }

  function submitMessage(event) {
    event.preventDefault();
    if (!activePeer) return;
    const text = input.value.trim();
    if (!text && !pendingFiles.length) return;
    stopTyping(activePeer.id);
    const message = {
      peerId: activePeer.id,
      text,
      files: [...pendingFiles],
      replyToId: replyTo?.id,
      clientMessageId: createClientMessageId(),
    };
    messageQueue.push(message);

    input.value = "";
    input.style.height = "36px";
    pendingFiles = pendingFiles.filter((file) => !message.files.includes(file));
    renderAttachments();
    if (replyTo?.id === message.replyToId) closeReply();
    void sendQueuedMessages();
  }

  async function saveProfile(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    try {
      await api("/api/profile", { method: "POST", body: data });
      config.displayName = data.get("name");
      if (data.get("avatar")?.size) config.hasAvatar = true;
      const letter = initials(config.displayName);
      const railAvatar = document.getElementById("rail-avatar");
      const profileAvatar = document.getElementById("profile-avatar");
      if (railAvatar) railAvatar.textContent = letter;
      if (profileAvatar) profileAvatar.textContent = letter;
      loadProfileAvatar();
      modal.classList.add("hidden");
      toast("Profile saved.");
    } catch (error) {
      toast(error.message);
    }
  }

  list.addEventListener("click", (event) => {
    const row = event.target.closest("[data-peer-id]");
    if (!row) return;
    const peer = contacts.find((contact) => contact.id === row.dataset.peerId);
    if (peer) openChat(peer);
  });

  messageArea.addEventListener("click", (event) => {
    const deleteButton = event.target.closest("[data-delete-message]");
    if (deleteButton) {
      deleteMessage(deleteButton.dataset.deleteMessage);
      return;
    }
    const replyButton = event.target.closest("[data-reply-message]");
    if (replyButton) {
      const message = currentMessages.find((item) => item.id === replyButton.dataset.replyMessage);
      if (message) setReply(message);
      return;
    }
    const reactButton = event.target.closest("[data-react-message]");
    if (reactButton) {
      sendReaction(reactButton.dataset.reactMessage, reactButton.dataset.emoji);
      return;
    }
    const reactionTarget = event.target.closest("[data-open-reactions]");
    if (reactionTarget) {
      emojiTab = "emoji";
      buildEmojiPanel();
      emojiPanel.classList.remove("hidden");
      emojiPanel.dataset.targetMessage = reactionTarget.dataset.openReactions;
    }
  });

  emojiPanel.addEventListener("click", (event) => {
    const tab = event.target.closest("[data-emoji-tab]");
    if (tab) {
      emojiTab = tab.dataset.emojiTab;
      buildEmojiPanel();
      return;
    }
    const sticker = event.target.closest("[data-send-sticker]");
    if (sticker) {
      sendSticker(sticker.dataset.sendSticker);
      emojiPanel.classList.add("hidden");
      return;
    }
    const emoji = event.target.closest("[data-insert-emoji]");
    if (emoji) {
      const targetId = emojiPanel.dataset.targetMessage;
      if (targetId) {
        emojiPanel.dataset.targetMessage = "";
        sendReaction(targetId, emoji.dataset.insertEmoji);
      } else {
        input.value += emoji.dataset.insertEmoji;
        input.focus();
        input.dispatchEvent(new Event("input"));
      }
    }
  });

  async function sendSticker(stickerId) {
    if (!activePeer) return;
    try {
      await api(`/api/conversations/${encodeURIComponent(activePeer.id)}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sticker_id: stickerId }),
      });
      await refreshConversation(true);
    } catch (error) {
      toast(error.message);
    }
  }

  document.getElementById("message-form").addEventListener("submit", submitMessage);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      document.getElementById("message-form").requestSubmit();
    }
  });
  input.addEventListener("input", () => {
    input.style.height = "36px";
    input.style.height = `${Math.min(input.scrollHeight, 115)}px`;
    if (input.value.trim()) announceTyping();
    else stopTyping();
  });
  input.addEventListener("blur", () => stopTyping());
  document.getElementById("attach-button").addEventListener("click", () => document.getElementById("file-input").click());
  document.getElementById("file-input").addEventListener("change", (event) => {
    const maxFileBytes = Number(config.maxFileBytes) || 0;
    const accepted = [...event.target.files].filter((file) => file.size <= maxFileBytes);
    if (accepted.length !== event.target.files.length) {
      toast(`Files must be ${Math.round(maxFileBytes / (1024 * 1024))} MB or smaller.`);
    }
    pendingFiles = [...pendingFiles, ...accepted];
    event.target.value = "";
    renderAttachments();
  });
  document.getElementById("attachment-preview").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-file]");
    if (!button) return;
    pendingFiles.splice(Number(button.dataset.removeFile), 1);
    renderAttachments();
  });
  document.getElementById("emoji-toggle").addEventListener("click", () => {
    emojiTab = "emoji";
    emojiPanel.dataset.targetMessage = "";
    buildEmojiPanel();
    emojiPanel.classList.toggle("hidden");
  });
  search.addEventListener("input", () => {
    searchWrap.classList.toggle("has-value", Boolean(search.value));
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadContacts, 220);
  });
  document.getElementById("search-clear").addEventListener("click", () => {
    search.value = "";
    searchWrap.classList.remove("has-value");
    loadContacts();
  });
  function focusContactSearch() {
    search.focus();
    search.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  document.querySelectorAll("[data-filter]").forEach((button) => button.addEventListener("click", () => {
    activeFilter = button.dataset.filter;
    document.querySelectorAll("[data-filter]").forEach((item) => item.classList.toggle("selected", item === button));
    renderContacts();
  }));
  document.querySelector('.nav-button[aria-label="Search people"]').addEventListener("click", focusContactSearch);
  document.getElementById("new-chat").addEventListener("click", focusContactSearch);
  document.getElementById("rail-profile").addEventListener("click", () => modal.classList.remove("hidden"));
  document.getElementById("profile-menu").addEventListener("click", () => modal.classList.remove("hidden"));
  document.querySelectorAll("[data-close-modal]").forEach((button) => button.addEventListener("click", () => modal.classList.add("hidden")));
  modal.addEventListener("click", (event) => {
    if (event.target === modal) modal.classList.add("hidden");
  });
  document.getElementById("profile-form").addEventListener("submit", saveProfile);
  document.getElementById("avatar-input").addEventListener("change", (event) => {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      toast("Profile photos must be 5 MB or smaller.");
      event.target.value = "";
      return;
    }
    const image = document.createElement("img");
    image.src = URL.createObjectURL(file);
    const avatar = document.getElementById("profile-avatar");
    avatar.replaceChildren(image);
  });
  document.getElementById("theme-toggle").addEventListener("change", async (event) => {
    document.body.classList.toggle("dark", event.target.checked);
    const data = new FormData();
    data.append("theme", event.target.checked ? "dark" : "light");
    try {
      await api("/api/profile", { method: "POST", body: data });
    } catch (error) {
      event.target.checked = !event.target.checked;
      document.body.classList.toggle("dark", event.target.checked);
      toast(error.message);
    }
  });
  document.getElementById("logout-button").addEventListener("click", async () => {
    try {
      if (activePeer) await api(`/api/conversations/${encodeURIComponent(activePeer.id)}/leave`, { method: "POST" });
      await api("/api/logout", { method: "POST" });
      window.location.reload();
    } catch (error) {
      toast(error.message);
    }
  });
  document.getElementById("back-to-list").addEventListener("click", closeChat);
  document.querySelector('.nav-button[aria-label="Exit chat"]').addEventListener("click", closeChat);
  document.querySelectorAll("[data-call]").forEach((button) => button.addEventListener("click", () => {
    if (!activePeer) {
      toast("Open a conversation to start a call.");
      return;
    }
    window.ChatConnectCalls.start(activePeer, button.dataset.call);
  }));
  document.getElementById("chat-more").addEventListener("click", () => {
    toast("Viewed messages disappear when either person leaves this conversation. Unread messages stay.");
  });

  window.addEventListener("pagehide", () => {
    if (!activePeer) return;
    fetch(`/api/conversations/${encodeURIComponent(activePeer.id)}/leave`, {
      method: "POST",
      keepalive: true,
      headers: { "X-CSRF-Token": config.csrf },
    }).catch(() => {});
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopTyping();
  });

  buildEmojiPanel();
  loadProfileAvatar();
  loadContacts();
  void sendPresenceHeartbeat();
  window.setInterval(() => {
    void sendPresenceHeartbeat();
  }, 10000);
  window.setInterval(() => {
    if (activePeer) void refreshConversation();
  }, 500);
  window.setInterval(() => {
    void loadContacts();
  }, 1500);
  window.setInterval(() => {
    if (activePeer) void refreshPeerStatus();
  }, 1500);
})();
