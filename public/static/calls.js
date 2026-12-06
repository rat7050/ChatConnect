(() => {
  const config = window.CHATCONNECT;
  const overlay = document.getElementById("call-overlay");
  const title = document.getElementById("call-title");
  const status = document.getElementById("call-status");
  const videoStage = document.getElementById("call-video-stage");
  const remoteVideo = document.getElementById("remote-video");
  const localVideo = document.getElementById("local-video");
  const acceptButton = document.getElementById("call-accept");
  const minimizeButton = document.getElementById("call-minimize");
  const enableMediaButton = document.getElementById("call-enable-media");
  const muteButton = document.getElementById("call-mute");
  const cameraButton = document.getElementById("call-camera");
  const endButton = document.getElementById("call-end");
  const toastNode = document.getElementById("toast");
  const remoteAudio = new Audio();
  remoteAudio.autoplay = true;
  let session = null;
  let polling = false;
  let lastPollError = "";
  let pollErrorToastTimer;

  async function api(url, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("X-CSRF-Token", config.csrf);
    const response = await fetch(url, {
      credentials: "same-origin",
      ...options,
      headers,
    });
    const result = response.status === 204 ? {} : await response.json().catch(() => ({}));
    if (response.status === 401) {
      window.location.reload();
      throw new Error("Please log in again.");
    }
    if (!response.ok) throw new Error(result.error || "The call request failed.");
    return result;
  }

  function setStatus(text) {
    status.textContent = text;
  }

  function setModalVisible(visible) {
    overlay.classList.toggle("hidden", !visible);
  }

  function setCallMinimized(minimized) {
    overlay.classList.toggle("call-minimized", minimized);
    overlay.setAttribute("aria-modal", String(!minimized));
    minimizeButton.textContent = minimized ? "Return to call" : "Chat during call";
    minimizeButton.setAttribute("aria-label", minimized ? "Return to call" : "Continue chatting during call");
  }

  function setCallButtons({ incoming = false, active = false, video = false } = {}) {
    acceptButton.classList.toggle("hidden", !incoming);
    minimizeButton.classList.toggle("hidden", !active);
    muteButton.classList.toggle("hidden", !active);
    cameraButton.classList.toggle("hidden", !active || !video);
    videoStage.classList.toggle("hidden", !video);
  }

  function clearSession() {
    if (session?.localStream) {
      session.localStream.getTracks().forEach((track) => track.stop());
    }
    if (session?.peerConnection) session.peerConnection.close();
    remoteVideo.srcObject = null;
    localVideo.srcObject = null;
    remoteAudio.srcObject = null;
    enableMediaButton.classList.add("hidden");
    session = null;
    setCallMinimized(false);
    setCallButtons();
    setModalVisible(false);
  }

  function showCall(peerName, kind, message) {
    title.textContent = `${kind === "video" ? "Video" : "Audio"} call with ${peerName}`;
    setStatus(message);
    setModalVisible(true);
  }

  function addRemoteCandidates(candidates) {
    if (!session) return;
    for (const candidate of candidates || []) {
      const key = JSON.stringify(candidate);
      if (session.remoteCandidateKeys.has(key)) continue;
      session.remoteCandidateKeys.add(key);
      session.pendingRemoteCandidates.push(candidate);
    }
    void flushRemoteCandidates();
  }

  async function flushRemoteCandidates() {
    if (!session?.peerConnection?.remoteDescription) return;
    while (session.pendingRemoteCandidates.length) {
      const candidate = session.pendingRemoteCandidates.shift();
      try {
        await session.peerConnection.addIceCandidate(candidate);
      } catch (error) {
        setStatus(`Network setup failed: ${error.message}`);
      }
    }
  }

  async function sendCandidate(candidate) {
    if (!session) return;
    session.pendingLocalCandidates.push(candidate);
    void sendCandidateQueue().catch((error) => setStatus(error.message));
  }

  function createPeerConnection() {
    const peerConnection = new RTCPeerConnection(config.rtcConfiguration);
    session.peerConnection = peerConnection;
    peerConnection.onicecandidate = (event) => {
      if (!event.candidate) return;
      void sendCandidate(event.candidate.toJSON()).catch((error) => setStatus(error.message));
    };
    peerConnection.ontrack = (event) => {
      const stream = event.streams[0] || new MediaStream([event.track]);
      if (session.kind === "video") {
        remoteVideo.srcObject = stream;
        void remoteVideo.play().then(() => enableMediaButton.classList.add("hidden")).catch(() => {
          enableMediaButton.classList.remove("hidden");
          setStatus("Playback was blocked. Tap Enable call media to continue.");
        });
      } else {
        remoteAudio.srcObject = stream;
        void remoteAudio.play().then(() => enableMediaButton.classList.add("hidden")).catch(() => {
          enableMediaButton.classList.remove("hidden");
          setStatus("Playback was blocked. Tap Enable call media to hear the call.");
        });
      }
    };
    peerConnection.onconnectionstatechange = () => {
      if (!session) return;
      if (peerConnection.connectionState === "connected") setStatus("Connected");
      else if (peerConnection.connectionState === "connecting") setStatus("Connecting…");
      else if (peerConnection.connectionState === "disconnected") setStatus("Reconnecting…");
      else if (peerConnection.connectionState === "failed") setStatus("Could not connect. Check your network or TURN settings.");
    };
    for (const track of session.localStream.getTracks()) {
      peerConnection.addTrack(track, session.localStream);
    }
    if (session.kind === "video") localVideo.srcObject = session.localStream;
    return peerConnection;
  }

  async function requestMedia(kind) {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("Calls need a secure browser connection (HTTPS) and microphone access.");
    }
    return navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: kind === "video" ? { width: { ideal: 640 }, height: { ideal: 360 } } : false,
    });
  }

  function newSession({ direction, peerId, peerName, kind, id = null, offer = null }) {
    return {
      direction,
      peerId,
      peerName,
      kind,
      id,
      offer,
      status: "ringing",
      answerApplied: false,
      localStream: null,
      peerConnection: null,
      pendingLocalCandidates: [],
      sendingCandidates: false,
      pendingRemoteCandidates: [],
      remoteCandidateKeys: new Set(),
      terminalHandled: false,
    };
  }

  async function startCall(peer, kind) {
    if (session) {
      setStatus("Finish the current call before starting another.");
      setModalVisible(true);
      return;
    }
    const peerName = peer.display_name || peer.username || "contact";
    const current = newSession({ direction: "caller", peerId: peer.id, peerName, kind });
    session = current;
    setCallButtons();
    endButton.textContent = "Cancel";
    showCall(peerName, kind, "Requesting microphone and camera permission…");
    try {
      const localStream = await requestMedia(kind);
      if (session !== current) {
        localStream.getTracks().forEach((track) => track.stop());
        return;
      }
      current.localStream = localStream;
      const peerConnection = createPeerConnection();
      const offer = await peerConnection.createOffer();
      await peerConnection.setLocalDescription(offer);
      const result = await api("/api/calls", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          peer_id: peer.id,
          kind,
          offer: {
            type: peerConnection.localDescription.type,
            sdp: peerConnection.localDescription.sdp,
          },
        }),
      });
      if (session !== current) {
        await api(`/api/calls/${encodeURIComponent(result.call_id)}/end`, { method: "POST" });
        return;
      }
      current.id = result.call_id;
      endButton.textContent = "End call";
      setStatus(`Calling ${peerName}…`);
      setCallButtons({ active: true, video: kind === "video" });
      muteButton.textContent = "Mute";
      cameraButton.textContent = "Turn camera off";
      await sendCandidateQueue();
    } catch (error) {
      const failedSession = current;
      if (failedSession?.id) {
        await api(`/api/calls/${encodeURIComponent(failedSession.id)}/end`, { method: "POST" }).catch(() => {});
      }
      if (session === current) {
        clearSession();
        window.alert(error.message);
      }
    }
  }

  async function sendCandidateQueue() {
    const current = session;
    if (!current?.id || current.sendingCandidates) return;
    current.sendingCandidates = true;
    try {
      while (session === current && current.pendingLocalCandidates.length) {
        const candidate = current.pendingLocalCandidates[0];
        await api(`/api/calls/${encodeURIComponent(current.id)}/candidate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ candidate }),
        });
        current.pendingLocalCandidates.shift();
      }
    } finally {
      current.sendingCandidates = false;
      if (session === current && current.pendingLocalCandidates.length) {
        void sendCandidateQueue().catch((error) => setStatus(error.message));
      }
    }
  }

  async function acceptIncoming() {
    if (!session || session.direction !== "callee") return;
    const current = session;
    let mediaReady = false;
    acceptButton.disabled = true;
    setStatus("Requesting microphone and camera permission…");
    try {
      const localStream = await requestMedia(current.kind);
      mediaReady = true;
      if (session !== current) {
        localStream.getTracks().forEach((track) => track.stop());
        return;
      }
      current.localStream = localStream;
      const peerConnection = createPeerConnection();
      await peerConnection.setRemoteDescription(current.offer);
      await flushRemoteCandidates();
      const answer = await peerConnection.createAnswer();
      await peerConnection.setLocalDescription(answer);
      await api(`/api/calls/${encodeURIComponent(current.id)}/answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          answer: {
            type: peerConnection.localDescription.type,
            sdp: peerConnection.localDescription.sdp,
          },
        }),
      });
      acceptButton.classList.add("hidden");
      endButton.textContent = "End call";
      setCallButtons({ active: true, video: current.kind === "video" });
      muteButton.textContent = "Mute";
      cameraButton.textContent = "Turn camera off";
      setStatus("Connecting…");
      await sendCandidateQueue();
    } catch (error) {
      if (session !== current) return;
      if (!mediaReady) {
        acceptButton.disabled = false;
        setStatus(`${error.message} Allow access, then try answering again.`);
        return;
      }
      if (current.id) {
        void api(`/api/calls/${encodeURIComponent(current.id)}/end`, { method: "POST" }).catch(() => {});
      }
      showTerminalCall(error.message);
    }
  }

  async function endCall() {
    if (!session) return;
    const current = session;
    if (current.id) {
      const route = current.direction === "callee" && current.status === "ringing" ? "reject" : "end";
      await api(`/api/calls/${encodeURIComponent(current.id)}/${route}`, { method: "POST" }).catch(() => {});
    }
    clearSession();
  }

  function showTerminalCall(message) {
    if (session?.terminalHandled) return;
    if (session) session.terminalHandled = true;
    enableMediaButton.classList.add("hidden");
    setStatus(message);
    setCallButtons();
    setTimeout(() => {
      if (session) clearSession();
    }, 2200);
  }

  async function handleCall(call) {
    if (!call) return;
    if (!session) {
      if (call.status !== "ringing" || call.callee_id !== config.userId) return;
      session = newSession({
        direction: "callee",
        peerId: call.peer_id,
        peerName: call.peer_name,
        kind: call.kind,
        id: call.id,
        offer: call.offer,
      });
      showCall(call.peer_name, call.kind, `Incoming ${call.kind} call`);
      setCallButtons({ incoming: true });
      acceptButton.disabled = false;
      endButton.textContent = "Decline";
    }
    if (session.id !== call.id) return;
    session.status = call.status;
    addRemoteCandidates(call.remote_candidates);
    if (call.status === "rejected") {
      showTerminalCall(`${call.peer_name} declined the call.`);
      return;
    }
    if (call.status === "missed") {
      showTerminalCall("No answer.");
      return;
    }
    if (call.status === "ended") {
      showTerminalCall("Call ended.");
      return;
    }
    if (session.direction === "caller" && call.answer && !session.answerApplied) {
      await session.peerConnection.setRemoteDescription(call.answer);
      session.answerApplied = true;
      await flushRemoteCandidates();
      setStatus("Connecting…");
      setCallButtons({ active: true, video: session.kind === "video" });
    }
    if (call.status === "active" && session.direction === "callee"
      && session.peerConnection?.connectionState !== "connected") {
      setStatus("Connecting…");
    }
  }

  async function pollCall() {
    if (polling) return;
    polling = true;
    try {
      if (session?.id) {
        const result = await api(`/api/calls/${encodeURIComponent(session.id)}`);
        await handleCall(result.call);
      } else if (!session) {
        const result = await api("/api/calls/current");
        await handleCall(result.call);
      }
      lastPollError = "";
    } catch (error) {
      if (session) setStatus(error.message);
      else if (error.message !== lastPollError) {
        lastPollError = error.message;
        toastNode.textContent = `Incoming call check failed: ${error.message}`;
        toastNode.classList.add("show");
        clearTimeout(pollErrorToastTimer);
        pollErrorToastTimer = setTimeout(() => toastNode.classList.remove("show"), 2800);
      }
    } finally {
      polling = false;
    }
  }

  acceptButton.addEventListener("click", () => {
    void acceptIncoming();
  });
  enableMediaButton.addEventListener("click", async () => {
    const media = session?.kind === "video" ? remoteVideo : remoteAudio;
    if (!media?.srcObject) return;
    try {
      await media.play();
      enableMediaButton.classList.add("hidden");
      setStatus("Call media enabled.");
    } catch (error) {
      setStatus(`Could not enable call media: ${error.message}`);
    }
  });
  endButton.addEventListener("click", () => {
    void endCall();
  });
  minimizeButton.addEventListener("click", () => {
    if (!session) return;
    setCallMinimized(!overlay.classList.contains("call-minimized"));
  });
  muteButton.addEventListener("click", () => {
    const track = session?.localStream?.getAudioTracks()[0];
    if (!track) return;
    track.enabled = !track.enabled;
    muteButton.textContent = track.enabled ? "Mute" : "Unmute";
  });
  cameraButton.addEventListener("click", () => {
    const track = session?.localStream?.getVideoTracks()[0];
    if (!track) return;
    track.enabled = !track.enabled;
    cameraButton.textContent = track.enabled ? "Turn camera off" : "Turn camera on";
  });
  window.addEventListener("pagehide", () => {
    if (!session?.id) return;
    fetch(`/api/calls/${encodeURIComponent(session.id)}/end`, {
      method: "POST",
      keepalive: true,
      credentials: "same-origin",
      headers: { "X-CSRF-Token": config.csrf },
    }).catch(() => {});
  });
  window.addEventListener("focus", () => {
    void pollCall();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) void pollCall();
  });
  window.setInterval(() => {
    if (!document.hidden) void pollCall();
  }, 2000);
  window.setInterval(() => {
    if (!session?.id || session.status !== "active") return;
    void api(`/api/calls/${encodeURIComponent(session.id)}/heartbeat`, { method: "POST" })
      .catch((error) => setStatus(error.message));
  }, 10000);

  window.ChatConnectCalls = { start: startCall };
})();
