'use strict';

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('jblDesktop', {
  isElectron: true,
  updater: {
    getState: () => ipcRenderer.invoke('jbl-updater:get-state'),
    checkNow: () => ipcRenderer.invoke('jbl-updater:check'),
    installNow: () => ipcRenderer.invoke('jbl-updater:install'),
    restartNow: () => ipcRenderer.invoke('jbl-updater:restart'),
    setAutoUpdate: (enabled) => ipcRenderer.invoke('jbl-updater:set-auto-update', Boolean(enabled)),
    onStateChange: (callback) => {
      if (typeof callback !== 'function') return () => {};
      const handler = (_event, state) => callback(state);
      ipcRenderer.on('jbl-updater:state', handler);
      return () => ipcRenderer.removeListener('jbl-updater:state', handler);
    },
  },
});
