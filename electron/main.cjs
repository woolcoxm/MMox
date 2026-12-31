// Mox Voice Room — Electron shell.
// Owns the always-on-top window and the local Python voice backend.
const { app, BrowserWindow, dialog, globalShortcut, ipcMain, screen, session, shell } = require('electron');
const { spawn, spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
// Never share Electron's generic default profile: a stale cache from another
// Electron build crashes startup on this machine. Keep Mox's shell state here.
const PROFILE_DIR = path.join(ROOT, 'data', 'electron-profile');
try {
  fs.mkdirSync(PROFILE_DIR, { recursive: true });
  app.setPath('userData', PROFILE_DIR);
} catch {}
const PYTHON = path.join(ROOT, '.venv', 'Scripts', 'python.exe');
const PORT = Number(process.env.VOICE_ROOM_PORT || 8765);
const TOKEN = crypto.randomBytes(24).toString('hex');
const LOG_DIR = path.join(ROOT, 'logs');
const BACKEND_LOG = path.join(LOG_DIR, 'backend.log');
const APP_URL = `http://127.0.0.1:${PORT}/app/?token=${encodeURIComponent(TOKEN)}`;
const INSTANCE = crypto.createHash('sha256').update(TOKEN).digest('hex').slice(0, 16);

let win = null;
let backend = null;
let quitting = false;
let pinned = true;
let lastError = '';
let logStream = null;
let windowMode = 'compact';

function logLine(message) {
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
    // Append synchronously: logLine is called from exit/restart paths where the
    // shared backend stream may already be closed or replaced.
    fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] [electron] ${message}\n`);
  } catch {
    // Logging must never take the app down.
  }
}

function startBackend() {
  if (!fs.existsSync(PYTHON)) {
    lastError = `Python environment missing at ${PYTHON}. Run: uv venv --python 3.12 .venv`;
    return;
  }
  fs.mkdirSync(LOG_DIR, { recursive: true });
  logStream = fs.createWriteStream(BACKEND_LOG, { flags: 'a' });
  logStream.write(`\n===== Mox launch ${new Date().toISOString()} =====\n`);
  backend = spawn(PYTHON, ['-m', 'voice.server'], {
    cwd: ROOT,
    windowsHide: true,
    env: {
      ...process.env,
      HF_HOME: path.join(ROOT, 'data', 'hf'),
      UV_CACHE_DIR: path.join(ROOT, 'data', 'uv-cache'),
      VOICE_PORT: String(PORT),
      VOICE_ROOM_TOKEN: TOKEN,
      PYTHONUNBUFFERED: '1',
      PYTHONIOENCODING: 'utf-8',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  backend.stdout.on('data', (chunk) => {
    if (logStream) logStream.write(chunk);
  });
  backend.stderr.on('data', (chunk) => {
    if (logStream) logStream.write(chunk);
  });
  backend.on('error', (error) => {
    lastError = `Could not launch the voice backend: ${error.message}`;
    logLine(lastError);
  });
  backend.on('exit', (code, signal) => {
    logLine(`backend exited code=${code} signal=${signal}`);
    if (!quitting && code !== 0) {
      lastError = `The voice backend exited (code ${code}). See ${BACKEND_LOG}`;
      if (win && !win.isDestroyed()) showBackendError(lastError);
    }
  });
}

function backendHealth() {
  return new Promise((resolve) => {
    const request = http.get({ host: '127.0.0.1', port: PORT, path: '/health', timeout: 1200 }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (c) => (body += c));
      res.on('end', () => {
        if (res.statusCode !== 200) return resolve(null);
        try {
          const data = JSON.parse(body);
          resolve(data && data.ok ? data : null);
        } catch {
          resolve(null);
        }
      });
    });
    request.on('timeout', () => request.destroy());
    request.on('error', () => resolve(null));
  });
}

async function waitForBackend(timeoutMs = 90000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (lastError) throw new Error(lastError);
    if (backend && backend.exitCode !== null) {
      throw new Error(lastError || `The voice backend exited with code ${backend.exitCode}. See logs/backend.log`);
    }
    const health = await backendHealth();
    if (health && health.instance === INSTANCE) return health;
    await new Promise((r) => setTimeout(r, 350));
  }
  throw new Error('The local voice models did not finish loading in time. See logs/backend.log');
}

function showBackendError(message) {
  if (!win || win.isDestroyed()) return;
  win.loadFile(path.join(__dirname, '..', 'src', 'error.html'), {
    query: { message: message.slice(0, 600), log: BACKEND_LOG },
  });
}

function createWindow() {
  const area = screen.getPrimaryDisplay().workArea;
  const width = 500;
  const height = 800;
  win = new BrowserWindow({
    width,
    height,
    minWidth: 430,
    minHeight: 680,
    x: Math.max(area.x, area.x + area.width - width - 36),
    y: Math.max(area.y, area.y + 36),
    frame: false,
    backgroundColor: '#05080b',
    title: 'Mox — Voice Room',
    icon: path.join(ROOT, 'assets', 'mox.ico'),
    show: true,
    alwaysOnTop: true,
    autoHideMenuBar: true,
    maximizable: false,
    fullscreenable: false,
    useContentSize: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
      backgroundThrottling: false,
    },
  });
  win.setAlwaysOnTop(true, 'floating');
  try {
    win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  } catch {
    // Not supported on every Windows shell; alwaysOnTop still works.
  }
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    const allowed = url.startsWith(`http://127.0.0.1:${PORT}/app/`) || url.startsWith('file:');
    if (!allowed) {
      event.preventDefault();
      if (url.startsWith('https://')) shell.openExternal(url);
    }
  });
  win.on('closed', () => {
    win = null;
  });
  let boundsTimer = null;
  const notifyBounds = () => {
    clearTimeout(boundsTimer);
    boundsTimer = setTimeout(() => {
      if (win && !win.isDestroyed()) win.webContents.send('window:bounds', captureBounds());
    }, 450);
  };
  win.on('move', notifyBounds);
  win.on('resize', notifyBounds);
  win.loadFile(path.join(ROOT, 'src', 'splash.html'));
}

