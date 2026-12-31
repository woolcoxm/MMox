// Mox Studio — control room for the native harness (agents, LLM stream, Twitch).
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const els = {
    app: $('app'),
    twitchMeta: $('twitchMeta'), twitchStatus: $('twitchStatus'), goLiveBtn: $('goLiveBtn'),
    taskInput: $('studioTaskInput'), startBtn: $('studioStartBtn'), cancelBtn: $('studioCancelBtn'),
    taskState: $('studioTaskState'), workspace: $('studioWorkspace'), taskNow: $('studioTaskNow'),
    roster: $('agentRoster'), rosterMeta: $('studioRosterMeta'),
    workViewMeta: $('workPaneMeta'), tabs: [...document.querySelectorAll('.work-tab')],
    panes: [...document.querySelectorAll('.work-pane-body')],
    planPane: $('panePlan'), changesPane: $('paneChanges'), approvalsPane: $('paneApprovals'),
    llmPane: $('paneLlm'), llmAgentName: $('llmAgentName'), llmMeta: $('llmMeta'), llmStream: $('llmStream'),
    changesBadge: $('changesBadge'), approvalsBadge: $('approvalsBadge'),
    feed: $('activityFeed'), feedMeta: $('feedMeta'), toasts: $('toasts'),
  };

  const AGENT_ORDER = ['presence', 'foreman', 'implementer', 'reviewer'];
  const AGENT_DEFAULT = {
    presence: { id: 'presence', role: 'Voice presence', name: 'Mox', model: '', status: 'online', activity: 'Voice room', tokensIn: 0, tokensOut: 0, toolCalls: 0 },
    foreman: { id: 'foreman', role: 'Foreman', name: 'Mox Foreman', model: '', status: 'standby', activity: 'Waiting for a task', tokensIn: 0, tokensOut: 0, toolCalls: 0 },
    implementer: { id: 'implementer', role: 'Implementer', name: 'Mox Implementer', model: '', status: 'standby', activity: 'Waiting for a task', tokensIn: 0, tokensOut: 0, toolCalls: 0 },
    reviewer: { id: 'reviewer', role: 'Reviewer', name: 'Mox Reviewer', model: '', status: 'standby', activity: 'Waiting for a task', tokensIn: 0, tokensOut: 0, toolCalls: 0 },
  };
  const TASK_STATE_LABEL = {
    queued: 'QUEUED', planning: 'FOREMAN PLANNING', implementing: 'IMPLEMENTER WORKING',
    reviewing: 'REVIEWER CHECKING', remediating: 'IMPLEMENTER REVISING',
    waiting_approval: 'HUMAN APPROVAL NEEDED',
    completed: 'COMPLETE', needs_attention: 'NEEDS ATTENTION', failed: 'FAILED', cancelled: 'CANCELLED',
  };
  const BUSY_STATES = new Set(['queued', 'planning', 'implementing', 'reviewing', 'remediating', 'waiting_approval']);

  const S = {
    ws: null, connected: false, reconnectTimer: null, reconnectAttempts: 0,
    workspace: null, config: {}, agents: new Map(), task: null, approvals: new Map(),
    activitySeen: new Set(), feedCount: 0, streams: new Map(), currentLlmAgent: null,
    llmPending: false, tab: 'plan', stream: { state: 'offline', available: false, hasKey: false, error: '' },
    lastStreamError: '', lastSubmitted: '', bounds: null, streamTicker: null,
    restartArmed: false, restarting: false, restartTimer: null,
  };

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtNum(n) {
    n = Number(n) || 0;
    if (n >= 1000000) return `${(n / 1000000).toFixed(1)}m`;
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
    return String(n);
  }

  function fmtClock(ts) {
    const d = new Date((Number(ts) || 0) * 1000);
    return d.toLocaleTimeString('en-GB', { hour12: false });
  }

  function toast(message, kind = 'info', duration = 4500) {
    if (!els.toasts) return;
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

  function send(payload) {
    if (!S.ws || S.ws.readyState !== WebSocket.OPEN) return false;
    try {
      S.ws.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  // --------------------------------------------------------------- websocket
  function connect() {
    clearTimeout(S.reconnectTimer);
    if (S.ws && (S.ws.readyState === WebSocket.OPEN || S.ws.readyState === WebSocket.CONNECTING)) return;
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const token = new URLSearchParams(location.search).get('token') || '';
    let ws;
    try {
      ws = new WebSocket(`${proto}://${location.host}/ws/harness`, token ? ['mox-v1', `mox-token.${token}`] : ['mox-v1']);
    } catch {
      scheduleReconnect();
      return;
    }
    S.ws = ws;
    ws.onopen = () => {};
    ws.onmessage = (event) => {
      if (S.ws !== ws) return;
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }
      handle(msg);
    };
    ws.onclose = () => {
      if (S.ws !== ws) return;
      S.ws = null;
      S.connected = false;
      renderControls();
      renderAgents();
      scheduleReconnect();
    };
    ws.onerror = () => {};
  }

  function scheduleReconnect() {
    clearTimeout(S.reconnectTimer);
    const delay = Math.min(5000, 500 * Math.pow(1.5, S.reconnectAttempts++)) + Math.random() * 200;
    S.reconnectTimer = setTimeout(connect, delay);
  }

  // ---------------------------------------------------------------- dispatch
  function handle(msg) {
    switch (msg.type) {
      case 'harness.hello':
        applySnapshot(msg);
        break;
      case 'harness.sync':
        if (msg.state) applySnapshot({ ...msg.state, type: 'harness.hello' });
        break;
      case 'harness.agent':
        if (msg.agent) {
          S.agents.set(msg.agent.id, msg.agent);
          renderAgents();
          renderControls();
          scheduleLlmRender();
        }
        break;
      case 'harness.task':
        if (msg.task) applyTask(msg.task);
        break;
      case 'harness.activity':
        if (msg.activity) appendActivity(msg.activity, true);
        break;
      case 'harness.llm.reset':
        S.streams.set(msg.agentId, { content: '', reasoning: '', step: msg.step || 0 });
        S.currentLlmAgent = msg.agentId;
        scheduleLlmRender();
        break;
      case 'harness.llm.delta':
        handleLlmDelta(msg);
        break;
      case 'harness.approval.requested':
        if (msg.approval) {
          S.approvals.set(msg.approval.id, msg.approval);
          renderApprovals();
          setTab('approvals');
        }
        break;
      case 'harness.approval.resolved':
        if (msg.approvalId) {
          S.approvals.delete(msg.approvalId);
          renderApprovals();
        }
        break;
      case 'harness.stream':
        if (msg.stream) applyStream(msg.stream);
        break;
      case 'harness.restart.requested':
        scheduleSelfRestart(msg);
        break;
      case 'harness.error':
        if (msg.message) {
          toast(msg.message, 'error', 6500);
          if (S.lastSubmitted && !els.taskInput.value) els.taskInput.value = S.lastSubmitted;
        }
        break;
      default:
        break;
    }
  }

  function applySnapshot(msg) {
    S.connected = true;
    S.reconnectAttempts = 0;
    S.workspace = msg.workspace || null;
    S.config = msg.config || {};
    S.agents = new Map();
    for (const id of AGENT_ORDER) S.agents.set(id, { ...AGENT_DEFAULT[id], ...(S.agents.get(id) || {}) });
    for (const agent of msg.agents || []) S.agents.set(agent.id, agent);
    S.streams = new Map();
    S.currentLlmAgent = null;
    S.approvals = new Map();
    for (const approval of msg.approvals || []) S.approvals.set(approval.id, approval);
    els.feed.textContent = '';
    S.activitySeen = new Set();
    S.feedCount = 0;
    S.task = null;
    if (S.workspace) {
      els.workspace.textContent = `${S.workspace.name} · ${S.workspace.path}`;
      els.workspace.title = S.workspace.path;
    }
    for (const item of msg.activity || []) appendActivity(item, false);
    els.feed.scrollTop = els.feed.scrollHeight;
    if (msg.task) applyTask(msg.task);
    else applyTask(null);
    if (msg.stream) applyStream(msg.stream);
    renderAgents();
    renderApprovals();
    renderControls();
    updateFeedMeta();
    updateStreamMeta();
    renderLlm();
  }

  // ------------------------------------------------------------------ agents
  function presenceActivity() {
    const state = els.app?.dataset.state || 'idle';
    if (!S.connected) return 'Waiting for local node';
    if (state === 'speaking') return 'Speaking live';
    if (state === 'listening') return 'Listening to you';
    if (state === 'thinking') return 'Thinking about a reply';
    return 'Asleep while you work';
  }

  function publicAgent(id) {
    const base = S.agents.get(id) || AGENT_DEFAULT[id] || { id, role: id, name: id, status: 'standby', activity: '', tokensIn: 0, tokensOut: 0, toolCalls: 0 };
    if (id === 'presence') return { ...base, status: S.connected ? 'online' : 'standby', activity: presenceActivity() };
    return base;
  }

  function renderAgents() {
    if (!els.roster) return;
    const parts = [];
    let active = 0;
    for (const id of AGENT_ORDER) {
      const a = publicAgent(id);
      if (a.status === 'running' || a.status === 'waiting') active++;
      const glyph = (a.role || id).trim()[0]?.toUpperCase() || '?';
      const title = [
        `${a.role} — ${a.name}`,
        `Status: ${a.status}`,
        `Activity: ${a.activity || '—'}`,
        `Tokens: ${fmtNum(a.tokensIn)} in / ${fmtNum(a.tokensOut)} out${a.cachedTokens ? ` (${fmtNum(a.cachedTokens)} cached)` : ''}`,
        `LLM calls: ${a.llmCalls || 0} · tool calls: ${a.toolCalls || 0}`,
        a.model ? `Model: ${a.model}` : '',
        a.lastLatencyMs ? `Last step: ${Math.round(a.lastLatencyMs)} ms (first token ${a.lastTtftMs != null ? Math.round(a.lastTtftMs) + ' ms' : '—'})` : '',
      ].filter(Boolean).join('\n');
      parts.push(
        `<div class="agent-card" data-agent="${esc(id)}" data-status="${esc(a.status)}" title="${esc(title)}">` +
          `<div class="agent-top"><span class="agent-glyph">${esc(glyph)}</span><span class="agent-role">${esc((a.role || id).toUpperCase())}</span><i class="agent-dot"></i></div>` +
          `<div class="agent-name">${esc(a.name || id)}</div>` +
          `<div class="agent-activity">${esc(a.activity || 'Waiting for a task')}</div>` +
          `<div class="agent-stats"><span>${fmtNum(a.tokensIn)} in</span><span>${fmtNum(a.tokensOut)} out</span><span>${a.toolCalls || 0} tools</span></div>` +
        `</div>`
      );
    }
    els.roster.innerHTML = parts.join('');
    els.rosterMeta.textContent = `${active} active · ${AGENT_ORDER.length} roles`;
  }

  function observePresence() {
    if (!els.app) return;
    const update = () => { renderAgents(); };
    new MutationObserver(update).observe(els.app, { attributes: true, attributeFilter: ['data-state', 'data-engaged'] });
  }

  // -------------------------------------------------------------------- task
  function applyTask(task) {
    S.task = task || null;
    if (task) {
      S.lastSubmitted = '';
      renderPlan();
      renderChanges();
      renderControls();
      updateWorkMeta();
      renderControlsDone();
    } else {
      renderPlan();
      renderChanges();
      renderControls();
      updateWorkMeta();
      renderControlsDone();
    }
    renderApprovals();
  }

  function renderControlsDone() {
    // Refresh the LLM tab metadata once task/agents changed.
    scheduleLlmRender();
  }

  function taskBusy(task) {
    return !!task && BUSY_STATES.has(task.status);
  }

  function scheduleSelfRestart(msg) {
    if (S.restartArmed || S.restarting) return;
    S.restartArmed = true;
    const reason = String(msg.reason || 'update applied');
    const bridge = window.voiceRoom?.app?.restartBackend;
    if (!bridge) {
      toast('Update applied. Restart Mox (Start Mox.cmd) to load the changes.', 'good', 12000);
      return;
    }
    toast('Update applied. Restarting Mox to load the new code…', 'good', 12000);
    const attempt = async () => {
      if (S.restarting) return;
      if (taskBusy(S.task)) {
        S.restartTimer = setTimeout(attempt, 1500);
        return;
      }
      S.restarting = true;
      try {
        const result = await bridge(reason);
        if (result && result.ok === false) throw new Error(result.error || 'see logs');
      } catch (error) {
        S.restarting = false;
        S.restartArmed = false;
        toast(`Could not restart Mox: ${error?.message || error}`, 'error', 9000);
      }
    };
    // Give Mox time to speak the completion update before the node restarts.
    S.restartTimer = setTimeout(attempt, 8000);
  }

  function renderControls() {
    if (!els.startBtn) return;
    const task = S.task;
    const busy = taskBusy(task) && S.connected;
    els.taskInput.disabled = !S.connected || busy;
    els.startBtn.disabled = !S.connected || busy;
    els.cancelBtn.disabled = !S.connected || !busy;
    let label = 'READY';
    let now = '';
    if (!S.connected) {
      label = 'CONNECTING';
    } else if (task) {
      label = TASK_STATE_LABEL[task.status] || String(task.status).toUpperCase();
      if (task.status === 'completed') {
        const reviewCount = Array.isArray(task.rounds) ? task.rounds.length : 0;
        now = `${Object.keys(task.changes || {}).length} file(s)${task.verdict ? ` · REVIEW ${task.verdict}` : ''}${reviewCount > 1 ? ` · ${reviewCount} ROUNDS` : ''}`;
      }
      else if (task.status === 'needs_attention') {
        const reviewCount = Array.isArray(task.rounds) ? task.rounds.length : 0;
        now = `${Object.keys(task.changes || {}).length} file(s) · REVIEW ${task.verdict || 'UNRESOLVED'}${reviewCount > 1 ? ` · ${reviewCount} ROUNDS` : ''}`;
      }
      else if (task.status === 'failed') now = 'see activity';
      else if (task.status === 'cancelled') now = 'stopped';
      else if (task.status === 'waiting_approval') now = 'look at APPROVALS';
      else if (task.status === 'reviewing') {
        const round = Number(task.reviewRound) || 1;
        const maxRounds = Number(task.maxReviewRounds) || Number(S.config.reviewRounds) || 1;
        now = `ROUND ${round} OF ${maxRounds}`;
      }
      else if (task.status === 'remediating') {
        const round = Number(task.reviewRound) || 1;
        const maxRounds = Number(task.maxReviewRounds) || Number(S.config.reviewRounds) || 1;
        now = `FIXING REVIEW · ROUND ${round} OF ${maxRounds}`;
      }
      else now = task.currentAgentId ? `${task.currentAgentId.toUpperCase()} ACTIVE` : '';
    } else {
      now = 'voice or type';
    }
    if (task && task.restartStatus === 'scheduled') now += `${now ? ' · ' : ''}RESTARTING TO APPLY`;
    else if (task && task.restartRequested && task.restartStatus === 'skipped') now += `${now ? ' · ' : ''}RESTART SKIPPED`;
    els.taskState.textContent = label;
    els.taskState.dataset.status = task ? task.status : '';
    els.taskNow.textContent = now;
    els.workspace.textContent = S.workspace ? `${S.workspace.name} · ${S.workspace.path}` : '—';
    if (S.workspace) els.workspace.title = S.workspace.path;
    if (els.taskInput) {
      els.taskInput.placeholder = S.connected
        ? (taskBusy(task) ? 'Mox is working. Finish or cancel before assigning another task…' : 'Tell Mox what to build, fix, or investigate…')
        : 'Connecting to the Studio control room…';
    }
    if (els.goLiveBtn) {
      const live = S.stream.state === 'live' || S.stream.state === 'starting';
      els.goLiveBtn.textContent = live ? 'STOP STREAM' : 'GO LIVE';
      els.goLiveBtn.classList.toggle('live', live);
      els.goLiveBtn.disabled = !S.connected;
      els.goLiveBtn.title = S.stream.error || (S.stream.hasKey === false
        ? 'Add TWITCH_STREAM_KEY to .env.local without a leading #, then restart Mox and press GO LIVE'
        : 'Stream the Studio window to Twitch');
    }
  }

  function updateWorkMeta() {
    if (!els.workViewMeta) return;
    if (!S.task) {
      els.workViewMeta.textContent = S.workspace ? `WORKSPACE ${S.workspace.name}` : '';
    } else {
      els.workViewMeta.textContent = `${S.task.id.toUpperCase()} · ${String(S.task.status || '').toUpperCase()}`;
    }
  }

  function submitTask() {
    if (!els.taskInput || !S.connected) return;
    const text = els.taskInput.value.trim();
    if (!text) return;
    if (taskBusy(S.task)) {
      toast('Mox is already working. Let it finish or cancel first.', 'info');
      return;
    }
    S.lastSubmitted = text;
    if (send({ type: 'harness.submit_task', instruction: text, source: 'studio' })) {
      els.taskInput.value = '';
      setTab('plan');
    }
  }

  function renderPlan() {
    const pane = els.planPane;
    if (!pane) return;
    const t = S.task;
    pane.textContent = '';
    if (!t) {
      const e = document.createElement('div');
      e.className = 'empty-work';
      e.textContent = 'No job yet. Give Mox a real task above — or just tell him out loud.';
      pane.appendChild(e);
      return;
    }
    const asked = document.createElement('div');
    asked.className = 'plan-task';
    const a = document.createElement('span');
    a.textContent = 'YOU ASKED';
    const b = document.createElement('b');
    b.textContent = t.instruction;
    asked.append(a, b);
    pane.appendChild(asked);
    const planLabel = document.createElement('div');
    planLabel.className = 'plan-result-label';
    planLabel.textContent = 'FOREMAN / PLAN';
    pane.appendChild(planLabel);
    const plan = document.createElement('div');
    plan.className = 'plan-text';
    if (t.plan) plan.textContent = t.plan;
    else if (['completed', 'needs_attention', 'failed', 'cancelled'].includes(t.status)) plan.textContent = '(no plan was written)';
    else plan.textContent = t.status === 'queued' ? 'Waiting to start…' : 'Foreman is reading the project and drawing up a plan…';
    pane.appendChild(plan);

    const completedRounds = Array.isArray(t.rounds) ? t.rounds.filter((r) => r && typeof r === 'object') : [];
    const maxRounds = Number(t.maxReviewRounds) || Number(S.config.reviewRounds) || 1;
    const lastCompleted = completedRounds[completedRounds.length - 1];
    const activeRound = Number(t.reviewRound) || completedRounds.length + 1;
    const reviewIsLive = t.status === 'reviewing'
      && (!lastCompleted || activeRound > Number(lastCompleted.round || 0));
    const liveRound = reviewIsLive
      ? [{ round: activeRound, implementation: t.result || '', review: t.review || '', verdict: t.verdict || '', pending: true }]
      : [];
    const rounds = [...completedRounds, ...liveRound];
    const hasReviewFlow = rounds.length > 0 || t.status === 'remediating';

    if (hasReviewFlow) {
      const loop = document.createElement('div');
      loop.className = 'review-loop-head';
      const loopTitle = document.createElement('span');
      loopTitle.className = 'review-loop-title';
      loopTitle.textContent = 'REVIEW LOOP';
      const loopProgress = document.createElement('span');
      loopProgress.className = 'review-loop-progress';
      if (t.status === 'reviewing') {
        loopProgress.textContent = `ROUND ${activeRound} OF ${maxRounds} · IN REVIEW`;
      } else if (t.status === 'remediating') {
        loopProgress.textContent = `FIXING · ROUND ${activeRound} OF ${maxRounds}`;
      } else {
        loopProgress.textContent = `${completedRounds.length}/${maxRounds} REVIEW${maxRounds === 1 ? '' : 'S'}${t.verdict ? ` · ${t.verdict}` : ''}`;
      }
      loop.append(loopTitle, loopProgress);
      pane.appendChild(loop);

      rounds.forEach((entry, index) => {
        pane.appendChild(renderReviewRound(entry, index, rounds, t.status));
      });

      if (t.status === 'remediating') {
        const notice = document.createElement('div');
        notice.className = 'review-revision';
        const title = document.createElement('b');
        title.textContent = `REVISION ${activeRound} OF ${maxRounds}`;
        const detail = document.createElement('span');
        detail.textContent = 'Implementer is working through the Reviewer’s findings…';
        notice.append(title, detail);
        pane.appendChild(notice);
      }

      // A review-start error has no completed-round record. Keep that failure visible.
      if (t.review && (!rounds.length || rounds[rounds.length - 1].review !== t.review)) {
        pane.appendChild(sectionBlock('REVIEWER / LATEST', 'plan-text', t.review));
      }
    } else {
      if (t.result) {
        pane.appendChild(sectionBlock('IMPLEMENTER / FINAL REPORT', 'plan-text', t.result));
      }
      if (t.review) {
        const wrap = document.createElement('div');
        wrap.className = 'plan-result';
        const label = document.createElement('div');
        label.className = 'plan-result-label review';
        label.textContent = 'REVIEWER';
        wrap.appendChild(label);
        if (t.verdict) {
          wrap.appendChild(planVerdictBadge(t.verdict, false));
        }
        const txt = document.createElement('div');
        txt.className = 'plan-text';
        txt.textContent = t.review;
        wrap.appendChild(txt);
        pane.appendChild(wrap);
      }
    }
    if (t.error) {
      pane.appendChild(sectionBlock('ERROR', 'plan-text', t.error));
    }
    const metaRow = document.createElement('div');
    metaRow.className = 'plan-meta-row';
    const chips = [
      `task ${t.id}`,
      `${Object.keys(t.changes || {}).length} file(s)`,
      `${(t.checkpoints || []).length} checkpoint(s)`,
      `${(t.testOutputs || []).length} command result(s)`,
    ];
    if (rounds.length || completedRounds.length) chips.push(`review ${completedRounds.length}/${maxRounds}`);
    if (t.source) chips.push(`from ${t.source}`);
    for (const c of chips) {
      const chip = document.createElement('span');
      chip.className = 'meta-chip';
      chip.textContent = c;
      metaRow.appendChild(chip);
    }
    pane.appendChild(metaRow);
  }

  function planVerdictBadge(verdict, pending) {
    const v = document.createElement('span');
    v.className = 'plan-verdict'
      + (pending ? ' pending' : verdict === 'CONCERNS' ? ' warn' : verdict === 'FAIL' ? ' bad' : '');
    v.textContent = pending ? 'IN REVIEW' : (verdict || 'NO VERDICT');
    return v;
  }

  function renderReviewRound(entry, index, rounds, taskStatus) {
    const isCurrent = index === rounds.length - 1;
    const pending = !!entry.pending;
    const details = document.createElement('details');
    details.className = 'review-round';
    details.dataset.verdict = pending ? 'PENDING' : (entry.verdict || 'NONE');
    details.open = isCurrent;

    const summary = document.createElement('summary');
    const number = document.createElement('span');
    number.className = 'review-round-number';
    number.textContent = `ROUND ${entry.round || index + 1}`;
    summary.appendChild(number);
    summary.appendChild(planVerdictBadge(entry.verdict, pending));
    const state = document.createElement('span');
    state.className = 'review-round-state';
    if (pending) state.textContent = 'REVIEWER CHECKING';
    else if (entry.verdict === 'PASS') state.textContent = 'ACCEPTED';
    else if (rounds[index + 1] || (taskStatus === 'remediating' && isCurrent)) state.textContent = 'FIX REQUESTED';
    else if (entry.verdict === 'FAIL') state.textContent = 'NOT RESOLVED';
    else if (entry.verdict === 'CONCERNS') state.textContent = 'CONCERNS REMAIN';
    else state.textContent = 'REVIEWED';
    summary.appendChild(state);
    details.appendChild(summary);

    const body = document.createElement('div');
    body.className = 'review-round-body';
    body.appendChild(sectionBlock(
      `IMPLEMENTER / ROUND ${entry.round || index + 1} REPORT`,
      'plan-text',
      entry.implementation || (pending ? 'Reviewing the implementation…' : '(no report)'),
    ));
    const reviewer = document.createElement('div');
    reviewer.className = 'plan-result';
    const label = document.createElement('div');
    label.className = 'plan-result-label review';
    label.textContent = 'REVIEWER';
    reviewer.appendChild(label);
    const text = document.createElement('div');
    text.className = 'plan-text' + (!entry.review ? ' plan-waiting' : '');
    text.textContent = entry.review || (pending
      ? 'Checking the diff and verification evidence independently…'
      : 'Waiting for the Reviewer…');
    reviewer.appendChild(text);
    body.appendChild(reviewer);
    details.appendChild(body);
    return details;
  }

  function sectionBlock(labelText, className, value) {
    const wrap = document.createElement('div');
    wrap.className = 'plan-result';
    const label = document.createElement('div');
    label.className = 'plan-result-label';
    label.textContent = labelText;
    wrap.appendChild(label);
    const txt = document.createElement('div');
    txt.className = className;
    txt.textContent = value;
    wrap.appendChild(txt);
    return wrap;
  }

  function renderChanges() {
    const pane = els.changesPane;
    if (!pane) return;
    const t = S.task;
    const changes = t ? t.changes || {} : {};
    const paths = Object.keys(changes).sort();
    if (els.changesBadge) {
      els.changesBadge.textContent = String(paths.length);
      els.changesBadge.hidden = paths.length === 0;
    }
    pane.textContent = '';
    if (!paths.length) {
      const e = document.createElement('div');
      e.className = 'empty-work';
      e.textContent = t && taskBusy(t) ? 'No file edits yet. The Implementer’s changes will appear here as they happen.' : 'Files Mox changes will show up here as diffs, with a checkpoint taken before the first edit.';
      pane.appendChild(e);
      return;
    }
    for (const path of paths) {
      const raw = String(changes[path] || '');
      const lines = raw.split('\n');
      let adds = 0, dels = 0;
      for (const line of lines) {
        if (line.startsWith('+') && !line.startsWith('+++')) adds++;
        if (line.startsWith('-') && !line.startsWith('---')) dels++;
      }
      const box = document.createElement('div');
      box.className = 'change';
      const head = document.createElement('div');
      head.className = 'change-head';
      const p = document.createElement('span');
      p.textContent = path;
      const stat = document.createElement('span');
      stat.textContent = `+${adds} −${dels}`;
      head.append(p, stat);
      const diff = document.createElement('div');
      diff.className = 'diff';
      const limit = Math.min(lines.length, 1500);
      for (let i = 0; i < limit; i++) {
        const line = lines[i];
        const span = document.createElement('span');
        span.className = line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')
          ? (line.startsWith('@@') ? 'diff-hunk' : 'diff-meta')
          : line.startsWith('+') ? 'diff-add' : line.startsWith('-') ? 'diff-del' : 'diff-plain';
        span.textContent = line || ' ';
        diff.appendChild(span);
      }
      if (lines.length > limit) {
        const more = document.createElement('span');
        more.className = 'diff-meta';
        more.textContent = `… ${lines.length - limit} more diff lines not shown`;
        diff.appendChild(more);
      }
      box.append(head, diff);
      pane.appendChild(box);
    }
  }

  function renderApprovals() {
    const pane = els.approvalsPane;
    if (!pane) return;
    const items = [...S.approvals.values()];
    if (els.approvalsBadge) {
      els.approvalsBadge.textContent = String(items.length);
      els.approvalsBadge.hidden = items.length === 0;
    }
    pane.textContent = '';
    if (!items.length) {
      const e = document.createElement('div');
      e.className = 'empty-work';
      e.textContent = 'Nothing needs your permission. Routine file work and tests run autonomously; risky commands will wait here.';
      pane.appendChild(e);
      return;
    }
    for (const a of items) {
      const box = document.createElement('div');
      box.className = 'approval';
      box.dataset.approvalId = a.id;
      const title = document.createElement('div');
      title.className = 'approval-title';
      title.textContent = a.title || 'Approve this action?';
      const reason = document.createElement('div');
      reason.className = 'approval-reason';
      reason.textContent = `${a.reason || 'This action needs a human check.'} · from ${String(a.agentId || 'agent').toUpperCase()}`;
      const code = document.createElement('code');
      code.textContent = a.detail || '';
      const actions = document.createElement('div');
      actions.className = 'approval-actions';
      for (const [decision, label, cls] of [['deny', 'DENY', 'deny'], ['approve', 'APPROVE', 'approve']]) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = `approval-btn ${cls}`;
        b.textContent = label;
        b.addEventListener('click', () => {
          for (const x of actions.querySelectorAll('button')) x.disabled = true;
          send({ type: 'harness.approval', approvalId: a.id, decision });
        });
        actions.appendChild(b);
      }
      box.append(title, reason, code, actions);
      pane.appendChild(box);
    }
  }

  function handleLlmDelta(msg) {
    let stream = S.streams.get(msg.agentId);
    if (!stream || Number(stream.step) !== Number(msg.step)) {
      stream = { content: '', reasoning: '', step: msg.step || 0 };
      S.streams.set(msg.agentId, stream);
    }
    if (msg.channel === 'content') stream.content += msg.text || '';
    else if (msg.channel === 'reasoning') stream.reasoning += msg.text || '';
    S.currentLlmAgent = msg.agentId;
    scheduleLlmRender();
  }

  function scheduleLlmRender() {
    if (S.llmPending) return;
    S.llmPending = true;
    requestAnimationFrame(() => {
      S.llmPending = false;
      renderLlm();
    });
  }

  function renderLlm() {
    if (!els.llmStream) return;
    const id = S.currentLlmAgent || defaultStreamAgent();
    const agent = id ? publicAgent(id) : null;
    const stream = id ? S.streams.get(id) : null;
    els.llmAgentName.textContent = agent && stream
      ? `${String(agent.role).toUpperCase()} — ${agent.name}`
      : 'NO ACTIVE AGENT';
    let meta = '';
    if (stream) {
      meta = `STEP ${Number(stream.step || 0)}`;
      if (agent) {
        if (agent.lastLatencyMs) meta += ` · ${Math.round(agent.lastLatencyMs)} ms`;
        meta += ` · ${fmtNum(agent.tokensIn)}→${fmtNum(agent.tokensOut)} tokens`;
        if (agent.cachedTokens) meta += ` · ${fmtNum(agent.cachedTokens)} cached`;
      }
    }
    els.llmMeta.textContent = meta;
    if (!stream) {
      els.llmStream.textContent = '';
      return;
    }
    let text = '';
    if (stream.reasoning) text += `MODEL REASONING\n${stream.reasoning}\n\n`;
    if (stream.content) text += stream.content;
    else text += 'Waiting for the model…';
    els.llmStream.textContent = text;
    if (els.llmPane.classList.contains('active')) els.llmPane.scrollTop = els.llmPane.scrollHeight;
  }

  function defaultStreamAgent() {
    for (const id of ['implementer', 'foreman', 'reviewer']) {
      if (S.streams.has(id)) return id;
    }
    return null;
  }

  // ---------------------------------------------------------------- activity
  function actorLabel(item) {
    if (item.actor === 'system' || !item.actor) return 'STUDIO';
    if (item.actor === 'presence') return 'PRESENCE';
    return String(item.actor).toUpperCase();
  }

  function appendActivity(item, live) {
    if (!item || !els.feed) return;
    if (item.id && S.activitySeen.has(item.id)) return;
    if (item.id) S.activitySeen.add(item.id);
    S.feedCount++;
    const nearBottom = els.feed.scrollHeight - els.feed.scrollTop - els.feed.clientHeight < 70;
    const node = document.createElement('div');
    node.className = 'feed-item';
    node.dataset.actor = item.actor || 'system';
    node.dataset.tone = item.tone || 'info';
    const time = document.createElement('span');
    time.className = 'feed-time';
    time.textContent = fmtClock(item.ts);
    const actor = document.createElement('span');
    actor.className = 'feed-actor';
    actor.textContent = actorLabel(item);
    const body = document.createElement('div');
    body.className = 'feed-body';
    const title = document.createElement('span');
    title.className = 'feed-title';
    title.textContent = item.title || '';
    body.appendChild(title);
    if (item.detail) {
      const detail = document.createElement('span');
      detail.className = 'feed-detail';
      detail.textContent = item.detail;
      body.appendChild(detail);
    }
    node.append(time, actor, body);
    els.feed.appendChild(node);
    while (els.feed.children.length > 260) els.feed.firstElementChild.remove();
    if (!live || nearBottom) els.feed.scrollTop = els.feed.scrollHeight;
    updateFeedMeta();
  }

  function updateFeedMeta() {
    if (els.feedMeta) els.feedMeta.textContent = S.feedCount ? `${S.feedCount} EVENTS · LIVE` : 'WAITING FOR WORK';
  }

  // ------------------------------------------------------------------ twitch
  function applyStream(stream) {
    S.stream = { ...S.stream, ...stream };
    if (S.stream.error && S.stream.error !== S.lastStreamError) {
      S.lastStreamError = S.stream.error;
      toast(S.stream.error, 'error', 7000);
    }
    if (!S.stream.error) S.lastStreamError = '';
    updateStreamMeta();
    renderControls();
  }

  function updateStreamMeta() {
    if (!els.twitchMeta) return;
    const st = S.stream || {};
    let state = st.state || 'offline';
    if (state === 'error') state = 'error';
    els.twitchMeta.dataset.state = state;
    let text = 'TWITCH OFFLINE';
    if (state === 'live') {
      const elapsed = Math.max(0, Math.floor((Date.now() / 1000) - (Number(st.startedAt) || Date.now() / 1000)));
      const mm = String(Math.floor(elapsed / 60)).padStart(2, '0');
      const ss = String(elapsed % 60).padStart(2, '0');
      text = `TWITCH LIVE ${mm}:${ss}`;
    } else if (state === 'starting') {
      text = 'TWITCH STARTING';
    } else if (state === 'error') {
      text = 'TWITCH ERROR';
    }
    els.twitchStatus.textContent = text;
    els.twitchMeta.title = st.error || (st.hasKey === false
      ? 'Add TWITCH_STREAM_KEY to .env.local without a leading #, then restart Mox.'
      : st.hasAudio ? 'Microphone audio is included in this broadcast.' : 'Silent audio track; no microphone is broadcast.');
  }

  async function toggleStream() {
    if (!S.connected) {
      toast('Still connecting to the local node…', 'error');
      return;
    }
    if (S.stream.state === 'live' || S.stream.state === 'starting') {
      send({ type: 'stream.stop' });
      return;
    }
    let bounds = null;
    try {
      if (window.voiceRoom?.windowControls?.getCaptureBounds) {
        bounds = await window.voiceRoom.windowControls.getCaptureBounds();
        S.bounds = bounds;
      }
    } catch {}
    send({ type: 'stream.start', bounds });
  }

  function setupStreamBounds() {
    if (!window.voiceRoom?.windowControls?.onBoundsChanged) return;
    window.voiceRoom.windowControls.onBoundsChanged((bounds) => {
      S.bounds = bounds;
      if (S.stream.state === 'live' || S.stream.state === 'starting') {
        send({ type: 'stream.update_bounds', bounds });
      }
    });
  }

  // --------------------------------------------------------------------- tabs
  function setTab(tab) {
    S.tab = tab;
    for (const btn of els.tabs) {
      const active = btn.dataset.tab === tab;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    }
    for (const pane of els.panes) pane.classList.toggle('active', pane.dataset.pane === tab);
    if (tab === 'llm') scheduleLlmRender();
    if (tab === 'approvals' && S.task) {
      // no-op; render already kept up to date
    }
  }

  function setupEvents() {
    for (const btn of els.tabs) btn.addEventListener('click', () => setTab(btn.dataset.tab));
    els.startBtn?.addEventListener('click', submitTask);
    els.taskInput?.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        submitTask();
      }
    });
    els.taskInput?.addEventListener('input', renderControls);
    els.cancelBtn?.addEventListener('click', () => {
      if (taskBusy(S.task)) send({ type: 'harness.cancel_task' });
    });
    els.goLiveBtn?.addEventListener('click', () => toggleStream());
    document.addEventListener('mox:studio-mode', (event) => {
      if (event.detail?.studio) setTimeout(() => els.taskInput?.focus({ preventScroll: true }), 120);
    });
  }

  function boot() {
    for (const id of AGENT_ORDER) S.agents.set(id, { ...AGENT_DEFAULT[id] });
    setupEvents();
    setupStreamBounds();
    observePresence();
    renderAgents();
    applyTask(null);
    renderApprovals();
    applyStream(S.stream);
    renderControls();
    updateStreamMeta();
    updateFeedMeta();
    setInterval(updateStreamMeta, 1000);
    connect();
  }

  boot();
})();
