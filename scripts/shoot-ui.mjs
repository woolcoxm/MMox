// UI verification with a real Chromium engine (installed Microsoft Edge).
// Usage: node scripts/shoot-ui.mjs [--live] [--typing "message"] [--out NAME]
import { chromium } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..');
const outDir = path.join(root, 'test-results');
fs.mkdirSync(outDir, { recursive: true });
const url = process.env.MOX_UI_URL || 'http://127.0.0.1:8765/app/?token=local-dev-token';
const edgeCandidates = [
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
];
const executablePath = edgeCandidates.find((p) => fs.existsSync(p));
if (!executablePath) throw new Error('Microsoft Edge not found');

const browser = await chromium.launch({
  executablePath,
  headless: true,
  args: [
    '--use-fake-device-for-media-stream',
    '--use-fake-ui-for-media-stream',
    '--autoplay-policy=no-user-gesture-required',
  ],
});
const context = await browser.newContext({ viewport: { width: 500, height: 800 }, deviceScaleFactor: 1 });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => {
  errors.push(String(error));
  console.log('PAGEERROR', String(error));
});
page.on('console', (msg) => {
  if (msg.type() === 'error' || msg.type() === 'warning') console.log(`CONSOLE ${msg.type()}: ${msg.text()}`);
});

await page.goto(url, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('#app[data-connected="true"]', { timeout: 20000 });
await page.waitForTimeout(900);
const state = await page.locator('#app').getAttribute('data-state');
console.log('connected state=', state, 'status=', await page.locator('#statusLabel').innerText());
await page.screenshot({ path: path.join(outDir, 'ui-idle.png') });

if (process.argv.includes('--live')) {
  await page.locator('#wakeBtn').click();
  await page.waitForFunction(() => document.querySelector('#app')?.dataset.engaged === 'true', null, { timeout: 10000 });
  await page.waitForTimeout(900);
  console.log('after wake: state=', await page.locator('#app').getAttribute('data-state'), 'label=', await page.locator('#wakeLabel').innerText());
  await page.screenshot({ path: path.join(outDir, 'ui-listening.png') });
  await page.locator('#wakeBtn').click();
  await page.waitForFunction(() => document.querySelector('#app')?.dataset.state === 'idle', null, { timeout: 10000 });
  await page.waitForTimeout(300);
}

const typingIndex = process.argv.indexOf('--typing');
if (typingIndex >= 0) {
  const message = process.argv[typingIndex + 1] || 'Hi Mox. Tell me one short thing about clean code.';
  await page.locator('#textInput').fill(message);
  await page.locator('#composer').evaluate((form) => form.requestSubmit());
  await page.waitForFunction(() => ['thinking', 'speaking'].includes(document.querySelector('#app')?.dataset.state || ''), null, { timeout: 15000 });
  await page.waitForTimeout(250);
  await page.screenshot({ path: path.join(outDir, 'ui-thinking.png') });
  console.log('thinking screenshot; status=', await page.locator('#statusLabel').innerText());
  await page.waitForFunction(() => document.querySelector('#app')?.dataset.state === 'speaking', null, { timeout: 30000 });
  await page.waitForTimeout(650);
  await page.screenshot({ path: path.join(outDir, 'ui-speaking.png') });
  console.log('speaking screenshot; caption=', await page.locator('#liveText').innerText());
  await page.waitForFunction(() => document.querySelector('#app')?.dataset.state === 'idle', null, { timeout: 60000 });
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(outDir, 'ui-after-reply.png') });
  console.log('finished; reply metric=', await page.locator('#metricReply').innerText(), 'text=', await page.locator('.msg.assistant .msg-text').last().innerText());
}

console.log('errors=', JSON.stringify(errors));
await browser.close();
