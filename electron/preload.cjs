const { contextBridge, ipcRenderer } = require('electron');

function subscribe(channel, callback) {
  const listener = (...args) => callback(...args);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
}

contextBridge.exposeInMainWorld('voiceRoom', {
  windowControls: {
    minimize: () => ipcRenderer.send('window:minimize'),
    close: () => ipcRenderer.send('window:close'),
    togglePin: () => ipcRenderer.invoke('window:toggle-pin'),
    setMode: (mode) => ipcRenderer.invoke('window:set-mode', mode),
    getCaptureBounds: () => ipcRenderer.invoke('window:get-capture-bounds'),
    onBoundsChanged: (callback) => subscribe('window:bounds', callback),
  },
  app: {
    info: () => ipcRenderer.invoke('app:info'),
    openLogs: () => ipcRenderer.send('app:open-logs'),
    restartBackend: (reason) => ipcRenderer.invoke('app:restart-backend', reason || 'requested from the UI'),
  },
  onShortcutToggle: (callback) => subscribe('shortcut:toggle-listening', callback),
});
