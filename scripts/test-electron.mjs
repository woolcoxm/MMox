// Real Electron verification via Playwright's Electron driver (not a browser tab).
import { _electron as electron } from 'playwright-core';
import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';

const root = path.resolve(import.meta.dirname, '..');
const outDir = path.join(root, 'test-results');
fs.mkdirSync(outDir, { recursive: true });
const port = Number(process.env.MOX_TEST_PORT || 8767);
const electronExe = path.join(root, 'node_modules', 'electron', 'dist', 'electron.exe');
const report = { startedAt: new Date().toISOString(), steps: {}, consoleErrors: [], failedRequests: [] };
const t0 = performance.now();

const app = await electron.launch({
  executablePath: electronExe,
  args: [
    '--no-sandbox',
    '--use-fake-ui-for-media-stream',
    '--use-fake-device-for-media-stream',
    '--autoplay-policy=no-user-gesture-required',
    root,
  ],
  cwd: root,
  env: { ...process.env, VOICE_ROOM_PORT: String(port), ELECTRON_ENABLE_LOGGING: '1' },
  timeout: 60000,
});
const child = app.process();
let procOut = '';
child.stdout?.on('data', (d) => (procOut += d));
child.stderr?.on('data', (d) => (procOut += d));

try {
  const page = await app.firstWindow({ timeout: 60000 });
  report.steps.firstWindowMs = Math.round(performance.now() - t0);
  page.on('pageerror', (error) => report.consoleErrors.push(String(error)));
  page.on('console', (msg) => {
    if (msg.type() === 'error') report.consoleErrors.push(msg.text());
  });
  page.on('response', (res) => {
    if (res.status() >= 400) report.failedRequests.push({ status: res.status(), url: res.url() });
  });
  await page.waitForURL((url) => url.pathname.startsWith('/app/'), { timeout: 90000 });
  await page.waitForSelector('#app[data-connected="true"]', { timeout: 30000 });
  report.steps.connectedMs = Math.round(performance.now() - t0);
  await page.waitForTimeout(800);
  report.ui = {
    title: await page.title(),
    url: page.url().replace(/token=[^&]+/, 'token=<redacted>'),
    state: await page.locator('#app').getAttribute('data-state'),
    status: await page.locator('#statusLabel').innerText(),
    model: await page.locator('#hudModel').innerText(),
    screenshot: 'electron-idle.png',
  };
  await page.screenshot({ path: path.join(outDir, 'electron-idle.png') });

  report.shell = await app.evaluate(({ app: electronApp, BrowserWindow, globalShortcut }) => {
    const w = BrowserWindow.getAllWindows()[0];
    return {
      count: BrowserWindow.getAllWindows().length,
      title: w.getTitle(),
      bounds: w.getBounds(),
      alwaysOnTop: w.isAlwaysOnTop(),
      resizable: w.isResizable(),
      visible: w.isVisible(),
      shortcutRegistered: globalShortcut.isRegistered('CommandOrControl+Shift+Space'),
      userData: electronApp.getPath('userData'),
    };
  });
  report.steps.shell = report.shell;

  // Toggle pin off and back on through the real preload/IPC path.
  if (await page.locator('#pinBtn').isVisible()) {
    await page.locator('#pinBtn').click();
    await page.waitForTimeout(250);
    const afterOff = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isAlwaysOnTop());
    await page.locator('#pinBtn').click();
    await page.waitForTimeout(250);
    const afterOn = await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isAlwaysOnTop());
    report.steps.pinToggle = { afterOff, afterOn };
  }

  // Voice switch through the real UI -> WebSocket settings path.
  const voiceBefore = await page.locator('#voiceLabel').innerText();
  await page.locator('#voiceBtn').click();
  await page.waitForTimeout(300);
  const voiceAfter = await page.locator('#voiceLabel').innerText();
  // Switch back to the initial voice.
  for (let i = 0; i < 3; i++) {
    if ((await page.locator('#voiceLabel').innerText()) === voiceBefore) break;
    await page.locator('#voiceBtn').click();
    await page.waitForTimeout(200);
  }
  report.steps.voiceSwitch = { before: voiceBefore, after: voiceAfter, restored: (await page.locator('#voiceLabel').innerText()) === voiceBefore };

  // Wake with Chromium's fake microphone. This exercises Electron permission
  // handlers, AudioWorklet capture, WebSocket audio and the VAD pipeline.
  await page.locator('#wakeBtn').click();
  try {
    await page.waitForFunction(() => document.querySelector('#app')?.dataset.engaged === 'true', null, { timeout: 15000 });
    await page.waitForTimeout(1400);
    report.steps.wake = {
      state: await page.locator('#app').getAttribute('data-state'),
      label: await page.locator('#wakeLabel').innerText(),
      hud: await page.locator('#hudChannel').innerText(),
    };
    await page.screenshot({ path: path.join(outDir, 'electron-listening.png') });
    await page.locator('#wakeBtn').click();
    await page.waitForFunction(() => document.querySelector('#app')?.dataset.state === 'idle', null, { timeout: 10000 });
    report.steps.sleep = { state: await page.locator('#app').getAttribute('data-state'), label: await page.locator('#wakeLabel').innerText() };
  } catch (error) {
    report.steps.wake = { error: String(error), state: await page.locator('#app').getAttribute('data-state'), toasts: await page.locator('#toasts').innerText() };
    await page.screenshot({ path: path.join(outDir, 'electron-wake-failed.png') });
  }

  // Close via the custom titlebar button; Electron should quit and kill the backend.
  const closed = new Promise((resolve) => app.once('close', resolve));
  await page.locator('#closeBtn').click();
  await Promise.race([closed, new Promise((resolve) => setTimeout(resolve, 5000))]);
  await new Promise((resolve) => setTimeout(resolve, 1000));
  try {
    const health = await fetch(`http://127.0.0.1:${port}/health`, { signal: AbortSignal.timeout(1500) });
    report.steps.afterClose = { http: health.status, backendStillRunning: health.ok };
  } catch {
    report.steps.afterClose = { backendStillRunning: false };
  }
} catch (error) {
  report.error = String(error?.stack || error);
  report.processTail = procOut.slice(-4000);
  console.error('ELECTRON TEST FAILED', error);
} finally {
  try {
    await app.close();
  } catch {}
  report.durationMs = Math.round(performance.now() - t0);
  report.finishedAt = new Date().toISOString();
  report.processTail = procOut.slice(-4000);
  fs.writeFileSync(path.join(outDir, 'electron-report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
}
