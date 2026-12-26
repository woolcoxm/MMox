// End-to-end Studio broadcast test without sending anything to Twitch:
// FFmpeg captures the real Electron Studio window and writes a local FLV.
import { _electron as electron } from 'playwright-core';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { performance } from 'node:perf_hooks';

const root = path.resolve(import.meta.dirname, '..');
const outDir = path.join(root, 'test-results', 'twitch');
fs.rmSync(outDir, { recursive: true, force: true });
fs.mkdirSync(outDir, { recursive: true });
const port = 8768;
const outputPath = path.join(outDir, 'localtest');
const report = { startedAt: new Date().toISOString(), consoleErrors: [], pageErrors: [], steps: {} };
const t0 = performance.now();
const dt = () => Math.round(performance.now() - t0);
const electronExe = path.join(root, 'node_modules', 'electron', 'dist', 'electron.exe');
const app = await electron.launch({
  executablePath: electronExe,
  args: ['--no-sandbox', '--autoplay-policy=no-user-gesture-required', root],
  cwd: root,
  timeout: 60000,
  env: {
    ...process.env,
    VOICE_ROOM_PORT: String(port),
    TWITCH_STREAM_KEY: 'localtest',
    // FFmpeg writes a local FLV instead of RTMPS for this non-public test.
    TWITCH_RTMP_URL: outDir.replace(/\\/g, '/'),
  },
});
let failed = null;
try {
  const page = await app.firstWindow({ timeout: 60000 });
  page.on('console', (msg) => { if (msg.type() === 'error') report.consoleErrors.push(msg.text()); });
  page.on('pageerror', (err) => report.pageErrors.push(String(err)));
  await page.waitForURL((u) => u.pathname.startsWith('/app/'), { timeout: 90000 });
  await page.waitForSelector('#app[data-connected="true"]', { timeout: 30000 });
  await page.waitForFunction(() => !document.querySelector('#studioTaskInput')?.disabled, null, { timeout: 20000 });
  report.steps.connectedMs = dt();
  // Open Studio so the capture rectangle has the full control-room layout.
  await page.locator('#studioBtn').click();
  await page.waitForSelector('#app.mode-studio');
  await page.waitForTimeout(900);
  report.steps.bounds = await app.evaluate(({ BrowserWindow, screen }) => {
    const w = BrowserWindow.getAllWindows()[0];
    return { bounds: w.getBounds(), scaleFactor: screen.getDisplayMatching(w.getBounds()).scaleFactor };
  });
  report.steps.beforeGoLive = { meta: await page.locator('#twitchMeta').innerText(), button: await page.locator('#goLiveBtn').innerText() };
  await page.locator('#goLiveBtn').click();
  try {
    await page.waitForSelector('#twitchMeta[data-state="live"]', { timeout: 20000 });
  } catch (e) {
    report.steps.errorMeta = {
      meta: await page.locator('#twitchMeta').innerText(),
      title: await page.locator('#twitchMeta').getAttribute('title'),
      toasts: await page.locator('#toasts').innerText(),
      button: await page.locator('#goLiveBtn').innerText(),
    };
    throw e;
  }
  report.steps.liveMs = dt();
  report.steps.live = {
    meta: await page.locator('#twitchMeta').innerText(),
    title: await page.locator('#twitchMeta').getAttribute('title'),
    button: await page.locator('#goLiveBtn').innerText(),
  };
  await page.waitForTimeout(4200);
  await page.screenshot({ path: path.join(outDir, 'twitch-live-studio.png') });
  report.steps.liveAfter4s = await page.locator('#twitchMeta').innerText();
  await page.locator('#goLiveBtn').click();
  await page.waitForSelector('#twitchMeta[data-state="offline"]', { timeout: 10000 });
  report.steps.stoppedMs = dt();
  await page.waitForTimeout(500);
  const closed = new Promise((resolve) => app.once('close', resolve));
  await page.locator('#closeBtn').click();
  await Promise.race([closed, new Promise((resolve) => setTimeout(resolve, 5000))]);
} catch (error) {
  failed = error;
  report.error = String(error?.stack || error);
  try { await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0]?.webContents.capturePage()) } catch {}
  try {
    report.logTail = fs.readFileSync(path.join(root, 'logs', 'backend.log'), 'utf8').split('\n').slice(-35);
  } catch {}
} finally {
  try { await app.close(); } catch {}
  report.outputExists = fs.existsSync(outputPath);
  report.outputBytes = report.outputExists ? fs.statSync(outputPath).size : 0;
  if (report.outputExists) {
    const probe = spawnSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration:stream=codec_name,codec_type,width,height,r_frame_rate', '-of', 'json', outputPath], { encoding: 'utf8', timeout: 15000 });
    report.ffprobe = { status: probe.status, stdout: probe.stdout, stderr: probe.stderr };
    const frame = path.join(outDir, 'twitch-frame.png');
    const grab = spawnSync('ffmpeg', ['-y', '-v', 'error', '-ss', '1', '-i', outputPath, '-frames:v', '1', frame], { encoding: 'utf8', timeout: 20000 });
    report.frame = { status: grab.status, exists: fs.existsSync(frame), bytes: fs.existsSync(frame) ? fs.statSync(frame).size : 0, stderr: grab.stderr.slice(0, 600) };
  }
  report.durationMs = dt();
  report.consoleErrors = [...new Set(report.consoleErrors)];
  report.pageErrors = [...new Set(report.pageErrors)];
  fs.writeFileSync(path.join(outDir, 'report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
  if (failed) process.exitCode = 1;
}