function captureBounds() {
  if (!win || win.isDestroyed()) return null;
  const bounds = win.getBounds();
  let sf = 1;
  try {
    sf = screen.getDisplayMatching(bounds).scaleFactor || 1;
  } catch {}
  return {
    x: Math.round(bounds.x * sf),
    y: Math.round(bounds.y * sf),
    width: Math.round(bounds.width * sf),
    height: Math.round(bounds.height * sf),
    scaleFactor: sf,
    dip: { ...bounds },
  };
}

function registerIpc() {
  ipcMain.on('window:minimize', () => win && !win.isDestroyed() && win.minimize());
  ipcMain.on('window:close', () => win && !win.isDestroyed() && win.close());
  ipcMain.handle('window:toggle-pin', () => {
    pinned = !pinned;
    if (win && !win.isDestroyed()) {
      win.setAlwaysOnTop(pinned, pinned ? 'floating' : 'normal');
      try {
        win.setVisibleOnAllWorkspaces(pinned, { visibleOnFullScreen: true });
      } catch {}
    }
    return pinned;
  });
  ipcMain.handle('app:info', () => ({
    version: app.getVersion(),
    platform: process.platform,
    hotkey: 'Ctrl+Shift+Space',
    pinned,
    logPath: BACKEND_LOG,
  }));
  ipcMain.handle('window:set-mode', (_event, mode) => {
    if (!win || win.isDestroyed()) return null;
    const nextMode = mode === 'studio' ? 'studio' : 'compact';
    const bounds = win.getBounds();
    let area;
    try {
      area = screen.getDisplayMatching(bounds).workArea;
    } catch {
      area = screen.getPrimaryDisplay().workArea;
    }
    const isStudio = nextMode === 'studio';
    const width = Math.min(isStudio ? 1240 : 500, area.width - 20);
    const height = Math.min(isStudio ? 840 : 800, area.height - 20);
    const x = isStudio
      ? area.x + Math.max(0, Math.round((area.width - width) / 2))
      : area.x + Math.max(0, area.width - width - 36);
    const y = area.y + Math.max(12, Math.min(24, Math.round((area.height - height) / 2)));
    win.setMinimumSize(isStudio ? 1040 : 430, isStudio ? 680 : 680);
    win.setBounds({ x, y, width, height }, true);
    windowMode = nextMode;
    logLine(`window mode -> ${nextMode} ${width}x${height} at ${x},${y}`);
    return { mode: windowMode, bounds: win.getBounds(), captureBounds: captureBounds() };
  });
  ipcMain.handle('window:get-capture-bounds', () => captureBounds());
  ipcMain.handle('window:get-mode', () => windowMode);
  ipcMain.on('app:open-logs', () => shell.showItemInFolder(BACKEND_LOG));
  ipcMain.handle('app:restart-backend', (_event, reason) => restartBackend(String(reason || 'requested from the UI')));
}

