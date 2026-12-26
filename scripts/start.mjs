// `pnpm start` — launch the Electron app from the workspace.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(import.meta.dirname, '..');
const electronExe = path.join(root, 'node_modules', 'electron', 'dist', 'electron.exe');
if (!fs.existsSync(electronExe)) {
  console.error('Electron is missing. Run `pnpm install` and `node node_modules/electron/install.js`.');
  process.exit(1);
}
if (!fs.existsSync(path.join(root, '.venv', 'Scripts', 'python.exe'))) {
  console.error('Python environment missing. Run `uv venv --python 3.12 .venv` and install requirements.');
  process.exit(1);
}
// This Windows environment cannot launch Electron's Chromium sandbox
// (electron.exe exits with STATUS_BREAKPOINT). The renderer is local-only,
// context-isolated and has no Node integration, so we run with --no-sandbox.
const child = spawn(electronExe, ['--no-sandbox', root, ...process.argv.slice(2)], {
  cwd: root,
  stdio: 'inherit',
  windowsHide: false,
});
child.on('exit', (code, signal) => process.exit(code ?? (signal ? 1 : 0)));
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    if (!child.killed) child.kill();
  });
}
