/* IRIS Desktop UI Controller — connects all 15 screens to live backend events */
(function () {
  "use strict";

  const VIEW_TITLES = {
    chat: "Conversation",
    listening: "Voice Listening",
    processing: "AI Processing Pipeline",
    speaking: "AI Speaking & Response",
    history: "Conversation History",
    providers: "AI Provider Configuration",
    voice: "Voice & Microphone Settings",
    automation: "Windows Automation",
    plugins: "Plugin Management",
    privacy: "Privacy & Permissions",
    diagnostics: "System Diagnostics",
    reminders: "Reminders, Alarms & Notes",
    notifications: "Notifications",
    settings: "Application Settings",
  };

  const STATE_COLORS = {
    idle: "#00E5FF",
    listening: "#00F5FF",
    processing: "#40C4FF",
    speaking: "#64FFDA",
    executing: "#FFB300",
    success: "#00E676",
    error: "#FF3D57",
  };

  const appState = {
    boot: null,
    settings: {},
    voiceStatus: { mic_running: false, wake_word_active: false, muted: false, mode: "idle" },
    activeConvId: null,
    streamingEls: {},
    lastReplyText: "",
    lastAudio: null,
    ws: null,
    confirmId: null,
    audioLevel: 0,
  };

  const $ = (id) => document.getElementById(id);

  // Build dock waveform bars
  const dockWave = $("dock-wave");
  const waveBars = [];
  for (let i = 0; i < 16; i++) {
    const s = document.createElement("span");
    dockWave.appendChild(s);
    waveBars.push(s);
  }

  // Register animated IRIS cores
  IRISCore.register("splash-core");
  IRISCore.register("main-core");
  IRISCore.register("listen-core");
  IRISCore.register("proc-core");
  IRISCore.register("speak-core");

  function toast(title, body, ms = 3500) {
    const box = document.createElement("div");
    box.className = "toast";
    box.innerHTML = `<strong>${esc(title)}</strong><div>${esc(body)}</div>`;
    $("toast-container").appendChild(box);
    setTimeout(() => box.remove(), ms);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtTime(ts) {
    if (!ts) return "";
    return new Date(ts * 1000).toLocaleString();
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
    if (!res.ok && data.ok === undefined) data.ok = false;
    return data;
  }

  // ------------------------------------------------------------- Navigation
  function switchView(view) {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    document.querySelectorAll(".view").forEach((s) => s.classList.toggle("active", s.id === `view-${view}`));
    $("view-title").textContent = VIEW_TITLES[view] || "IRIS";
    if (view === "history") loadHistory();
    if (view === "automation") { loadCapabilities(); loadAutoLog(); }
    if (view === "plugins") loadPlugins();
    if (view === "privacy") { loadPermissions(); loadAudit(); }
    if (view === "diagnostics") loadDiagnostics();
    if (view === "reminders") { loadReminders(); loadNotes(); }
    if (view === "notifications") loadNotifications();
    if (view === "voice") { loadAudioDevices(); loadVoskModels(); }
    if (view === "processing") loadAutoLog();
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // --------------------------------------------------------- Live State UI
  function applyState(state, statusText) {
    const st = state || "idle";
    const txt = statusText || st.toUpperCase();
    IRISCore.setState(st);
    const col = STATE_COLORS[st] || "#00E5FF";
    $("sidebar-state-dot").style.background = col;
    $("sidebar-state-dot").style.boxShadow = `0 0 8px ${col}`;
    $("sidebar-state-label").textContent = st.charAt(0).toUpperCase() + st.slice(1);
    $("top-state-chip").textContent = `${st.toUpperCase()} • ${txt}`;
    $("top-state-chip").style.color = col;
    $("core-state-name").textContent = st.toUpperCase();
    $("core-status-text").textContent = txt;
    $("listen-state-label").textContent = st === "listening" ? "LISTENING — SPEAK NOW" : "VOICE READY";
    $("speak-state-label").textContent = st === "speaking" ? "SPEAKING..." : "VOICE RESPONSE";

    // Highlight processing pipeline step
    const stepMap = { processing: "intent", executing: "execute", success: "verify", speaking: "respond" };
    document.querySelectorAll("#pipeline-steps .pipe-step").forEach((el) => {
      el.classList.toggle("active", el.dataset.step === stepMap[st]);
    });
  }

  function updateWaveform(level, bins) {
    appState.audioLevel = level;
    IRISCore.setLevel(level);
    const hasBins = Array.isArray(bins) && bins.length > 0;
    waveBars.forEach((bar, i) => {
      const sample = hasBins ? bins[Math.floor((i / waveBars.length) * bins.length)] : level;
      const h = 4 + Math.round(Math.max(0, Math.min(1, sample)) * 22);
      bar.style.height = `${h}px`;
    });
    const cvs = $("listen-waveform");
    if (cvs && cvs.offsetParent !== null) {
      const ctx = cvs.getContext("2d");
      const w = cvs.width, h = cvs.height;
      ctx.clearRect(0, 0, w, h);
      const count = hasBins ? bins.length : 24;
      const bw = w / count;
      for (let i = 0; i < count; i++) {
        const mag = Math.max(0.05, hasBins ? bins[i] : level);
        const bh = Math.min(h - 10, mag * (h - 12));
        ctx.fillStyle = i % 2 === 0 ? "#00E5FF" : "#2979FF";
        ctx.fillRect(i * bw + 3, (h - bh) / 2, Math.max(2, bw - 6), bh);
      }
    }
  }

  function applyVoiceStatus(vs) {
    if (!vs) return;
    appState.voiceStatus = vs;
    const micPill = $("ind-mic");
    if (vs.muted) {
      micPill.className = "pill off";
      micPill.textContent = "MIC MUTED";
    } else if (vs.recovering) {
      micPill.className = "pill warn";
      micPill.textContent = "MIC RETRY";
    } else if (vs.mic_running && vs.mode === "capture_command") {
      micPill.className = "pill on";
      micPill.textContent = "LISTENING";
    } else if (vs.wake_word_active && vs.mic_running) {
      micPill.className = "pill on";
      micPill.textContent = "WAKE LIVE";
    } else if (vs.mic_running) {
      micPill.className = "pill on";
      micPill.textContent = "MIC LIVE";
    } else {
      micPill.className = "pill off";
      micPill.textContent = "MIC OFF";
    }

    $("btn-mic-ptt").classList.toggle("active", Boolean(vs.mic_running && vs.mode === "capture_command"));
    $("btn-top-wake").textContent = `Wake: ${vs.wake_word_active ? "Live" : "Off"}`;
    $("btn-top-wake").classList.toggle("active", Boolean(vs.wake_word_active));
    $("btn-top-mute").textContent = `Mic: ${vs.muted ? "Muted" : "On"}`;
    $("btn-top-mute").classList.toggle("active", Boolean(vs.muted));
    $("btn-listen-wake-toggle").textContent = vs.wake_word_active ? "Disable Wake Word" : "Enable Wake Word";

    const hint = $("voice-engine-hint");
    if (hint) {
      if (vs.error) {
        hint.textContent = `Voice service notice: ${vs.error}`;
      } else {
        hint.textContent = `Engine: ${vs.wake_engine || "offline"} • STT: ${vs.stt_backend || "none"} • Mic: ${vs.device || "default"} (${vs.mode || "idle"})`;
      }
    }
    if (Array.isArray(vs.models)) renderVoskModels(vs.models);
  }

  // ------------------------------------------------------------- Audio TTS
  const audioEl = $("iris-audio-player");
  audioEl.addEventListener("ended", () => {
    if (appState.ws && appState.ws.readyState === 1) {
      appState.ws.send(JSON.stringify({ type: "tts_finished" }));
    }
  });

  function stopAudioPlayback() {
    audioEl.pause();
    audioEl.currentTime = 0;
  }

  function playTtsAudio(mime, b64, text) {
    appState.lastAudio = { mime, b64, text };
    if (text) {
      appState.lastReplyText = text;
      $("speak-last-text").textContent = text;
    }
    try {
      audioEl.src = `data:${mime};base64,${b64}`;
      audioEl.play().catch(() => {});
    } catch (_) {}
  }

  // ------------------------------------------------------------- WebSocket
  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    appState.ws = ws;

    ws.onmessage = (evt) => {
      let ev;
      try { ev = JSON.parse(evt.data); } catch { return; }
      switch (ev.type) {
        case "state":
          applyState(ev.state, ev.status_text);
          break;
        case "audio_level":
          updateWaveform(ev.level, ev.bins);
          break;
        case "voice_status":
          applyVoiceStatus(ev);
          break;
        case "wake_detected":
          $("listen-transcript").textContent = ev.trailing ? `Hey IRIS → ${ev.trailing}` : "Hey IRIS detected — listening for your command...";
          toast("Wake Word Detected", ev.trailing ? `Command: ${ev.trailing}` : "Listening for your command...");
          break;
        case "transcript":
          $("listen-transcript").textContent = ev.text || "";
          break;
        case "voice_notice":
          if (ev.message) toast("Voice Engine", ev.message);
          break;
        case "message":
          if (!appState.activeConvId || ev.conversation_id === appState.activeConvId) {
            appendMessage(ev.message);
          }
          break;
        case "stream_start":
          if (!appState.activeConvId || ev.conversation_id === appState.activeConvId) {
            const el = appendMessage({ role: "assistant", content: "", meta: { model: ev.model } });
            appState.streamingEls[ev.stream_id] = el;
          }
          break;
        case "stream_delta": {
          const el = appState.streamingEls[ev.stream_id];
          if (el) {
            el.querySelector(".bubble-text").textContent += ev.delta;
            scrollChatBottom();
          }
          break;
        }
        case "stream_end": {
          const el = appState.streamingEls[ev.stream_id];
          if (el && ev.message) {
            el.querySelector(".bubble-text").textContent = ev.message.content;
            if (ev.error) el.classList.add("error");
            const meta = el.querySelector(".bubble-meta");
            if (meta && ev.latency_ms) meta.textContent = `${ev.message.meta?.model || "gemini"} • ${Math.round(ev.latency_ms)} ms`;
          }
          delete appState.streamingEls[ev.stream_id];
          if (ev.message && ev.message.content) {
            appState.lastReplyText = ev.message.content;
            $("speak-last-text").textContent = ev.message.content;
          }
          break;
        }
        case "action_result":
          appendActionCard(ev.result);
          break;
        case "tts_audio":
          playTtsAudio(ev.mime, ev.audio_b64, ev.text);
          break;
        case "tts_stop":
          stopAudioPlayback();
          break;
        case "notification":
          toast(ev.notification.title, ev.notification.body);
          loadNotifications();
          break;
        case "confirmation_request":
          showConfirmModal(ev);
          break;
        case "settings_updated":
          appState.settings = ev.settings;
          syncSettingsUI();
          break;
        case "permissions_updated":
          renderPermissions(ev);
          break;
        case "telemetry":
          if ($("view-diagnostics").classList.contains("active")) renderDiagMetrics(ev.snapshot);
          break;
        case "trigger_listen":
          switchView("listening");
          startNativeListen();
          break;
      }
    };

    ws.onclose = () => {
      setTimeout(connectWS, 2500);
    };
  }

  // ------------------------------------------------------------------ Chat
  function scrollChatBottom() {
    const box = $("chat-messages");
    box.scrollTop = box.scrollHeight;
  }

  function appendMessage(msg) {
    const div = document.createElement("div");
    div.className = `bubble ${msg.role === "user" ? "user" : "assistant"}${msg.meta?.error ? " error" : ""}`;
    const txt = document.createElement("div");
    txt.className = "bubble-text";
    txt.textContent = msg.content || "";
    div.appendChild(txt);
    const meta = document.createElement("div");
    meta.className = "bubble-meta";
    if (msg.role === "assistant") {
      const parts = [];
      if (msg.meta?.provider) parts.push(msg.meta.provider);
      if (msg.meta?.model) parts.push(msg.meta.model);
      if (msg.meta?.latency_ms) parts.push(`${Math.round(msg.meta.latency_ms)} ms`);
      meta.textContent = parts.join(" • ");
    } else {
      meta.textContent = msg.meta?.source === "voice" ? "Voice" : "Text";
    }
    if (meta.textContent) div.appendChild(meta);
    $("chat-messages").appendChild(div);
    scrollChatBottom();
    return div;
  }

  function appendActionCard(res) {
    const card = document.createElement("div");
    card.className = `action-card${res.ok ? "" : " fail"}`;
    card.textContent = `${res.ok ? "✓ VERIFIED" : "✕ FAILED"} • ${res.action}: ${res.message}`;
    $("chat-messages").appendChild(card);
    scrollChatBottom();
  }

  async function ensureConversation() {
    if (appState.activeConvId) return appState.activeConvId;
    const res = await api("/api/conversations", { method: "POST", body: JSON.stringify({ title: "New Conversation" }) });
    if (res.ok) appState.activeConvId = res.conversation.id;
    return appState.activeConvId;
  }

  async function sendChat(text, source = "text") {
    const clean = text.trim();
    if (!clean) return;
    stopAudioPlayback();
    const convId = await ensureConversation();
    $("chat-input").value = "";
    switchView("chat");
    const res = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({ conversation_id: convId, text: clean, speak: Boolean(appState.settings.tts_enabled), source }),
    });
    if (!res.ok && res.error === "missing_api_key") {
      toast("Gemini Key Needed", "Configure your Google AI Studio API key in AI Providers.");
    }
  }

  $("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendChat($("chat-input").value, "text");
  });

  document.querySelectorAll(".qchip").forEach((b) => {
    b.addEventListener("click", () => sendChat(b.dataset.cmd, "text"));
  });

  async function startNewConversation() {
    const res = await api("/api/conversations", { method: "POST", body: JSON.stringify({ title: "New Conversation" }) });
    if (res.ok) {
      appState.activeConvId = res.conversation.id;
      $("chat-messages").innerHTML = "";
      appendMessage({
        role: "assistant",
        content: appState.settings.startup_greeting_text || "Hello Devil, how are you?",
        meta: { provider: "IRIS" },
      });
      switchView("chat");
    }
  }
  $("btn-new-chat").addEventListener("click", startNewConversation);
  $("btn-history-new").addEventListener("click", startNewConversation);

  // ------------------------------------ Native Python Voice & Wake Word
  async function startNativeListen() {
    stopAudioPlayback();
    const res = await api("/api/voice/listen", { method: "POST", body: JSON.stringify({ action: "start" }) });
    if (res.voice_status) applyVoiceStatus(res.voice_status);
    if (!res.ok) {
      toast("Voice Input", res.error || "Could not start microphone capture.");
    } else {
      $("listen-transcript").textContent = "Listening via native microphone... speak now.";
    }
  }

  async function stopNativeListen() {
    const res = await api("/api/voice/listen", { method: "POST", body: JSON.stringify({ action: "stop" }) });
    if (res.voice_status) applyVoiceStatus(res.voice_status);
  }

  async function loadVoskModels() {
    const res = await api("/api/voice/models");
    if (res.ok) renderVoskModels(res.models || []);
  }

  function renderVoskModels(models) {
    const box = $("vosk-models-list");
    if (!box) return;
    box.innerHTML = "";
    models.forEach((m) => {
      const row = document.createElement("div");
      row.className = "list-row";
      row.innerHTML = `<span><strong>${esc(m.label)}</strong> <small class="muted">(${m.size_mb} MB • ${esc(m.lang)})</small></span>` +
        (m.installed
          ? `<span class="status-badge ok">${m.loaded ? "Loaded" : "Installed"}</span>`
          : `<button class="secondary-btn" data-dl="${esc(m.key)}">Download</button>`);
      const dl = row.querySelector("[data-dl]");
      if (dl) {
        dl.addEventListener("click", async () => {
          dl.disabled = true;
          dl.textContent = "Downloading...";
          const r = await api("/api/voice/models/download", { method: "POST", body: JSON.stringify({ key: m.key }) });
          if (r.ok) { toast("Model Ready", `${m.label} installed offline.`); renderVoskModels(r.models || []); }
          else { toast("Download Failed", r.error || "Could not download model."); dl.disabled = false; dl.textContent = "Download"; }
        });
      }
      box.appendChild(row);
    });
  }

  $("btn-mic-ptt").addEventListener("click", () => {
    if (appState.voiceStatus.mode === "capture_command") stopNativeListen();
    else startNativeListen();
  });
  $("btn-dock-listen").addEventListener("click", startNativeListen);
  $("btn-listen-start").addEventListener("click", startNativeListen);
  $("btn-listen-stop").addEventListener("click", stopNativeListen);
  $("btn-dock-interrupt").addEventListener("click", async () => {
    stopAudioPlayback();
    await api("/api/tts/stop", { method: "POST" });
  });
  $("btn-speak-interrupt").addEventListener("click", async () => {
    stopAudioPlayback();
    await api("/api/tts/stop", { method: "POST" });
  });
  $("btn-speak-greet").addEventListener("click", () => speakText(appState.settings.startup_greeting_text || "Hello Devil, how are you?"));
  $("btn-speak-replay").addEventListener("click", () => {
    if (appState.lastAudio) playTtsAudio(appState.lastAudio.mime, appState.lastAudio.b64, appState.lastAudio.text);
    else if (appState.lastReplyText) speakText(appState.lastReplyText);
  });

  async function speakText(text) {
    applyState("speaking", "Synthesizing natural voice...");
    const res = await api("/api/tts/speak", { method: "POST", body: JSON.stringify({ text }) });
    if (res.ok) playTtsAudio(res.mime, res.audio_b64, text);
    else {
      toast("TTS Unavailable", res.error || "Could not synthesize speech.");
      applyState("idle", "Ready");
    }
  }

  // Emergency Stop
  $("btn-emergency-stop").addEventListener("click", async () => {
    stopAudioPlayback();
    await api("/api/stop", { method: "POST" });
    toast("Emergency Stop", "Cancelled active AI reply, audio, and pending actions.");
  });

  // Topbar quick toggles
  $("btn-top-mute").addEventListener("click", async () => {
    const next = !appState.settings.mic_muted;
    const res = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ mic_muted: next }) });
    if (res.ok) { appState.settings = res.settings; syncSettingsUI(); if (res.voice_status) applyVoiceStatus(res.voice_status); }
  });
  $("btn-top-wake").addEventListener("click", async () => {
    const next = !appState.voiceStatus.wake_word_active;
    const res = await api("/api/voice/listen", { method: "POST", body: JSON.stringify({ action: next ? "wake_on" : "wake_off" }) });
    if (res.ok && res.voice_status) applyVoiceStatus(res.voice_status);
  });
  $("btn-listen-wake-toggle").addEventListener("click", () => $("btn-top-wake").click());

  // ------------------------------------------------------------- Providers
  function renderVault(vault) {
    const gem = vault.gemini || {};
    const badge = $("gemini-key-badge");
    badge.className = `status-badge ${gem.configured ? "ok" : "warn"}`;
    badge.textContent = gem.configured ? `Configured (${gem.source}: ${gem.preview})` : "Not Configured";

    const list = $("optional-vault-list");
    list.innerHTML = "";
    ["openai", "anthropic", "openrouter", "deepseek"].forEach((p) => {
      const info = vault[p] || {};
      const row = document.createElement("div");
      row.innerHTML = `<span>${esc(p.toUpperCase())}</span><code>${info.configured ? esc(info.preview) : "Optional (unset)"}</code>`;
      list.appendChild(row);
    });
  }

  $("btn-save-gemini-key").addEventListener("click", async () => {
    const key = $("input-gemini-key").value.trim();
    if (!key) return toast("Missing Key", "Paste your Google AI Studio API key first.");
    const res = await api("/api/vault", { method: "POST", body: JSON.stringify({ provider: "gemini", api_key: key }) });
    if (res.ok) {
      $("input-gemini-key").value = "";
      renderVault(res.vault);
      toast("Saved Securely", "Gemini API key encrypted in Windows DPAPI vault.");
    } else toast("Error", res.error || "Could not save key.");
  });

  $("btn-validate-gemini").addEventListener("click", async () => {
    const candidate = $("input-gemini-key").value.trim();
    const box = $("gemini-diag-msg");
    box.className = "diag-inline muted";
    box.textContent = "Validating connection with Google AI Studio...";
    const res = await api("/api/gemini/validate", { method: "POST", body: JSON.stringify({ api_key: candidate }) });
    if (res.ok) {
      box.className = "diag-inline ok";
      box.textContent = res.message;
      if (Array.isArray(res.models) && res.models.length) {
        const cur = $("sel-gemini-model").value;
        $("sel-gemini-model").innerHTML = res.models.map((m) => `<option value="${esc(m.id)}">${esc(m.label)} (${esc(m.id)})</option>`).join("");
        if (res.models.some((m) => m.id === cur)) $("sel-gemini-model").value = cur;
      }
    } else {
      box.className = "diag-inline err";
      box.textContent = res.error || "Validation failed.";
    }
  });

  $("btn-delete-gemini-key").addEventListener("click", async () => {
    const res = await api("/api/vault/gemini", { method: "DELETE" });
    if (res.ok) { renderVault(res.vault); toast("Key Removed", "Gemini key deleted from DPAPI vault."); }
  });

  $("range-temp").addEventListener("input", (e) => { $("lbl-temp").textContent = e.target.value; });
  $("range-vad").addEventListener("input", (e) => { $("lbl-vad").textContent = e.target.value; });
  $("range-bright").addEventListener("input", (e) => { $("lbl-bright").textContent = `${e.target.value}%`; });

  $("btn-save-provider-prefs").addEventListener("click", async () => {
    const patch = {
      gemini_model: $("sel-gemini-model").value,
      personality: $("sel-personality").value,
      gemini_temperature: parseFloat($("range-temp").value),
      gemini_max_tokens: parseInt($("input-max-tokens").value, 10) || 1024,
      gemini_streaming: $("chk-gemini-stream").checked,
      gemini_enable_tools: $("chk-gemini-tools").checked,
      custom_system_prompt: $("txt-custom-prompt").value,
    };
    const res = await api("/api/settings", { method: "PATCH", body: JSON.stringify(patch) });
    if (res.ok) { appState.settings = res.settings; syncSettingsUI(); toast("Saved", "Gemini AI preferences updated."); }
  });

  // --------------------------------------------------------------- Voice
  async function loadAudioDevices() {
    const res = await api("/api/audio/devices");
    if (res.inputs) {
      $("sel-mic-device").innerHTML = `<option value="">System Default</option>` + res.inputs.map((d) => `<option value="${d.index}">${esc(d.name)}</option>`).join("");
      $("sel-mic-device").value = appState.settings.mic_device || "";
    }
    if (res.outputs) {
      $("sel-out-device").innerHTML = `<option value="">System Default</option>` + res.outputs.map((d) => `<option value="${d.index}">${esc(d.name)}</option>`).join("");
      $("sel-out-device").value = appState.settings.output_device || "";
    }
  }
  $("btn-refresh-audio").addEventListener("click", loadAudioDevices);

  $("btn-save-voice").addEventListener("click", async () => {
    const patch = {
      mic_device: $("sel-mic-device").value,
      output_device: $("sel-out-device").value,
      vad_sensitivity: parseFloat($("range-vad").value),
      noise_gate_enabled: $("chk-noise-gate").checked,
      mic_muted: $("chk-mic-muted").checked,
      wake_word_enabled: $("chk-wake-word").checked,
      continuous_conversation: $("chk-continuous").checked,
      voice_interruption: $("chk-interrupt").checked,
      tts_enabled: $("chk-tts-enabled").checked,
      language: $("sel-language").value,
      tts_voice: $("sel-tts-voice").value,
    };
    const res = await api("/api/settings", { method: "PATCH", body: JSON.stringify(patch) });
    if (res.ok) {
      appState.settings = res.settings;
      syncSettingsUI();
      toast("Voice Saved", "Microphone, wake word, and female TTS updated.");
    }
  });
  $("btn-test-voice").addEventListener("click", () => speakText(appState.settings.startup_greeting_text || "Hello Devil, how are you?"));

  // ------------------------------------------------------------- History
  async function loadHistory(query = "") {
    const res = await api(`/api/conversations?q=${encodeURIComponent(query)}`);
    const box = $("history-list");
    box.innerHTML = "";
    (res.conversations || []).forEach((c) => {
      const card = document.createElement("div");
      card.className = "card";
      card.innerHTML = `
        <div class="card-head">
          <div><strong>${esc(c.title)}</strong><div class="muted">${c.message_count} messages • ${esc(fmtTime(c.updated_at))}</div></div>
        </div>
        <div class="actions-row">
          <button class="primary-btn" data-open="${esc(c.id)}">Open</button>
          <button class="ghost-btn" data-del="${esc(c.id)}">Delete</button>
        </div>`;
      card.querySelector("[data-open]").addEventListener("click", async () => {
        const d = await api(`/api/conversations/${c.id}`);
        if (d.ok) {
          appState.activeConvId = c.id;
          $("chat-messages").innerHTML = "";
          d.conversation.messages.forEach(appendMessage);
          switchView("chat");
        }
      });
      card.querySelector("[data-del]").addEventListener("click", async () => {
        await api(`/api/conversations/${c.id}`, { method: "DELETE" });
        if (appState.activeConvId === c.id) appState.activeConvId = null;
        loadHistory($("history-search").value);
      });
      box.appendChild(card);
    });
  }
  $("history-search").addEventListener("input", (e) => loadHistory(e.target.value));
  $("btn-history-export").addEventListener("click", async () => {
    if (!appState.activeConvId) return toast("No Conversation", "Open a conversation first.");
    const d = await api(`/api/conversations/${appState.activeConvId}`);
    if (d.ok) {
      const blob = new Blob([JSON.stringify(d.conversation, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `iris-conversation-${appState.activeConvId}.json`;
      a.click();
    }
  });

  // ---------------------------------------------------------- Automation
  async function runAutomation(action, args) {
    const res = await api("/api/automation/run", { method: "POST", body: JSON.stringify({ action, args }) });
    const fb = $("auto-feedback");
    fb.className = `diag-inline ${res.ok ? "ok" : "err"}`;
    fb.textContent = `${res.ok ? "✓" : "✕"} ${res.message || res.error || "Done"}`;
    toast(res.ok ? "Action Verified" : "Action Unsupported/Failed", res.message || "");
    loadAutoLog();
  }

  document.querySelectorAll("[data-auto]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const args = JSON.parse(btn.dataset.arg || "{}");
      runAutomation(btn.dataset.auto, args);
    });
  });
  $("btn-auto-web-search").addEventListener("click", () => {
    const q = $("auto-search-input").value.trim();
    if (q) runAutomation("open_website", { target: "google", query: q });
  });
  $("btn-auto-yt-search").addEventListener("click", () => {
    const q = $("auto-search-input").value.trim();
    if (q) runAutomation("open_website", { target: "youtube", query: q });
  });
  $("btn-auto-file-search").addEventListener("click", () => {
    const q = $("auto-file-input").value.trim();
    if (q) runAutomation("search_files", { query: q });
  });
  $("btn-apply-bright").addEventListener("click", () => runAutomation("set_brightness", { level: parseInt($("range-bright").value, 10) }));

  async function loadCapabilities() {
    const res = await api("/api/capabilities");
    const grid = $("capabilities-grid");
    grid.innerHTML = "";
    Object.entries(res.capabilities || {}).forEach(([k, v]) => {
      const el = document.createElement("div");
      el.className = `cap-card${v.supported ? "" : " no"}`;
      el.innerHTML = `<div class="cap-head"><span>${esc(k.replace(/_/g, " ").toUpperCase())}</span><span style="color:${v.supported ? "#00E676" : "#FFB300"}">${v.supported ? "Supported" : "Unsupported"}</span></div><small>${esc(v.detail)}</small>`;
      grid.appendChild(el);
    });
  }

  async function loadAutoLog() {
    const res = await api("/api/automation/log");
    const html = (res.results || []).map((r) => `<div class="list-row"><span>${r.ok ? "✓" : "✕"} <strong>${esc(r.action)}</strong> — ${esc(r.message)}</span><small class="muted">${esc(fmtTime(r.timestamp))}</small></div>`).join("") || `<div class="muted">No actions executed yet.</div>`;
    $("auto-log").innerHTML = html;
    $("proc-recent-actions").innerHTML = html;
  }

  // ------------------------------------------------------------- Plugins
  async function loadPlugins() {
    const res = await api("/api/plugins");
    $("plugins-dir-label").textContent = res.plugins_dir || "";
    const box = $("plugins-list");
    box.innerHTML = "";
    (res.plugins || []).forEach((p) => {
      const card = document.createElement("div");
      card.className = "card";
      const badgeCls = p.status === "active" ? "ok" : p.status === "pending_approval" ? "warn" : "off";
      card.innerHTML = `
        <div class="card-head">
          <div><h3>${esc(p.name)}</h3><div class="muted">v${esc(p.version)} • ${esc(p.author)} • ${esc(p.kind.toUpperCase())}</div></div>
          <span class="status-badge ${badgeCls}">${esc(p.status.replace(/_/g, " "))}</span>
        </div>
        <p class="muted">${esc(p.description || p.error)}</p>
        <div class="actions-row">
          ${!p.approved && p.valid ? `<button class="primary-btn" data-approve="${esc(p.id)}">Approve</button>` : ""}
          ${p.approved ? `<button class="${p.enabled ? "ghost-btn" : "primary-btn"}" data-toggle="${esc(p.id)}" data-next="${!p.enabled}">${p.enabled ? "Disable" : "Enable"}</button>` : ""}
        </div>`;
      const ap = card.querySelector("[data-approve]");
      if (ap) ap.addEventListener("click", async () => { await api(`/api/plugins/${p.id}`, { method: "PATCH", body: JSON.stringify({ approved: true }) }); loadPlugins(); });
      const tg = card.querySelector("[data-toggle]");
      if (tg) tg.addEventListener("click", async () => { await api(`/api/plugins/${p.id}`, { method: "PATCH", body: JSON.stringify({ enabled: tg.dataset.next === "true" }) }); loadPlugins(); });
      box.appendChild(card);
    });
  }
  $("btn-refresh-plugins").addEventListener("click", loadPlugins);

  // ------------------------------------------------------------- Privacy
  function renderPermissions(data) {
    const list = $("permissions-list");
    list.innerHTML = "";
    (data.permissions || []).forEach((p) => {
      const row = document.createElement("div");
      row.className = "perm-row";
      row.innerHTML = `<div><strong>${esc(p.label)}</strong> <span class="tag">${esc(p.risk.toUpperCase())}</span><small>${esc(p.description)}</small></div><label class="switch"><input type="checkbox" ${p.granted ? "checked" : ""} /><span>${p.granted ? "Allowed" : "Blocked"}</span></label>`;
      row.querySelector("input").addEventListener("change", async (e) => {
        const res = await api("/api/permissions", { method: "POST", body: JSON.stringify({ name: p.name, granted: e.target.checked }) });
        if (res.ok) renderPermissions(res);
      });
      list.appendChild(row);
      if (p.name === "screen_awareness") {
        $("ind-screen").className = `pill ${p.granted ? "warn" : "off"}`;
        $("ind-screen").textContent = p.granted ? "SCR ON" : "SCR OFF";
      }
    });
  }
  async function loadPermissions() { renderPermissions(await api("/api/permissions")); }
  async function loadAudit() {
    const res = await api("/api/audit");
    $("audit-log").innerHTML = (res.audit || []).map((a) => `<div class="list-row"><span>[${esc(a.category)}] <strong>${esc(a.action)}</strong> (${esc(a.status)}) ${esc(a.detail)}</span><small class="muted">${esc(fmtTime(a.created_at))}</small></div>`).join("") || `<div class="muted">No audit events recorded.</div>`;
  }
  $("btn-revoke-all").addEventListener("click", async () => {
    const res = await api("/api/permissions/revoke-all", { method: "POST" });
    if (res.ok) { renderPermissions(res); loadAudit(); toast("Permissions Revoked", "All permissions disabled and screen capture turned off."); }
  });

  // --------------------------------------------------------- Diagnostics
  function renderDiagMetrics(s) {
    if (!s) return;
    const gpu = (s.gpus || [])[0];
    const drv = (s.storage || [])[0];
    const bat = s.battery || {};
    $("diag-metrics").innerHTML = `
      <div class="card"><div class="muted">CPU Usage (${s.cpu_cores} cores)</div><div class="metric-val">${s.cpu_percent}%</div><div class="meter"><div style="width:${s.cpu_percent}%"></div></div></div>
      <div class="card"><div class="muted">RAM (${s.memory.used_gb} / ${s.memory.total_gb} GB)</div><div class="metric-val">${s.memory.percent}%</div><div class="meter"><div style="width:${s.memory.percent}%"></div></div></div>
      <div class="card"><div class="muted">GPU</div><div class="metric-val" style="font-size:18px">${esc(gpu ? gpu.name : "N/A")}</div><small class="muted">${gpu && gpu.vram_total_mb ? `${gpu.vram_total_mb} MB VRAM` : "System adapter"}${gpu && gpu.temperature_c != null ? ` • ${gpu.temperature_c}°C` : ""}</small></div>
      <div class="card"><div class="muted">Storage (${drv ? drv.drive : "C:\\"})</div><div class="metric-val">${drv ? `${drv.free_gb} GB` : "N/A"}</div><small class="muted">Free of ${drv ? drv.total_gb : 0} GB</small><div class="meter"><div style="width:${drv ? drv.percent : 0}%"></div></div></div>
      <div class="card"><div class="muted">Battery</div><div class="metric-val">${bat.present ? `${bat.percent}%` : "AC"}</div><small class="muted">${esc(bat.status || "")}</small></div>
      <div class="card"><div class="muted">Network</div><div class="metric-val" style="font-size:22px">${s.network.online ? "Online" : "Offline"}</div><small class="muted">${esc(s.network.local_ip)}</small></div>`;
  }
  async function loadDiagnostics() {
    const d = await api("/api/diagnostics");
    if (!d.ok) return;
    renderDiagMetrics(d.system);
    $("diag-details").innerHTML = `
      <div><span>OS</span><code>${esc(d.system.os)}</code></div>
      <div><span>Python</span><code>${esc(d.system.python)}</code></div>
      <div><span>Vault Encryption</span><code>${esc(d.app.vault_backend)}</code></div>
      <div><span>Gemini Key</span><code>${d.vault.gemini.configured ? "Configured" : "Not Set"}</code></div>
      <div><span>Active Plugins</span><code>${d.plugins_active}</code></div>
      <div><span>Uptime</span><code>${d.app.uptime_s} s</code></div>`;
  }
  $("btn-refresh-diag").addEventListener("click", loadDiagnostics);

  // --------------------------------------------------- Reminders & Notes
  async function loadReminders() {
    const res = await api("/api/reminders");
    const box = $("reminders-list");
    box.innerHTML = "";
    (res.reminders || []).forEach((r) => {
      const row = document.createElement("div");
      row.className = `list-row${r.completed ? " done" : ""}`;
      row.innerHTML = `<span><strong>${esc(r.title)}</strong>${r.due_at ? ` <small class="muted">(${esc(fmtTime(r.due_at))})</small>` : ""}</span><div><button class="ghost-btn" data-done="${r.id}">${r.completed ? "Undo" : "Done"}</button> <button class="ghost-btn" data-del="${r.id}">✕</button></div>`;
      row.querySelector("[data-done]").addEventListener("click", async () => { await api(`/api/reminders/${r.id}`, { method: "PATCH", body: JSON.stringify({ completed: !r.completed }) }); loadReminders(); });
      row.querySelector("[data-del]").addEventListener("click", async () => { await api(`/api/reminders/${r.id}`, { method: "DELETE" }); loadReminders(); });
      box.appendChild(row);
    });
    if (!(res.reminders || []).length) box.innerHTML = `<div class="muted">No reminders scheduled.</div>`;
  }
  $("reminder-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = $("rem-title").value.trim();
    const mins = parseFloat($("rem-mins").value);
    if (!title) return;
    await api("/api/reminders", { method: "POST", body: JSON.stringify({ title, minutes_from_now: isNaN(mins) ? null : mins }) });
    $("rem-title").value = ""; $("rem-mins").value = "";
    loadReminders();
  });

  async function loadNotes() {
    const res = await api("/api/notes");
    const box = $("notes-list");
    box.innerHTML = "";
    (res.notes || []).forEach((n) => {
      const row = document.createElement("div");
      row.className = `list-row${n.completed ? " done" : ""}`;
      row.innerHTML = `<span><span class="tag">${esc(n.kind.toUpperCase())}</span> ${esc(n.title)}</span><div><button class="ghost-btn" data-done="${n.id}">${n.completed ? "Undo" : "Done"}</button> <button class="ghost-btn" data-del="${n.id}">✕</button></div>`;
      row.querySelector("[data-done]").addEventListener("click", async () => { await api(`/api/notes/${n.id}`, { method: "PATCH", body: JSON.stringify({ completed: !n.completed }) }); loadNotes(); });
      row.querySelector("[data-del]").addEventListener("click", async () => { await api(`/api/notes/${n.id}`, { method: "DELETE" }); loadNotes(); });
      box.appendChild(row);
    });
    if (!(res.notes || []).length) box.innerHTML = `<div class="muted">No notes or tasks yet.</div>`;
  }
  $("note-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = $("note-title").value.trim();
    if (!title) return;
    await api("/api/notes", { method: "POST", body: JSON.stringify({ title, kind: $("note-kind").value }) });
    $("note-title").value = "";
    loadNotes();
  });

  // ------------------------------------------------------- Notifications
  async function loadNotifications() {
    const res = await api("/api/notifications");
    const items = res.notifications || [];
    const unread = items.filter((n) => !n.read).length;
    $("notif-badge").textContent = String(unread);
    $("notif-badge").classList.toggle("hidden", unread === 0);
    $("notifications-list").innerHTML = items.map((n) => `<div class="list-row"><span><strong>${esc(n.title)}</strong> — ${esc(n.body)}</span><small class="muted">${esc(fmtTime(n.created_at))}</small></div>`).join("") || `<div class="muted">All clear — no notifications.</div>`;
  }
  $("btn-notif-test").addEventListener("click", () => api("/api/notifications/test", { method: "POST" }));
  $("btn-notif-read").addEventListener("click", async () => { await api("/api/notifications/read", { method: "POST" }); loadNotifications(); });
  $("btn-notif-clear").addEventListener("click", async () => { await api("/api/notifications", { method: "DELETE" }); loadNotifications(); });

  // -------------------------------------------------------- App Settings
  $("btn-save-app-settings").addEventListener("click", async () => {
    const patch = {
      minimize_to_tray: $("chk-min-tray").checked,
      start_with_windows: $("chk-win-startup").checked,
      startup_greeting_enabled: $("chk-greeting").checked,
      startup_greeting_text: $("input-greeting").value.trim() || "Hello Devil, how are you?",
      low_power_mode: $("chk-low-power").checked,
      reduced_motion: $("chk-reduced-motion").checked,
    };
    const res = await api("/api/settings", { method: "PATCH", body: JSON.stringify(patch) });
    if (res.ok) { appState.settings = res.settings; syncSettingsUI(); toast("Settings Saved", "Application settings updated."); }
  });

  // --------------------------------------------------------- Confirm Modal
  function showConfirmModal(ev) {
    appState.confirmId = ev.id;
    $("confirm-title").textContent = `Confirm: ${ev.action.replace(/_/g, " ")}`;
    $("confirm-summary").textContent = ev.summary;
    $("confirm-modal").classList.remove("hidden");
  }
  async function resolveConfirm(approved) {
    const id = appState.confirmId;
    appState.confirmId = null;
    $("confirm-modal").classList.add("hidden");
    if (id) await api("/api/confirm", { method: "POST", body: JSON.stringify({ id, approved }) });
  }
  $("btn-confirm-approve").addEventListener("click", () => resolveConfirm(true));
  $("btn-confirm-deny").addEventListener("click", () => resolveConfirm(false));

  // ---------------------------------------------------------- Sync Helpers
  function syncSettingsUI() {
    const s = appState.settings;
    $("dock-model").textContent = s.gemini_model || "gemini-2.5-flash";
    $("dock-lang").textContent = s.language || "auto";
    $("btn-top-wake").textContent = `Wake: ${s.wake_word_enabled ? "On" : "Off"}`;
    $("btn-top-wake").classList.toggle("active", Boolean(s.wake_word_enabled));
    $("btn-top-mute").textContent = `Mic: ${s.mic_muted ? "Muted" : "On"}`;
    $("btn-top-mute").classList.toggle("active", Boolean(s.mic_muted));
    $("btn-listen-wake-toggle").textContent = s.wake_word_enabled ? "Disable Wake Word" : "Enable Wake Word";

    $("sel-gemini-model").value = s.gemini_model || "gemini-2.5-flash";
    $("sel-personality").value = s.personality || "assistant";
    $("range-temp").value = s.gemini_temperature ?? 0.4;
    $("lbl-temp").textContent = s.gemini_temperature ?? 0.4;
    $("input-max-tokens").value = s.gemini_max_tokens ?? 1024;
    $("chk-gemini-stream").checked = s.gemini_streaming !== false;
    $("chk-gemini-tools").checked = s.gemini_enable_tools !== false;
    $("txt-custom-prompt").value = s.custom_system_prompt || "";

    $("range-vad").value = s.vad_sensitivity ?? 0.018;
    $("lbl-vad").textContent = s.vad_sensitivity ?? 0.018;
    $("chk-noise-gate").checked = s.noise_gate_enabled !== false;
    $("chk-mic-muted").checked = Boolean(s.mic_muted);
    $("chk-wake-word").checked = Boolean(s.wake_word_enabled);
    $("chk-continuous").checked = s.continuous_conversation !== false;
    $("chk-interrupt").checked = s.voice_interruption !== false;
    $("chk-tts-enabled").checked = s.tts_enabled !== false;
    $("sel-language").value = s.language || "auto";
    $("sel-tts-voice").value = s.tts_voice || "en-IN-NeerjaNeural";

    $("chk-min-tray").checked = s.minimize_to_tray !== false;
    $("chk-win-startup").checked = Boolean(s.start_with_windows);
    $("chk-greeting").checked = s.startup_greeting_enabled !== false;
    $("input-greeting").value = s.startup_greeting_text || "Hello Devil, how are you?";
    $("chk-low-power").checked = s.low_power_mode !== false;
    $("chk-reduced-motion").checked = Boolean(s.reduced_motion);
    IRISCore.setReducedMotion(Boolean(s.reduced_motion));
  }

  // ------------------------------------------------------------- Bootstrap
  async function markCheck(name, delay) {
    await new Promise((r) => setTimeout(r, delay));
    const el = document.querySelector(`.check-row[data-check="${name}"]`);
    if (el) el.classList.add("ok");
  }

  async function init() {
    const noSplash = new URLSearchParams(location.search).has("nosplash");
    const boot = await api("/api/bootstrap");
    appState.boot = boot;
    appState.settings = boot.settings || {};
    await markCheck("backend", noSplash ? 0 : 180);

    $("sel-gemini-model").innerHTML = (boot.models || []).map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join("");
    $("sel-personality").innerHTML = Object.entries(boot.personalities || {}).map(([k, v]) => `<option value="${esc(k)}">${esc(v.name)}</option>`).join("");
    $("sel-tts-voice").innerHTML = (boot.voices || []).map((v) => `<option value="${esc(v.id)}">${esc(v.label)}</option>`).join("");
    $("about-version").textContent = boot.app.version;
    $("about-datadir").textContent = boot.app.data_dir;

    renderVault(boot.vault || {});
    await markCheck("vault", noSplash ? 0 : 180);

    renderPermissions(boot.permissions || {});
    if (boot.voice_status) applyVoiceStatus(boot.voice_status);
    syncSettingsUI();
    await markCheck("audio", noSplash ? 0 : 160);
    await markCheck("privacy", noSplash ? 0 : 180);

    connectWS();
    await startNewConversation();
    loadNotifications();

    const initView = new URLSearchParams(location.search).get("view");
    if (initView && VIEW_TITLES[initView]) switchView(initView);

    $("splash-screen").classList.add("fade-out");
    $("app-shell").classList.remove("hidden");
    if (noSplash) $("splash-screen").remove();
    else setTimeout(() => $("splash-screen").remove(), 500);

    if (appState.settings.startup_greeting_enabled && appState.settings.tts_enabled) {
      speakText(appState.settings.startup_greeting_text || "Hello Devil, how are you?");
    }
    // Native Python wake-word service auto-starts on backend when enabled (no button click needed)
  }

  init();
})();
