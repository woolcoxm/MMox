// Mox Voice Room renderer — connection, captions, controls and audio orchestration.
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const els = {
    app: $('app'), pinBtn: $('pinBtn'), minBtn: $('minBtn'), closeBtn: $('closeBtn'),
    studioBtn: $('studioBtn'), studioCompactBtn: $('studioCompactBtn'),
    onAirLabel: $('onAirLabel'), avatar: $('avatar'), stage: $('stage'),
    hudChannel: $('hudChannel'), hudModel: $('hudModel'),
    liveCaption: $('liveCaption'), liveTag: $('liveTag'), liveText: $('liveText'),
    statusLabel: $('statusLabel'), statusDetail: $('statusDetail'), latencyReadout: $('latencyReadout'),
    metricReply: $('metricReply'), metricBarge: $('metricBarge'),
    conversation: $('conversation'), emptyConvo: $('emptyConvo'),
    wakeBtn: $('wakeBtn'), wakeLabel: $('wakeLabel'), voiceBtn: $('voiceBtn'), voiceLabel: $('voiceLabel'),
    stopBtn: $('stopBtn'), resetBtn: $('resetBtn'), composer: $('composer'), textInput: $('textInput'),
    sendBtn: $('sendBtn'), toasts: $('toasts'), bootShade: $('bootShade'), bootText: $('bootText'),
  };

  const VOICE_INFO = {
    af_heart: { label: 'HEART', title: 'Heart — warm, natural American voice' },
    af_nova: { label: 'NOVA', title: 'Nova — bright, crisp American voice' },
    bf_emma: { label: 'EMMA', title: 'Emma — polished British voice' },
    bf_isabella: { label: 'ISABELLA', title: 'Isabella — soft British voice' },
  };
  const STATE_LABELS = {
    booting: 'WAKING', idle: 'ASLEEP', listening: 'LISTENING', thinking: 'THINKING', speaking: 'SPEAKING', offline: 'OFFLINE',
  };
  const HUD_STATES = {
    booting: 'STANDBY', idle: 'STANDBY', listening: 'LISTENING', thinking: 'THINKING', speaking: 'ON AIR', offline: 'OFFLINE',
  };
  const STATE_TO_AVATAR = { booting: 'idle', idle: 'idle', listening: 'listening', thinking: 'thinking', speaking: 'speaking', offline: 'offline' };

  const state = {
    ws: null,
    connected: false,
    everConnected: false,
    reconnectAttempts: 0,
    reconnectTimer: null,
    serverState: 'booting',
    stateDetail: '',
    engaged: false,
    wantListen: false,
    micStarting: false,
    assistantName: 'Mox',
    voice: 'af_heart',
    voices: ['af_heart', 'af_nova', 'bf_emma', 'bf_isabella'],
    speed: 1.03,
    speechGen: null,
    speechSampleRate: 24000,
    speechStartedAt: 0,
    serverEndGen: null,
    userSpeaking: false,
    turns: new Map(),
    nextNo: 1,
    bargeDetectedAt: null,
    bargeRun: 0,
    lastBarge: null,
    lastReply: null,
    lastMetrics: null,
    captionTimer: null,
    captionToken: 0,
    closing: false,
    studioMode: false,
  };

  const avatar = new window.MoxAvatar(els.avatar);

  const player = new window.MoxAudio.Player({
    onPlaybackEnded(gen) {
      send({ type: 'playback.ended', generation: gen });
    },
    onFirstScheduled(gen) {
      send({ type: 'playback.started', generation: gen });
    },
  });

  const capture = new window.MoxAudio.Capture({ onFrame: handleMicFrame });

  // ------------------------------------------------------------- WebSocket
  function wsUrl() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    return `${proto}://${location.host}/ws`;
  }

  function send(payload) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return false;
    try {
      state.ws.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  function connect() {
    clearTimeout(state.reconnectTimer);
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) return;
    let ws;
    try {
      const token = new URLSearchParams(location.search).get('token') || '';
      ws = new WebSocket(wsUrl(), token ? ['mox-v1', `mox-token.${token}`] : ['mox-v1']);
    } catch {
      scheduleReconnect();
      return;
    }
    state.ws = ws;
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => {
      if (state.ws !== ws) return;
      // The server greets us with session.hello. No client hello needed.
      setBootText('LINKING TO LOCAL NODE');
      els.bootShade.classList.remove('hidden');
    };
    ws.onmessage = (event) => {
      if (state.ws !== ws) return;
      handleMessage(event.data).catch((error) => console.error('message handling failed', error));
    };
    ws.onclose = (event) => {
      if (state.ws !== ws) return;
      state.ws = null;
      handleDisconnect(event && event.code === 4401);
    };
    ws.onerror = () => {};
  }

  function scheduleReconnect() {
    clearTimeout(state.reconnectTimer);
    if (state.closing) return;
    const delay = Math.min(5000, 500 * Math.pow(1.55, state.reconnectAttempts)) + Math.random() * 250;
    state.reconnectAttempts++;
    state.reconnectTimer = setTimeout(() => connect(), delay);
  }

  function handleDisconnect(authRejected = false) {
    state.connected = false;
    state.engaged = false;
    state.wantListen = false;
    state.micStarting = false;
    state.serverState = 'offline';
    state.stateDetail = '';
    state.speechGen = null;
    state.serverEndGen = null;
    state.userSpeaking = false;
    state.bargeDetectedAt = null;
    state.bargeRun = 0;
    try {
      capture.stop();
    } catch {}
    player.cancel();
    hideLiveCaption();
    avatar.setState('offline');
    syncUi();
    setBootText(authRejected ? 'LOCAL NODE REJECTED THIS WINDOW — REOPEN MOX' : 'RECONNECTING TO LOCAL NODE');
    els.bootShade.classList.remove('hidden');
    if (authRejected) {
      toast('The local node rejected this window. Close and reopen Mox from pnpm start.', 'error', 9000);
      return;
    }
    scheduleReconnect();
  }

  function setBootText(text) {
    els.bootText.textContent = text;
  }

  async function handleMessage(data) {
    if (data instanceof ArrayBuffer) {
      handleSpeechFrame(data);
      return;
    }
    let msg;
    try {
      msg = JSON.parse(data);
    } catch {
      return;
    }
    if (!msg || typeof msg.type !== 'string') return;

    switch (msg.type) {
      case 'session.hello':
        handleHello(msg);
        break;
      case 'state':
        handleState(msg);
        break;
      case 'transcript.delta':
        handleUserPartial(msg);
        break;
      case 'transcript.final':
        handleUserFinal(msg);
        break;
      case 'voice.speech_start':
        state.userSpeaking = true;
        hideLiveCaption();
        avatar.react('heard');
        break;
      case 'assistant.delta':
        handleAssistantDelta(msg);
        break;
      case 'assistant.final':
        handleAssistantFinal(msg);
        break;
      case 'speech.begin':
        handleSpeechBegin(msg);
        break;
      case 'speech.end':
        if (msg.generation === state.speechGen) {
          state.serverEndGen = msg.generation;
          player.markServerEnd(msg.generation);
        }
        break;
      case 'speech.cancel':
        handleSpeechCancel(msg);
        break;
      case 'turn.metrics':
        if (msg.metrics) {
          state.lastMetrics = msg.metrics;
          state.lastReply = computeReplyMs(msg.metrics) ?? state.lastReply;
          updateLatencyHud();
        }
        break;
      case 'settings.applied':
        if (Array.isArray(msg.voices) && msg.voices.length) state.voices = msg.voices;
        if (typeof msg.voice === 'string') state.voice = msg.voice;
        if (typeof msg.speed === 'number') state.speed = msg.speed;
        updateVoiceUi();
        break;
      case 'history.cleared':
        clearConversation();
        break;
      case 'error':
        handleServerError(msg);
        break;
      case 'pong':
        break;
      default:
        break;
    }
  }

  function handleHello(msg) {
    const wasConnected = state.connected;
    state.connected = true;
    const config = msg.config || {};
    state.assistantName = msg.assistantName || config.assistantName || 'Mox';
    state.voices = Array.isArray(config.voices) && config.voices.length ? config.voices : state.voices;
    state.voice = config.voice || state.voice;
    state.speed = typeof config.speed === 'number' ? config.speed : state.speed;
    try {
      const saved = localStorage.getItem('mox.voice');
      if (saved && state.voices.includes(saved)) state.voice = saved;
    } catch {}
    if (!wasConnected) {
      state.serverState = msg.state || 'idle';
      state.engaged = false;
      state.wantListen = false;
      state.micStarting = false;
      state.stateDetail = '';
      state.speechGen = null;
      state.serverEndGen = null;
      state.userSpeaking = false;
      if (state.everConnected) {
        clearConversation();
        toast('Local node reconnected — fresh conversation.', 'good', 3200);
      }
    }
    state.everConnected = true;
    state.reconnectAttempts = 0;
    els.hudModel.textContent = `${String(config.llmModel || 'local').toUpperCase()} · LOCAL SPEECH`;
    els.textInput.placeholder = `Type to ${state.assistantName} if the mic isn't handy…`;
    els.wakeBtn.title = `Wake / sleep ${state.assistantName} (Ctrl+Shift+Space)`;
    updateVoiceUi();
    if (!config.voice || state.voice !== config.voice || (typeof config.speed === 'number' && state.speed !== config.speed)) {
      send({ type: 'settings', voice: state.voice, speed: state.speed });
    }
    els.bootShade.classList.add('hidden');
    syncUi();
    if (els.emptyConvo && !els.conversation.querySelector('.msg')) {
      renderEmptyCopy();
    }
  }

  function handleState(msg) {
    const prev = state.serverState;
    const next = ['idle', 'listening', 'thinking', 'speaking', 'offline'].includes(msg.state) ? msg.state : state.serverState;
    state.serverState = next;
    state.stateDetail = msg.detail || '';
    state.engaged = !!msg.engaged;
    if (next === 'idle') {
      state.wantListen = false;
      state.micStarting = false;
      state.bargeDetectedAt = null;
      state.bargeRun = 0;
      if (capture.active) capture.stop();
      if (state.speechGen !== null || player.activeGen !== null) {
        player.cancel();
        state.speechGen = null;
        state.serverEndGen = null;
      }
      hideLiveCaption();
    } else if (next === 'listening') {
      if (msg.engaged) state.wantListen = true;
      if (els.liveCaption.dataset.role === 'assistant' && els.liveText.textContent.trim() === '…') hideLiveCaption();
    } else if (next === 'thinking') {
      if (state.wantListen) state.userSpeaking = false;
      hideLiveCaption();
      setLiveCaption('assistant', '…');
    } else if (next === 'speaking') {
      state.bargeDetectedAt = null;
      state.bargeRun = 0;
    }
    if (prev !== next) {
      if (next === 'listening' || next === 'speaking') avatar.pulseGlitch(0.18);
    }
    syncUi();
  }

  function handleUserPartial(msg) {
    if (msg.role !== 'user') return;
    state.userSpeaking = true;
    setLiveCaption('user', msg.text || '');
  }

  function handleUserFinal(msg) {
    if (msg.role !== 'user') return;
    state.userSpeaking = false;
    if (els.liveCaption.dataset.role === 'user') hideLiveCaption();
    if (msg.text && msg.text.trim()) appendUserMessage(msg.text.trim());
  }

  function handleAssistantDelta(msg) {
    const text = msg.text || '';
    const turn = ensureAssistantTurn(msg.turnId);
    turn.raw += text;
    turn.text = prettyDisplay(turn.raw);
    turn.textEl.textContent = turn.text;
    turn.el.classList.add('streaming');
    turn.done = false;
    setLiveCaption('assistant', tailText(turn.text, 250));
    scrollConversation();
  }

  function handleAssistantFinal(msg) {
    const turn = ensureAssistantTurn(msg.turnId);
    if (typeof msg.text === 'string' && msg.text.trim()) {
      turn.raw = msg.text;
      turn.text = prettyDisplay(msg.text);
      turn.textEl.textContent = turn.text;
    }
    turn.el.classList.remove('streaming');
    turn.done = true;
    if (msg.interrupted) {
      turn.el.classList.add('interrupted');
      setTurnFlag(turn.metaEl, true);
    } else {
      turn.el.classList.remove('interrupted');
      setTurnFlag(turn.metaEl, false);
    }
    if (msg.metrics) {
      state.lastMetrics = msg.metrics;
      const reply = computeReplyMs(msg.metrics);
      if (reply !== null) state.lastReply = reply;
      updateLatencyHud();
    }
    if (turn.text.trim()) {
      setLiveCaption('assistant', tailText(turn.text, 250));
      clearCaptionSoon(msg.interrupted ? 1700 : 2500);
    } else {
      hideLiveCaption();
    }
    scrollConversation();
  }

  function handleSpeechBegin(msg) {
    state.speechGen = msg.generation;
    state.speechSampleRate = msg.sampleRate || 24000;
    state.speechStartedAt = performance.now();
    state.serverEndGen = null;
    state.bargeDetectedAt = null;
    state.bargeRun = 0;
    player.begin(msg.generation, state.speechSampleRate);
  }

  function handleSpeechFrame(data) {
    if (data.byteLength < 8) return;
    const view = new DataView(data);
    const gen = view.getUint32(0, true);
    const len = view.getUint32(4, true);
    if (len !== data.byteLength - 8) return;
    if (gen !== state.speechGen) return;
    player.enqueue(gen, new Uint8Array(data, 8, len), state.speechSampleRate);
  }

  function handleSpeechCancel(msg) {
    player.cancel();
    if (state.speechGen === msg.generation) state.speechGen = null;
    if (state.serverEndGen === msg.generation) state.serverEndGen = null;
    if (msg.reason === 'barge_in') {
      if (state.bargeDetectedAt !== null) {
        const elapsed = Math.max(0, Math.round(performance.now() - state.bargeDetectedAt));
        if (elapsed < 2500) state.lastBarge = elapsed;
      }
      updateLatencyHud();
    }
    state.bargeDetectedAt = null;
    state.bargeRun = 0;
    avatar.react('interrupt');
  }

  function handleServerError(msg) {
    toast(msg.message || 'Mox hit a local error.', 'error', 4500);
    avatar.react('error');
    if (msg.scope === 'audio' || msg.scope === 'control') console.warn('Mox backend error', msg.detail || msg.message);
  }

  // --------------------------------------------------------------- audio in
  function handleMicFrame(buffer, level) {
    avatar.setMicLevel(level || 0);
    if (state.serverState === 'speaking') {
      if (level > 0.18) {
        state.bargeRun++;
        if (state.bargeRun >= 2 && state.bargeDetectedAt === null) state.bargeDetectedAt = performance.now();
      } else if (state.bargeRun > 0) {
        state.bargeRun--;
      }
    } else {
      state.bargeRun = 0;
    }
    if (state.ws && state.ws.readyState === WebSocket.OPEN && state.engaged) {
      try {
        state.ws.send(buffer);
      } catch {}
    }
  }

  function speechTick() {
    const level = state.serverState === 'speaking' ? player.getLevel() : 0;
    avatar.setSpeechEnergy(level);
    avatar.setMouth(level);
    requestAnimationFrame(speechTick);
  }
  requestAnimationFrame(speechTick);

  // ---------------------------------------------------------------- wake/sleep
  async function toggleWake() {
    if (!state.connected) {
      toast('Still connecting to the local node…', 'error');
      return;
    }
    if (state.micStarting && !state.engaged) {
      // Cancel a wake that is still waiting for the microphone.
      state.wantListen = false;
      send({ type: 'listen.stop' });
      syncUi();
      return;
    }
    if (state.engaged || state.wantListen) {
      await goToSleep();
      return;
    }
    state.wantListen = true;
    state.micStarting = true;
    const started = send({ type: 'listen.start', voice: state.voice, speed: state.speed });
    if (!started) {
      state.wantListen = false;
      state.micStarting = false;
      syncUi();
      toast('The local node is not connected.', 'error');
      return;
    }
    syncUi();
    try {
      await capture.start();
      state.micStarting = false;
      if (!state.wantListen || !state.connected) {
        capture.stop();
      } else {
        const s = capture.settings || {};
        console.info('Mox microphone ready', { echoCancellation: s.echoCancellation, sampleRate: s.sampleRate, noiseSuppression: s.noiseSuppression });
        if (s.echoCancellation === false) {
          toast('Heads up: Windows did not report echo cancellation on this mic. Headset mode is safest.', 'error', 6500);
        }
      }
    } catch (error) {
      state.micStarting = false;
      state.wantListen = false;
      state.engaged = false;
      if (state.serverState === 'listening') state.serverState = 'idle';
      try {
        send({ type: 'listen.stop' });
      } catch {}
      try {
        capture.stop();
      } catch {}
      const name = (error && error.name) || '';
      let message = 'I could not open the microphone.';
      if (name === 'NotAllowedError' || name === 'SecurityError') message = 'Microphone permission was blocked. Allow microphone access for Mox, then press WAKE MOX again.';
      else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') message = 'No microphone was found. Connect your JBL headset and press WAKE MOX again.';
      else if (name === 'NotReadableError') message = 'The microphone is busy in another app. Close that app, then try again.';
      toast(message, 'error', 7000);
      console.warn('Microphone start failed', error);
    }
    syncUi();
  }

  async function goToSleep() {
    state.wantListen = false;
    state.micStarting = false;
    send({ type: 'listen.stop' });
    state.bargeDetectedAt = null;
    state.bargeRun = 0;
    try {
      capture.stop();
    } catch {}
    player.cancel();
    state.speechGen = null;
    state.serverEndGen = null;
    syncUi();
  }

  function stopSpeaking() {
    if (!state.connected) return;
    if (state.serverState !== 'thinking' && state.serverState !== 'speaking') return;
    player.cancel();
    state.speechGen = null;
    state.serverEndGen = null;
    state.bargeDetectedAt = null;
    state.bargeRun = 0;
    send({ type: 'interrupt' });
  }

  function sendTypedMessage() {
    const text = els.textInput.value.trim();
    if (!text) return;
    if (!state.connected) {
      toast('Still connecting to the local node…', 'error');
      return;
    }
    const ok = send({ type: 'text', text });
    if (!ok) {
      toast('The local node is not connected.', 'error');
      return;
    }
    els.textInput.value = '';
    state.userSpeaking = false;
    hideLiveCaption();
  }

  // -------------------------------------------------------------- UI helpers
  function voiceInfo(id) {
    return VOICE_INFO[id] || { label: String(id || '').replace(/^[a-z]{2}_/, '').toUpperCase(), title: id };
  }

  function updateVoiceUi() {
    const info = voiceInfo(state.voice);
    els.voiceLabel.textContent = info.label;
    els.voiceBtn.title = `${info.title} — click to switch voice`;
    els.voiceBtn.setAttribute('aria-label', `Current voice: ${info.title}. Click to switch.`);
  }

  function cycleVoice() {
    if (!state.connected || !state.voices.length) return;
    const index = Math.max(0, state.voices.indexOf(state.voice));
    state.voice = state.voices[(index + 1) % state.voices.length];
    try {
      localStorage.setItem('mox.voice', state.voice);
    } catch {}
    send({ type: 'settings', voice: state.voice, speed: state.speed });
    updateVoiceUi();
  }

  function syncUi() {
    const s = state.serverState;
    els.app.dataset.state = s;
    els.app.dataset.connected = String(state.connected);
    els.app.dataset.engaged = String(state.engaged);
    els.statusLabel.textContent = STATE_LABELS[s] || s.toUpperCase();
    const detail = state.stateDetail ? state.stateDetail.trim() : '';
    const genericDetail = ['listening…', 'listening...', 'thinking…', 'thinking...', 'speaking…', 'speaking...', 'asleep.', 'ready.'];
    els.statusDetail.textContent = detail && !genericDetail.includes(detail.toLowerCase()) ? `// ${detail.toUpperCase()}` : '';
    els.hudChannel.textContent = HUD_STATES[s] || 'STANDBY';
    els.onAirLabel.textContent = state.engaged ? 'ON AIR' : 'OFF AIR';
    if (state.micStarting && !state.engaged) {
      els.wakeLabel.textContent = 'OPENING MIC…';
    } else if (state.engaged || state.wantListen) {
      els.wakeLabel.textContent = 'GO TO SLEEP';
    } else {
      els.wakeLabel.textContent = 'WAKE MOX';
    }
    els.wakeBtn.disabled = !state.connected;
    els.wakeBtn.classList.toggle('is-awake', state.engaged || state.wantListen);
    els.voiceBtn.disabled = !state.connected;
    els.resetBtn.disabled = !state.connected;
    els.stopBtn.disabled = !state.connected || !(s === 'thinking' || s === 'speaking');
    els.textInput.disabled = !state.connected;
    els.sendBtn.disabled = !state.connected;
    avatar.setState(STATE_TO_AVATAR[s] || 'idle');
    if (!els.conversation.querySelector('.msg')) renderEmptyCopy();
  }

  function tailText(text, max) {
    const clean = String(text || '').trim();
    if (clean.length <= max) return clean;
    return `…${clean.slice(-max)}`;
  }

  function setLiveCaption(role, text) {
    clearTimeout(state.captionTimer);
    state.captionTimer = null;
    state.captionToken++;
    els.liveCaption.dataset.role = role || '';
    els.liveText.textContent = text || '';
    els.liveCaption.classList.toggle('show', !!text);
  }

  function hideLiveCaption() {
    clearTimeout(state.captionTimer);
    state.captionTimer = null;
    state.captionToken++;
    els.liveCaption.classList.remove('show');
    els.liveText.textContent = '';
    els.liveCaption.dataset.role = '';
  }

  function clearCaptionSoon(delay) {
    const token = ++state.captionToken;
    clearTimeout(state.captionTimer);
    state.captionTimer = setTimeout(() => {
      if (state.captionToken !== token) return;
      els.liveCaption.classList.remove('show');
      els.liveText.textContent = '';
      els.liveCaption.dataset.role = '';
      state.captionTimer = null;
    }, delay);
  }

  function scrollConversation() {
    els.conversation.scrollTop = els.conversation.scrollHeight;
  }

  function refreshEmptyState() {
    const hasMessages = !!els.conversation.querySelector('.msg');
    els.emptyConvo.style.display = hasMessages ? 'none' : '';
    if (!hasMessages) {
      renderEmptyCopy();
      els.conversation.appendChild(els.emptyConvo);
    }
  }

  function addKey(kbdText) {
    const k = document.createElement('kbd');
    k.textContent = kbdText;
    return k;
  }

  function renderEmptyCopy() {
    const e = els.emptyConvo;
    e.textContent = '';
    if (!state.connected) {
      e.textContent = state.serverState === 'offline' ? 'Reconnecting to the local voice node…' : 'Waking the local voice node…';
      return;
    }
    if (state.engaged || ['listening', 'thinking', 'speaking'].includes(state.serverState)) {
      e.append('I\'m listening. Just talk — or type below if you would rather. ');
      e.append(document.createElement('br'));
      e.append('Press ');
      e.append(addKey('Esc'));
      e.append(' if you need to stop me mid-thought.');
      e.style.display = '';
      return;
    }
    e.append('A voice in the room. Click ');
    const b = document.createElement('b');
    b.textContent = 'WAKE MOX';
    e.append(b, ' or press ');
    for (const [i, key] of ['Ctrl', 'Shift', 'Space'].entries()) {
      if (i) e.append('+');
      e.append(addKey(key));
    }
    e.append('.');
    e.style.display = '';
  }

  function appendUserMessage(text) {
    const msg = document.createElement('div');
    msg.className = 'msg user';
    msg.dataset.no = String(state.nextNo++);
    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    meta.textContent = 'YOU';
    const body = document.createElement('div');
    body.className = 'msg-text';
    body.textContent = text;
    msg.append(meta, body);
    els.conversation.appendChild(msg);
    refreshEmptyState();
    scrollConversation();
    return msg;
  }

  function setTurnFlag(metaEl, interrupted) {
    const old = metaEl.querySelector('.msg-flag');
    if (old) old.remove();
    if (interrupted) {
      const flag = document.createElement('span');
      flag.className = 'msg-flag';
      flag.textContent = ' · INTERRUPTED';
      metaEl.appendChild(flag);
    }
  }

  function ensureAssistantTurn(turnId) {
    const key = turnId === undefined || turnId === null ? 'unknown' : String(turnId);
    let turn = state.turns.get(key);
    if (turn) return turn;
    const msg = document.createElement('div');
    msg.className = 'msg assistant streaming';
    msg.dataset.no = String(state.nextNo++);
    const meta = document.createElement('div');
    meta.className = 'msg-meta';
    meta.textContent = 'MOX';
    const body = document.createElement('div');
    body.className = 'msg-text';
    msg.append(meta, body);
    els.conversation.appendChild(msg);
    turn = { key, el: msg, metaEl: meta, textEl: body, raw: '', text: '', done: false };
    state.turns.set(key, turn);
    refreshEmptyState();
    scrollConversation();
    return turn;
  }

  function clearConversation() {
    for (const child of [...els.conversation.children]) {
      if (child !== els.emptyConvo) child.remove();
    }
    state.turns.clear();
    state.nextNo = 1;
    refreshEmptyState();
    state.lastReply = null;
    state.lastBarge = null;
    state.lastMetrics = null;
    updateLatencyHud();
  }

  function updateLatencyHud() {
    if (typeof state.lastReply === 'number' && isFinite(state.lastReply)) {
      els.metricReply.textContent = formatDuration(state.lastReply);
    } else {
      els.metricReply.textContent = '—';
    }
    if (typeof state.lastBarge === 'number' && isFinite(state.lastBarge)) {
      els.metricBarge.textContent = `${Math.round(state.lastBarge)}ms`;
    } else {
      els.metricBarge.textContent = '—';
    }
    const m = state.lastMetrics;
    if (m) {
      const parts = [];
      if (m.endpoint_silence_ms != null) parts.push(`endpoint ${Math.round(m.endpoint_silence_ms)}ms`);
      if (m.stt_ms != null) parts.push(`STT ${Math.round(m.stt_ms)}ms`);
      if (m.llm_ttft_ms != null) parts.push(`model first token ${Math.round(m.llm_ttft_ms)}ms`);
      if (m.tts_first_ms != null) parts.push(`TTS first ${Math.round(m.tts_first_ms)}ms`);
      if (m.first_audio_ms != null) parts.push(`first audio from turn start ${Math.round(m.first_audio_ms)}ms`);
      if (m.tts_audio_ms != null) parts.push(`audio ${Math.round(m.tts_audio_ms)}ms`);
      if (m.interrupted) parts.push('interrupted');
      els.latencyReadout.title = parts.join(' · ') || 'No timings yet';
    }
  }

  function computeReplyMs(m) {
    if (!m) return null;
    if (typeof m.first_audio_ms !== 'number' || !isFinite(m.first_audio_ms)) return null;
    const extras = (typeof m.endpoint_silence_ms === 'number' ? m.endpoint_silence_ms : 0) +
      (typeof m.stt_ms === 'number' ? m.stt_ms : 0);
    return extras + m.first_audio_ms;
  }

  function prettyDisplay(text) {
    return String(text || '')
      .replace(/```[a-zA-Z0-9_+-]*\n?/g, '')
      .replace(/```/g, '')
      .replace(/`([^`\n]+)`/g, '$1')
      .replace(/\*\*([^*\n]+)\*\*/g, '$1')
      .replace(/__([^_\n]+)__/g, '$1')
      .replace(/^#{1,6}\s+/gm, '');
  }

  function formatDuration(ms) {
    if (ms >= 1000) return `${(ms / 1000).toFixed(ms >= 10000 ? 0 : 2)}s`;
    return `${Math.round(ms)}ms`;
  }

  function toast(message, kind = 'info', duration = 4500) {
    const node = document.createElement('div');
    node.className = `toast ${kind}`;
    node.textContent = message;
    els.toasts.appendChild(node);
    while (els.toasts.children.length > 4) els.toasts.firstElementChild.remove();
    setTimeout(() => {
      node.classList.add('out');
      setTimeout(() => node.remove(), 360);
    }, duration);
  }

  // ------------------------------------------------------------ shell + input
  function setupShell() {
    if (!window.voiceRoom) {
      document.body.classList.add('no-shell');
      return;
    }
    els.minBtn.addEventListener('click', () => window.voiceRoom.windowControls.minimize());
    els.closeBtn.addEventListener('click', () => {
      state.closing = true;
      window.voiceRoom.windowControls.close();
    });
    els.pinBtn.addEventListener('click', async () => {
      const pinned = await window.voiceRoom.windowControls.togglePin();
      els.pinBtn.classList.toggle('active', pinned);
      els.pinBtn.setAttribute('aria-pressed', String(pinned));
      sethint(`Always on top ${pinned ? 'on' : 'off'}`, 'good', 1800);
    });
    window.voiceRoom.onShortcutToggle(() => {
      toggleWake();
    });
    window.voiceRoom.app.info().then((info) => {
      els.pinBtn.classList.toggle('active', !!info.pinned);
      els.pinBtn.setAttribute('aria-pressed', String(!!info.pinned));
      els.pinBtn.title = `Always on top: ${info.pinned ? 'on' : 'off'} — click to toggle`;
    }).catch(() => {});
  }

  // Alias kept local for the pin handler before `toast` is hoisted as a function declaration.
  function sethint(message, kind, duration) {
    toast(message, kind, duration);
  }

  function setupEvents() {
    els.wakeBtn.addEventListener('click', () => {
      toggleWake();
    });
    els.voiceBtn.addEventListener('click', cycleVoice);
    els.stopBtn.addEventListener('click', stopSpeaking);
    els.resetBtn.addEventListener('click', () => {
      if (!state.connected) return;
      send({ type: 'reset' });
    });
    els.composer.addEventListener('submit', (event) => {
      event.preventDefault();
      sendTypedMessage();
    });
    els.studioBtn?.addEventListener('click', () => toggleStudio());
    els.studioCompactBtn?.addEventListener('click', () => toggleStudio(false));
    window.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        if (document.activeElement === els.textInput) {
          els.textInput.blur();
          event.preventDefault();
          return;
        }
        if (state.serverState === 'thinking' || state.serverState === 'speaking') {
          event.preventDefault();
          stopSpeaking();
        }
      }
    });
    window.addEventListener('pointermove', (event) => {
      const nx = (event.clientX / Math.max(1, window.innerWidth) - 0.5) * 2;
      const ny = (event.clientY / Math.max(1, window.innerHeight) - 0.5) * 2;
      avatar.setPointer(nx, ny);
    });
    window.addEventListener('pointerleave', () => avatar.setPointer(0, 0));
    window.addEventListener('beforeunload', () => {
      state.closing = true;
      try {
        if (state.connected) send({ type: 'listen.stop' });
        capture.stop();
      } catch {}
    });
    document.addEventListener('visibilitychange', () => {
      // Electron runs with backgroundThrottling disabled; no suspension here.
      if (!document.hidden && state.serverState === 'offline') connect();
    });
  }

  async function toggleStudio(force) {
    const next = typeof force === 'boolean' ? force : !state.studioMode;
    if (window.voiceRoom?.windowControls?.setMode) {
      try {
        await window.voiceRoom.windowControls.setMode(next ? 'studio' : 'compact');
      } catch (error) {
        console.warn('window resize failed', error);
      }
    }
    applyStudioMode(next);
  }

  function applyStudioMode(on) {
    state.studioMode = !!on;
    els.app.classList.toggle('mode-studio', state.studioMode);
    if (els.studioBtn) {
      els.studioBtn.textContent = state.studioMode ? 'COMPACT' : 'STUDIO';
      els.studioBtn.title = state.studioMode ? 'Back to the compact companion' : 'Open the Studio control room';
    }
    document.dispatchEvent(new CustomEvent('mox:studio-mode', { detail: { studio: state.studioMode } }));
  }

  function boot() {
    setupShell();
    setupEvents();
    updateVoiceUi();
    updateLatencyHud();
    syncUi();
    connect();
  }

  boot();
})();
