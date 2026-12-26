// End-to-end: type a coding request to the voice presence, which must call the
// delegate_coding_task tool; the harness then does the work and speaks updates.
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';

const root = path.resolve(import.meta.dirname, '..');
const outDir = path.join(root, 'test-results');
fs.mkdirSync(outDir, { recursive: true });
const url = process.env.MOX_UI_URL || 'http://127.0.0.1:8765/app/?token=local-dev-token';
const edge = ['C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', 'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'].find((p) => fs.existsSync(p));
const browser = await chromium.launch({ executablePath: edge, headless: true, args: ['--autoplay-policy=no-user-gesture-required'] });
const page = await browser.newPage({ viewport: { width: 1240, height: 840 }, deviceScaleFactor: 1 });
const report = { startedAt: new Date().toISOString(), consoleErrors: [], pageErrors: [], steps: {} };
const t0 = performance.now();
const dt = () => Math.round(performance.now() - t0);
page.on('console', (m) => { if (m.type() === 'error') report.consoleErrors.push(m.text()); });
page.on('pageerror', (e) => report.pageErrors.push(String(e)));
let failed = null;
try {
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('#app[data-connected="true"]', { timeout: 30000 });
  await page.waitForFunction(() => !document.querySelector('#studioTaskInput')?.disabled, null, { timeout: 15000 });
  await page.locator('#studioBtn').click();
  await page.waitForSelector('#app.mode-studio');

  const request = "Mox, in examples/harness-smoke/greeter.py, add a function celebrate(name) returning 'Hooray, {name}!'. Add a pytest test for it in examples/harness-smoke/test_greeter.py and run the tests.";
  await page.locator('#textInput').fill(request);
  await page.locator('#textInput').press('Enter');
  report.steps.sentMs = dt();
  // The coding task should appear in the Studio and the foreman should start.
  await page.waitForFunction(() => {
    const s = document.querySelector('#studioTaskState')?.textContent || '';
    return !['READY', 'CONNECTING'].includes(s);
  }, null, { timeout: 30000 });
  report.steps.delegatedMs = dt();
  report.steps.afterDelegate = {
    taskState: await page.locator('#studioTaskState').innerText(),
    conversation: (await page.locator('#conversation').innerText()).slice(-900),
  };
  await page.waitForTimeout(900);
  report.steps.ackBubble = await page.locator('#conversation .msg.assistant .msg-text').last().innerText();
  await page.screenshot({ path: path.join(outDir, 'delegation-working.png') });

  await page.waitForFunction(() => ['COMPLETE', 'NEEDS ATTENTION', 'FAILED', 'CANCELLED'].includes(document.querySelector('#studioTaskState')?.textContent), null, { timeout: 300000 });
  report.steps.taskDoneMs = dt();
  report.steps.taskState = await page.locator('#studioTaskState').innerText();
  await page.screenshot({ path: path.join(outDir, 'delegation-complete.png') });
  // Wait for the spoken task-complete update to show in the transcript.
  try {
    await page.waitForFunction(() => [...document.querySelectorAll('#conversation .msg.assistant .msg-text')].some((n) => /Task (complete|finished)/.test(n.textContent)), null, { timeout: 120000 });
    report.steps.spokenCompleteMs = dt();
  } catch (e) {
    report.steps.spokenComplete = `not seen: ${e}`;
  }
  report.steps.conversation = (await page.locator('#conversation').innerText()).slice(-2600);
  report.steps.plan = (await page.locator('#planText, #panePlan').first().innerText()).slice(0, 3000);
  report.steps.feed = (await page.locator('#activityFeed').innerText()).split('\n').filter(Boolean).slice(-50);
  report.steps.files = {
    greeter: fs.readFileSync(path.join(root, 'examples/harness-smoke/greeter.py'), 'utf8'),
    test: fs.readFileSync(path.join(root, 'examples/harness-smoke/test_greeter.py'), 'utf8'),
  };
} catch (error) {
  failed = error;
  report.error = String(error?.stack || error);
  try { await page.screenshot({ path: path.join(outDir, 'delegation-error.png') }); } catch {}
  try {
    report.partial = {
      state: await page.locator('#app').getAttribute('data-state'),
      taskState: await page.locator('#studioTaskState').innerText(),
      conversation: (await page.locator('#conversation').innerText()).slice(-2000),
      feed: (await page.locator('#activityFeed').innerText()).slice(-3000),
      toasts: await page.locator('#toasts').innerText(),
    };
  } catch {}
} finally {
  report.consoleErrors = [...new Set(report.consoleErrors)];
  report.pageErrors = [...new Set(report.pageErrors)];
  report.durationMs = dt();
  fs.writeFileSync(path.join(outDir, 'voice-delegation-report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  await browser.close();
  if (failed) process.exitCode = 1;
}
