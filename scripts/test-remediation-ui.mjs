// Deterministic browser check for the Studio review/remediation loop.
// Serves the real renderer and drives it with a fake WebSocket; the backend loop
// itself is covered by harness/tests/test_agents.py.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { chromium } from 'playwright-core';

const root = path.resolve(import.meta.dirname, '..');
const srcDir = path.join(root, 'src');
const outDir = path.join(root, 'test-results');
fs.mkdirSync(outDir, { recursive: true });
const edge = ['C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', 'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'].find((p) => fs.existsSync(p));
if (!edge) throw new Error('Microsoft Edge not found');

const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.png': 'image/png' };
const server = http.createServer((req, res) => {
  let rel = decodeURIComponent((req.url || '/').split('?')[0]).replace(/^\/app\/?/, '');
  if (!rel) rel = 'index.html';
  const file = path.resolve(srcDir, rel);
  if (!file.startsWith(srcDir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404).end('not found');
    return;
  }
  res.writeHead(200, { 'content-type': mime[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const url = `http://127.0.0.1:${port}/app/?token=ui-test`;

const now = Date.now() / 1000;
const agent = (id, role, name, status, activity) => ({
  id, role, name, model: 'qwen4', status, activity,
  tokensIn: 0, tokensOut: 0, cachedTokens: 0, reasoningTokens: 0, llmCalls: 0,
  toolCalls: 0, contextTokens: 0, lastLatencyMs: null, lastTtftMs: null, startedAt: null,
});
const instruction = 'Change the README greeting from hello world to hello Mox.';
const baseTask = {
  id: 'task-remediation', instruction, source: 'studio',
  status: 'reviewing', phase: 'reviewing', currentAgentId: 'reviewer',
  plan: '1. Update the greeting in README.md.\n2. Read the file back and verify the exact spelling.',
  result: 'Updated README.md with the new greeting.', review: '', verdict: '',
  reviewRound: 1, maxReviewRounds: 3, rounds: [],
  error: '', changes: { 'README.md': '--- a/README.md\n+++ b/README.md\n@@ -1,3 +1,3 @@\n # Demo project\n \n-hello world\n+hello Mot\n' },
  checkpoints: [{ id: 'c1', files: 6, bytes: 12000, path: '.mox/checkpoints/task-remediation/1' }],
  testOutputs: [], approvalId: null, createdAt: now, updatedAt: now,
};
const failedRound = {
  round: 1,
  implementation: 'Updated README.md with the new greeting.',
  review: "FAIL\nREADME.md says 'hello Mot' instead of 'hello Mox'. Fix the spelling.",
  verdict: 'FAIL',
};
const passedRound = {
  round: 2,
  implementation: "Corrected the greeting to 'hello Mox' after the review. Re-read README.md to confirm the spelling.",
  review: "PASS\nREADME.md now says 'hello Mox' and matches the task. The earlier spelling issue is resolved.",
  verdict: 'PASS',
};
const runningAgents = [
  agent('presence', 'Voice presence', 'Mox', 'online', 'Asleep while you work'),
  agent('foreman', 'Foreman', 'Mox Foreman', 'done', 'Plan delivered'),
  agent('implementer', 'Implementer', 'Mox Implementer', 'done', 'Revision 2 finished'),
  agent('reviewer', 'Reviewer', 'Mox Reviewer', 'running', 'Round 2: reviewing'),
];
const finishedAgents = runningAgents.map((a) => a.id === 'reviewer' ? { ...a, status: 'done', activity: 'Verdict: PASS' } : a);
const config = { reviewer: true, reviewRounds: 3, maxSteps: 18, model: 'qwen4' };

const report = { consoleErrors: [], pageErrors: [], checks: {} };
const browser = await chromium.launch({ executablePath: edge, headless: true });
const page = await browser.newPage({ viewport: { width: 1240, height: 840 }, deviceScaleFactor: 1 });
page.on('console', (msg) => { if (msg.type() === 'error') report.consoleErrors.push(msg.text()); });
page.on('pageerror', (err) => report.pageErrors.push(String(err)));

try {
  await page.addInitScript(({ harnessHello, voiceHello }) => {
    const sockets = [];
    const originalWebSocket = window.WebSocket;
    class FakeWebSocket {
      constructor(url, protocols) {
        this.url = String(url);
        this.protocols = protocols;
        this.readyState = FakeWebSocket.CONNECTING;
        this.binaryType = 'blob';
        sockets.push(this);
        window.__moxSockets = sockets;
        window.__moxSent = window.__moxSent || [];
        setTimeout(() => {
          this.readyState = FakeWebSocket.OPEN;
          if (typeof this.onopen === 'function') this.onopen({});
          const hello = this.url.includes('/ws/harness') ? harnessHello : voiceHello;
          if (typeof this.onmessage === 'function') this.onmessage({ data: JSON.stringify(hello) });
        }, 15);
      }
      send(raw) {
        let parsed = raw;
        try { parsed = JSON.parse(raw); } catch {}
        window.__moxSent.push({ url: this.url, message: parsed });
      }
      close() {
        this.readyState = FakeWebSocket.CLOSED;
        if (typeof this.onclose === 'function') this.onclose({ code: 1000 });
      }
      addEventListener() {}
      removeEventListener() {}
    }
    FakeWebSocket.CONNECTING = 0;
    FakeWebSocket.OPEN = 1;
    FakeWebSocket.CLOSING = 2;
    FakeWebSocket.CLOSED = 3;
    window.WebSocket = FakeWebSocket;
    window.__moxPushHarness = (payload) => {
      const socket = (window.__moxSockets || []).find((s) => s.url.includes('/ws/harness') && s.readyState === FakeWebSocket.OPEN);
      if (!socket) throw new Error('harness socket is not open');
      if (typeof socket.onmessage === 'function') socket.onmessage({ data: JSON.stringify(payload) });
    };
    window.__originalWebSocket = originalWebSocket;
  }, {
    harnessHello: {
      type: 'harness.hello',
      workspace: { name: 'ParanoidAndroid', path: 'C:\\Users\\Kram\\Desktop\\Projects\\ParanoidAndroid' },
      agents: runningAgents, task: null, approvals: [], activity: [],
      stream: { state: 'offline', available: true, hasKey: false, error: '' },
      config,
    },
    voiceHello: {
      type: 'session.hello', assistantName: 'Mox', startupMs: {}, device: {}, state: 'idle',
      config: {
        assistantName: 'Mox', voice: 'af_heart', voices: ['af_heart', 'af_nova', 'bf_emma', 'bf_isabella'],
        speed: 1.03, sampleRate: 24000, inputSampleRate: 16000, inputFrameSamples: 512,
        endpointSilenceMs: 576, llmModel: 'qwen4', sttModel: 'large-v3-turbo', localSpeech: true,
      },
    },
  });

  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('#app[data-connected="true"]', { timeout: 15000 });
  await page.locator('#studioBtn').click();
  await page.waitForSelector('#app.mode-studio');
  await page.waitForTimeout(250);

  await page.locator('#studioTaskInput').fill(instruction);
  await page.locator('#studioStartBtn').click();
  const submitted = await page.evaluate(() => window.__moxSent.find((s) => s.url.includes('/ws/harness') && s.message.type === 'harness.submit_task'));
  assert.equal(submitted?.message.instruction, instruction);
  report.checks.submit = 'sent over /ws/harness';

  // Review round 1 is in progress.
  await page.evaluate(({ task, agents }) => {
    window.__moxPushHarness({ type: 'harness.task', task });
    for (const a of agents) window.__moxPushHarness({ type: 'harness.agent', agent: a });
  }, { task: baseTask, agents: runningAgents });
  assert.equal(await page.locator('#studioTaskState').innerText(), 'REVIEWER CHECKING');
  assert.equal(await page.locator('.review-round').count(), 1);
  assert.equal(await page.locator('.review-round').getAttribute('data-verdict'), 'PENDING');
  assert.match(await page.locator('#panePlan').innerText(), /ROUND 1 OF 3 · IN REVIEW/);
  assert.match(await page.locator('.review-round').innerText(), /IN REVIEW/);
  await page.screenshot({ path: path.join(outDir, 'remediation-reviewing.png') });
  report.checks.reviewing = 'pending round rendered';

  // Round 1 FAIL moves the task into an Implementer remediation pass.
  const remediationTask = {
    ...baseTask, status: 'remediating', phase: 'remediating', currentAgentId: 'implementer',
    reviewRound: 2, rounds: [failedRound], verdict: 'FAIL', review: failedRound.review,
  };
  await page.evaluate(({ task }) => window.__moxPushHarness({ type: 'harness.task', task }), { task: remediationTask });
  assert.equal(await page.locator('#studioTaskState').innerText(), 'IMPLEMENTER REVISING');
  assert.equal(await page.locator('.review-round').count(), 1);
  assert.match(await page.locator('.review-round-state').innerText(), /FIX REQUESTED/);
  assert.match(await page.locator('.review-revision').innerText(), /REVISION 2 OF 3/);
  assert.match(await page.locator('#studioTaskNow').innerText(), /FIXING REVIEW · ROUND 2 OF 3/);
  assert.equal(await page.locator('#studioCancelBtn').isEnabled(), true);
  await page.screenshot({ path: path.join(outDir, 'remediation-fixing.png') });
  report.checks.remediating = 'review verdict shown as a fix request';

  // Round 2 passes: the old round stays available, collapsed, while the fixed one is open.
  const finishedTask = {
    ...baseTask, status: 'completed', phase: 'reviewing', currentAgentId: null,
    result: passedRound.implementation, review: passedRound.review, verdict: 'PASS',
    reviewRound: 2, rounds: [failedRound, passedRound],
    changes: { 'README.md': '--- a/README.md\n+++ b/README.md\n@@ -1,3 +1,3 @@\n # Demo project\n \n-hello world\n+hello Mox\n' },
  };
  await page.evaluate(({ task, agents }) => {
    window.__moxPushHarness({ type: 'harness.task', task });
    for (const a of agents) window.__moxPushHarness({ type: 'harness.agent', agent: a });
  }, { task: finishedTask, agents: finishedAgents });
  assert.equal(await page.locator('#studioTaskState').innerText(), 'COMPLETE');
  assert.match(await page.locator('#studioTaskNow').innerText(), /REVIEW PASS · 2 ROUNDS/);
  assert.equal(await page.locator('.review-round').count(), 2);
  assert.equal(await page.locator('.review-round').nth(0).getAttribute('open'), null);
  assert.equal(await page.locator('.review-round').nth(1).getAttribute('open'), '');
  const summaries = await page.locator('.review-round summary').allInnerTexts();
  assert.match(summaries[0], /ROUND 1/);
  assert.match(summaries[0], /FAIL/);
  assert.match(summaries[0], /FIX REQUESTED/);
  assert.match(summaries[1], /ROUND 2/);
  assert.match(summaries[1], /PASS/);
  assert.match(summaries[1], /ACCEPTED/);
  const paneText = await page.locator('#panePlan').innerText();
  assert.match(paneText, /ROUND 2 OF 3|2\/3 REVIEWS · PASS/);
  assert.match(paneText, /hello Mox/);
  assert.match(await page.locator('.plan-meta-row').last().innerText(), /review 2\/3/);
  await page.screenshot({ path: path.join(outDir, 'remediation-complete.png') });
  report.checks.complete = 'two-round history, PASS, and 2/3 progress rendered';

  // Expanding the first round proves the earlier feedback is still reviewable.
  await page.locator('.review-round summary').nth(0).click();
  assert.equal(await page.locator('.review-round').nth(0).getAttribute('open'), '');
  assert.match(await page.locator('.review-round').nth(0).innerText(), /hello Mot/);
  assert.equal(await page.locator('#studioTaskInput').isEnabled(), true);
  report.checks.history = 'first-round findings expand on demand';

  // Exhausting the budget is not reported as a clean completion.
  const secondConcerns = {
    round: 2,
    implementation: 'Changed the README but did not add the regression test.',
    review: 'CONCERNS\nThere is still no automated test for the README change.',
    verdict: 'CONCERNS',
  };
  const unresolvedTask = {
    ...finishedTask,
    status: 'needs_attention', verdict: 'CONCERNS', review: secondConcerns.review,
    result: secondConcerns.implementation, reviewRound: 2,
    rounds: [
      { ...failedRound, verdict: 'CONCERNS', review: 'CONCERNS\nAdd a regression test for the README wording.' },
      secondConcerns,
    ],
  };
  const unresolvedAgents = finishedAgents.map((a) => a.id === 'reviewer' ? { ...a, activity: 'Verdict: CONCERNS' } : a);
  await page.evaluate(({ task, agents }) => {
    window.__moxPushHarness({ type: 'harness.task', task });
    for (const a of agents) window.__moxPushHarness({ type: 'harness.agent', agent: a });
  }, { task: unresolvedTask, agents: unresolvedAgents });
  assert.equal(await page.locator('#studioTaskState').innerText(), 'NEEDS ATTENTION');
  assert.match(await page.locator('#studioTaskNow').innerText(), /REVIEW CONCERNS/);
  const unresolvedSummaries = await page.locator('.review-round summary').allInnerTexts();
  assert.match(unresolvedSummaries[0], /CONCERNS/);
  assert.match(unresolvedSummaries[0], /FIX REQUESTED/);
  assert.match(unresolvedSummaries[1], /CONCERNS/);
  assert.match(unresolvedSummaries[1], /CONCERNS REMAIN/);
  assert.equal(await page.locator('#studioTaskInput').isEnabled(), true);
  await page.screenshot({ path: path.join(outDir, 'remediation-needs-attention.png') });
  report.checks.unresolved = 'exhausted review budget ends as NEEDS ATTENTION';
} catch (error) {
  report.error = String(error?.stack || error);
  console.error(report.error);
  try { await page.screenshot({ path: path.join(outDir, 'remediation-error.png') }); } catch {}
} finally {
  report.consoleErrors = [...new Set(report.consoleErrors)];
  report.pageErrors = [...new Set(report.pageErrors)];
  fs.writeFileSync(path.join(outDir, 'remediation-ui-report.json'), JSON.stringify(report, null, 2));
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}

console.log(JSON.stringify(report, null, 2));
assert.equal(report.error, undefined);
assert.deepEqual(report.consoleErrors, []);
assert.deepEqual(report.pageErrors, []);