let restarting = null;

// Kill the Python backend and start a fresh one from the same workspace, then
// reload the window. Called when Mox edited her own code and scheduled a
// restart, or when the user asks for one from the UI.
function restartBackend(reason = 'update applied') {
  if (restarting) return restarting;
  restarting = (async () => {
    logLine(`backend restart requested: ${reason}`);
    if (quitting) throw new Error('Mox is quitting');
    stopBackend();
    await new Promise((resolve) => setTimeout(resolve, 500));
    if (quitting) throw new Error('Mox is quitting');
    lastError = '';
    startBackend();
    const health = await waitForBackend(120000);
    logLine('backend restarted; reloading window');
    if (win && !win.isDestroyed()) await win.loadURL(APP_URL);
    return { ok: true, instance: health.instance };
  })()
    .catch((error) => {
      lastError = error.message || String(error);
      logLine(`backend restart failed: ${lastError}`);
      if (win && !win.isDestroyed()) showBackendError(lastError);
      return { ok: false, error: lastError };
    })
    .finally(() => {
      restarting = null;
    });
  return restarting;
}

function installPermissions() {
  const trustedOrigin = `http://127.0.0.1:${PORT}`;
  const allowed = (wc, permission, origin) => {
    const url = (wc && wc.getURL && wc.getURL()) || '';
    const fromOrigin = typeof origin === 'string' && origin.startsWith(trustedOrigin);
    return (url.startsWith(`${trustedOrigin}/app/`) || url.startsWith('file:') || fromOrigin) &&
      (permission === 'media' || permission === 'audioCapture' || permission === 'microphone');
  };
  session.defaultSession.setPermissionRequestHandler((wc, permission, callback) => callback(allowed(wc, permission)));
  session.defaultSession.setPermissionCheckHandler((wc, permission, origin) => allowed(wc, permission, origin));
}

function stopBackend() {
  if (logStream) {
    try {
      logStream.write(`===== Mox exit ${new Date().toISOString()} =====\n`);
    } catch {}
    try {
      logStream.end();
    } catch {}
    logStream = null;
  }
  if (!backend || backend.exitCode !== null) return;
  const pid = backend.pid;
  try {
    backend.kill();
  } catch {}
  if (process.platform === 'win32' && pid) {
    try {
      spawnSync('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore', timeout: 2500 });
    } catch {}
  }
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');
  app.on('second-instance', () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
    }
  });
  app.whenReady().then(async () => {
    app.setAppUserModelId('dev.mox.voiceroom');
    installPermissions();
    registerIpc();
    createWindow();
    startBackend();
    try {
      await waitForBackend();
      if (win && !win.isDestroyed()) await win.loadURL(APP_URL);
    } catch (error) {
      lastError = error.message || String(error);
      logLine(lastError);
      showBackendError(lastError);
    }
    for (const accelerator of ['CommandOrControl+Shift+Space']) {
      try {
        globalShortcut.register(accelerator, () => {
          if (win && !win.isDestroyed()) win.webContents.send('shortcut:toggle-listening');
        });
      } catch (error) {
        logLine(`shortcut registration failed: ${error.message}`);
      }
    }
  });
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', () => {
    quitting = true;
    globalShortcut.unregisterAll();
    stopBackend();
  });
}
