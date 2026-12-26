// Drive the Studio UI against the real backend and a live (small) coding task.
// Usage: node scripts/test-studio.mjs [--no-task]
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';

const root = path.resolve(import.meta.dirname, '..');
const outDir = path.join(root, 'test-results');
fs.mkdirSync(outDir, { recursive: true });
const url = process.env.MOX_UI_URL || 'http://127.0.0.1:8765/app/?token=local-dev-token';
const edge = ['C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe', 'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe'].find((p) => fs.existsSync(p));
if (!edge) throw new Error('Microsoft Edge not found');
const skipTask = process.argv.includes('--no-task');
const report = { startedAt: new Date().toISOString(), consoleErrors: [], pageErrors: [], steps: {} };
const t0 = performance.now();
const browser = await chromium.launch({ executablePath: edge, headless: true, args: ['--autoplay-policy=no-user-gesture-required'] });
const page = await browser.newPage({ viewport: { width: 1240, height: 840 }, deviceScaleFactor: 1 });
page.on('console', (msg) => { if (msg.type() === 'error') report.consoleErrors.push(msg.text()); });
page.on('pageerror', (err) => report.pageErrors.push(String(err)));

async function shot(name) {
  await page.screenshot({ path: path.join(outDir, name) });
}

try {
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('#app[data-connected="true"]', { timeout: 30000 });
  await page.waitForFunction(() => !document.querySelector('#studioTaskInput')?.disabled, null, { timeout: 15000 });
  await page.locator('#studioBtn').click();
  await page.waitForSelector('#app.mode-studio');
  await page.waitForTimeout(500);
  report.steps.connectedMs = Math.round(performance.now() - t0);
  report.steps.idle = {
    cards: await page.locator('.agent-card').count(),
    state: await page.locator('#studioTaskState').innerText(),
    workspace: await page.locator('#studioWorkspace').innerText(),
    visible: await page.locator('#studioPanel').isVisible(),
  };
  await shot('studio-idle.png');

  // Twitch control without a stream key should explain itself, not fail silently.
  await page.locator('#goLiveBtn').click();
  await page.waitForTimeout(700);
  report.steps.twitchNoKey = await page.locator('#toasts').innerText();
  await page.waitForTimeout(300);

  if (!skipTask) {
    const instruction = "In examples/harness-smoke/greeter.py, add a function farewell(name) that returns 'Goodbye, {name}!'. Add a pytest test for it in examples/harness-smoke/test_greeter.py. Run .venv\\Scripts\\python.exe -m pytest examples/harness-smoke -q and report the result.";
    await page.locator('#studioTaskInput').fill(instruction);
    await page.locator('#studioStartBtn').click();
    report.steps.submitted = true;
    await page.waitForFunction(() => document.querySelector('.agent-card[data-agent="foreman"]')?.dataset.status === 'running', null, { timeout: 15000 });
    report.steps.foremanStartedMs = Math.round(performance.now() - t0);
    await shot('studio-planning.png');

    await page.waitForFunction(() => ["working", "checking"].some((w) => document.querySelector('#studioTaskState')?.textContent.toLowerCase().includes(w)), null, { timeout: 120000 });
    report.steps.implementingMs = Math.round(performance.now() - t0);
    await page.waitForTimeout(1400);
    await shot('studio-working.png');
    await page.locator('.work-tab[data-tab="llm"]').click();
    await page.waitForTimeout(1000);
    report.steps.llmSnapshot = { meta: await page.locator('#llmMeta').innerText(), text: (await page.locator('#llmStream').innerText()).slice(0, 800) };
    await shot('studio-llm.png');

    await page.waitForFunction(() => ["COMPLETE", "NEEDS ATTENTION", "FAILED", "CANCELLED"].includes(document.querySelector('#studioTaskState')?.textContent), null, { timeout: 240000 });
    report.steps.finishedMs = Math.round(performance.now() - t0);
    report.steps.finalState = await page.locator('#studioTaskState').innerText();
    report.steps.changesBadge = await page.locator('#changesBadge').innerText();
    await page.locator('.work-tab[data-tab="plan"]').click();
    await page.waitForTimeout(400);
    await shot('studio-complete.png');
    report.steps.planText = (await page.locator('#panePlan').innerText()).slice(0, 4000);
    await page.locator('.work-tab[data-tab="changes"]').click();
    await page.waitForTimeout(300);
    await shot('studio-changes.png');
    report.steps.changesText = (await page.locator('#changesList, #paneChanges').innerText()).slice(0, 4000);
    report.steps.feedLines = (await page.locator('#activityFeed').innerText()).split('\n').filter(Boolean).slice(-32);
    report.steps.files = {
      greeter: fs.readFileSync(path.join(root, 'examples/harness-smoke/greeter.py'), 'utf8'),
      test: fs.readFileSync(path.join(root, 'examples/harness-smoke/test_greeter.py'), 'utf8'),
    };
  }
} catch (error) {
  report.error = String(error?.stack || error);
  console.error('STUDIO TEST FAILED:', error);
  try { await shot('studio-error.png'); } catch {}
  try {
    report.partial = {
      state: await page.locator('#studioTaskState').innerText(),
      feed: (await page.locator('#activityFeed').innerText()).slice(-4000),
      plan: (await page.locator('#panePlan').innerText()).slice(0, 3000),
    };
  } catch {}
} finally {
  report.consoleErrors = [...new Set(report.consoleErrors)];
  report.pageErrors = [...new Set(report.pageErrors)];
  report.durationMs = Math.round(performance.now() - t0);
  fs.writeFileSync(path.join(outDir, 'studio-report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  await browser.close();
}
