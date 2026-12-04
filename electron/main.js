'use strict';

const { app, BrowserWindow, Menu, dialog, ipcMain, screen, session, shell } = require('electron');
const { spawn } = require('child_process');
const fs = require('fs');
const net = require('net');
const path = require('path');
const { createUpdater } = require('./updater');

app.setName('JBL Tune 770NC Control Center');
if (typeof app.setDesktopName === 'function') {
  app.setDesktopName('jbl-tune-770nc.desktop');
}

// Native Wayland/X11 selection; avoid forcing risky GPU raster/blocklist overrides that cause white screens
if (process.argv.includes('--disable-gpu') || process.env.JBL_DISABLE_GPU === '1' || process.env.JBL_GPU_FALLBACK === '1') {
  app.disableHardwareAcceleration();
  app.commandLine.appendSwitch('disable-gpu');
} else {
  app.commandLine.appendSwitch('ozone-platform-hint', process.env.ELECTRON_OZONE_PLATFORM_HINT || 'auto');
  app.commandLine.appendSwitch('enable-features', 'WaylandWindowDecorations');
  if ((process.env.WAYLAND_DISPLAY || process.env.XDG_SESSION_TYPE === 'wayland') && process.env.JBL_FORCE_GPU_COMPOSITING !== '1') {
    app.commandLine.appendSwitch('disable-gpu-compositing');
  }
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
  process.exit(0);
}

let mainWindow = null;
let serverProc = null;
let quitting = false;
let appUpdater = null;
let launchPassthrough = [];
let launchDevtools = false;
let currentAppUrl = null;
let gpuFallbackAttempted = process.env.JBL_GPU_FALLBACK === '1';

function parseArgs(argv) {
  const passthrough = [];
  let devtools = false;
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--demo' || a === '--raw') {
      passthrough.push(a);
    } else if (a === '--address' && i + 1 < argv.length) {
      passthrough.push('--address', argv[++i]);
    } else if (a.startsWith('--address=')) {
      passthrough.push(a);
    } else if (a === '--devtools') {
      devtools = true;
    }
  }
  return { passthrough, devtools };
}

function resolveBackendDir() {
  const packaged = path.join(process.resourcesPath, 'backend');
  if (fs.existsSync(path.join(packaged, 'server.py'))) {
    return packaged;
  }
  return path.resolve(__dirname, '..');
}

function findPython() {
  const candidates = [
    process.env.JBL_PYTHON,
    '/usr/bin/python3',
    '/usr/local/bin/python3',
    '/bin/python3',
    'python3',
    'python',
  ].filter(Boolean);
  for (const cand of candidates) {
    if (cand === 'python3' || cand === 'python' || fs.existsSync(cand)) {
      return cand;
    }
  }
  return 'python3';
}

function isPortFree(port) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', () => resolve(false));
    srv.listen({ host: '127.0.0.1', port }, () => {
      srv.close(() => resolve(true));
    });
  });
}

function startBackend(backendDir, passthrough) {
  return new Promise(async (resolve, reject) => {
    const pythonBin = findPython();
    const serverPy = path.join(backendDir, 'server.py');
    const port = (await isPortFree(8770)) ? 8770 : 0;

    const args = [
      '-u',
      serverPy,
      '--host',
      '127.0.0.1',
      '--port',
      String(port),
      '--no-open',
      '--watch-stdin',
      '--reclaim-bridge',
      ...passthrough,
    ];

    const proc = spawn(pythonBin, args, {
      cwd: backendDir,
      stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONUNBUFFERED: '1' },
    });
    serverProc = proc;

    let settled = false;
    let stderrBuf = '';
    let stdoutBuf = '';

    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        reject(new Error(`Timed out waiting for local bridge.\n${stderrBuf || stdoutBuf}`));
      }
    }, 15000);

    proc.stdout.on('data', (chunk) => {
      const text = chunk.toString('utf8');
      stdoutBuf += text;
      process.stdout.write(text);
      const match = stdoutBuf.match(/^JBL_READY_URL=(http:\/\/127\.0\.0\.1:\d+)\s*$/m);
      if (match && !settled) {
        settled = true;
        clearTimeout(timer);
        resolve(match[1]);
      }
    });

    proc.stderr.on('data', (chunk) => {
      const text = chunk.toString('utf8');
      stderrBuf += text;
      process.stderr.write(text);
    });

    proc.on('error', (err) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`Failed to start Python (${pythonBin}): ${err.message}`));
      }
    });

    proc.on('exit', (code, signal) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`Bridge exited early (code=${code}, signal=${signal}).\n${stderrBuf}`));
      } else if (!quitting) {
        console.error(`Backend exited unexpectedly (code=${code}, signal=${signal})`);
      }
    });
  });
}

function stopBackend() {
  const proc = serverProc;
  serverProc = null;
  if (!proc || proc.killed) return Promise.resolve();
  return new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      resolve();
    };
    proc.once('exit', finish);
    try {
      proc.stdin.end();
    } catch (_) {}
    try {
      proc.kill('SIGTERM');
    } catch (_) {
      finish();
      return;
    }
    setTimeout(() => {
      try {
        if (proc.exitCode === null) proc.kill('SIGKILL');
      } catch (_) {}
      finish();
    }, 1400).unref();
  });
}

function createWindow(url, backendDir, devtools) {
  const workArea = screen.getPrimaryDisplay().workAreaSize;
  const width = Math.min(1440, Math.max(960, Math.round(workArea.width * 0.92)));
  const height = Math.min(940, Math.max(660, Math.round(workArea.height * 0.92)));
  const iconPath = path.join(backendDir, 'web', 'assets', 'app-icon.png');
  const preloadPath = path.join(__dirname, 'preload.js');

  Menu.setApplicationMenu(null);

  const win = new BrowserWindow({
    width,
    height,
    minWidth: 900,
    minHeight: 620,
    show: false,
    frame: false,
    roundedCorners: true,
    title: 'Tune 770NC — Control Center',
    backgroundColor: '#12100E',
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    autoHideMenuBar: true,
    webPreferences: {
      preload: preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
      zoomFactor: 1.1,
    },
  });

  mainWindow = win;

  const sendWinState = () => {
    if (!win.isDestroyed()) {
      win.webContents.send('jbl-window:state', {
        maximized: win.isMaximized(),
        fullscreen: win.isFullScreen(),
        focused: win.isFocused(),
      });
    }
  };
  win.on('maximize', sendWinState);
  win.on('unmaximize', sendWinState);
  win.on('enter-full-screen', sendWinState);
  win.on('leave-full-screen', sendWinState);
  win.on('focus', sendWinState);
  win.on('blur', sendWinState);

  win.webContents.on('before-input-event', (event, input) => {
    if (input.type === 'keyDown' && input.key === 'F11') {
      event.preventDefault();
      win.setFullScreen(!win.isFullScreen());
    }
  });

  win.webContents.setWindowOpenHandler(({ url: targetUrl }) => {
    if (/^https?:\/\//i.test(targetUrl) && !targetUrl.startsWith(url)) {
      shell.openExternal(targetUrl);
    }
    return { action: 'deny' };
  });

  currentAppUrl = url;
  let shown = false;
  let loadRetries = 0;
  let crashRetries = 0;

  const showMainWindow = () => {
    if (shown || win.isDestroyed()) return;
    shown = true;
    win.webContents.setZoomFactor(1.1);
    win.maximize();
    win.show();
    if (devtools) {
      win.webContents.openDevTools({ mode: 'detach' });
    }
    if (appUpdater && !launchPassthrough.includes('--demo') && process.env.JBL_DISABLE_AUTO_UPDATE !== '1') {
      appUpdater.start();
    }
  };

  const fallbackShowTimer = setTimeout(showMainWindow, 2500);
  fallbackShowTimer.unref();

  const renderFallbackError = (reason) => {
    if (win.isDestroyed()) return;
    const safeReason = String(reason || 'Could not load UI').replace(/[<>&"]/g, '');
    const html = `<!doctype html><html><body style="margin:0;background:#12100E;color:#FAF8F5;font-family:system-ui,sans-serif;display:grid;place-items:center;height:100vh;text-align:center"><div><h2 style="margin:0 0 8px">Tune 770NC Control Center</h2><p style="color:#B8B2AA;margin:0 0 18px">${safeReason}</p><button onclick="location.replace(${JSON.stringify(url)})" style="padding:10px 18px;border-radius:10px;border:0;background:#FF4F00;color:#fff;font-weight:600;cursor:pointer">Retry</button></div></body></html>`;
    win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
    showMainWindow();
  };

  win.webContents.on('did-finish-load', () => {
    win.webContents.setZoomFactor(1.1);
    sendWinState();
    if (appUpdater && !win.isDestroyed()) {
      win.webContents.send('jbl-updater:state', appUpdater.getState());
    }
  });

  win.webContents.on('did-fail-load', (_event, errorCode, errorDescription, _validatedURL, isMainFrame) => {
    if (!isMainFrame || errorCode === -3 || quitting || win.isDestroyed()) return;
    if (loadRetries < 3) {
      loadRetries += 1;
      setTimeout(() => {
        if (!quitting && !win.isDestroyed()) {
          win.loadURL(url);
        }
      }, 350);
    } else {
      renderFallbackError(`Load error (${errorCode}): ${errorDescription}`);
    }
  });

  win.webContents.on('render-process-gone', (_event, details) => {
    if (quitting || win.isDestroyed()) return;
    console.error(`Renderer exited (${details.reason}, code=${details.exitCode})`);
    if (crashRetries < 2) {
      crashRetries += 1;
      showMainWindow();
      win.loadURL(url);
    } else {
      renderFallbackError(`Renderer stopped (${details.reason})`);
    }
  });

  win.once('ready-to-show', () => {
    clearTimeout(fallbackShowTimer);
    showMainWindow();
  });

  win.on('closed', () => {
    clearTimeout(fallbackShowTimer);
    mainWindow = null;
  });

  win.loadURL(url);
}

app.on('child-process-gone', async (_event, details) => {
  if (quitting || details.type !== 'GPU' || details.reason === 'clean-exit' || gpuFallbackAttempted) {
    return;
  }
  gpuFallbackAttempted = true;
  console.error(`GPU process crashed (${details.reason}); retrying with software compositing.`);
  if (mainWindow && !mainWindow.isDestroyed()) {
    const targetUrl = currentAppUrl;
    const childEnv = { ...process.env, JBL_GPU_FALLBACK: '1' };
    const execTarget = process.env.APPIMAGE || process.execPath;
    const execArgs = process.env.APPIMAGE
      ? [...launchPassthrough, ...(launchDevtools ? ['--devtools'] : []), '--disable-gpu']
      : [...process.argv.slice(1), '--disable-gpu'];
    quitting = true;
    if (appUpdater) appUpdater.stop();
    await stopBackend();
    app.releaseSingleInstanceLock();
    const child = spawn(execTarget, execArgs, { detached: true, stdio: 'ignore', env: childEnv });
    child.unref();
    app.exit(0);
    void targetUrl;
  }
});

app.on('second-instance', () => {
  if (mainWindow) {
    if (!mainWindow.isVisible()) mainWindow.show();
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  }
});

app.on('before-quit', () => {
  quitting = true;
  if (appUpdater) appUpdater.stop();
  stopBackend();
});

app.on('window-all-closed', () => {
  quitting = true;
  if (appUpdater) appUpdater.stop();
  stopBackend();
  app.quit();
});

function setupUpdater() {
  appUpdater = createUpdater({
    appDir: __dirname,
    onState: (state) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('jbl-updater:state', state);
      }
    },
    onRestartRequested: async (appImagePath) => {
      quitting = true;
      if (appUpdater) appUpdater.stop();
      await stopBackend();
      app.releaseSingleInstanceLock();
      const childEnv = { ...process.env };
      delete childEnv.APPDIR;
      delete childEnv.APPIMAGE;
      delete childEnv.ARGV0;
      delete childEnv.OWD;
      const args = [...launchPassthrough, ...(launchDevtools ? ['--devtools'] : [])];
      const child = spawn(appImagePath, args, {
        detached: true,
        stdio: 'ignore',
        env: childEnv,
      });
      child.unref();
      app.exit(0);
    },
  });

  ipcMain.handle('jbl-window:minimize', () => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.minimize();
  });
  ipcMain.handle('jbl-window:toggle-maximize', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return false;
    if (mainWindow.isFullScreen()) {
      mainWindow.setFullScreen(false);
    } else if (mainWindow.isMaximized()) {
      mainWindow.unmaximize();
    } else {
      mainWindow.maximize();
    }
    return mainWindow.isMaximized();
  });
  ipcMain.handle('jbl-window:close', () => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.close();
  });
  ipcMain.handle('jbl-window:get-state', () => {
    if (!mainWindow || mainWindow.isDestroyed()) {
      return { maximized: false, fullscreen: false, focused: true };
    }
    return {
      maximized: mainWindow.isMaximized(),
      fullscreen: mainWindow.isFullScreen(),
      focused: mainWindow.isFocused(),
    };
  });

  ipcMain.handle('jbl-updater:get-state', () => appUpdater.getState());
  ipcMain.handle('jbl-updater:check', () => appUpdater.checkForUpdates({ manual: true }));
  ipcMain.handle('jbl-updater:install', () => appUpdater.installUpdate());
  ipcMain.handle('jbl-updater:restart', () => appUpdater.restartToApply());
  ipcMain.handle('jbl-updater:set-auto-update', (_ev, enabled) => appUpdater.setAutoUpdate(enabled));
}

app.whenReady().then(async () => {
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback) => {
    const allowed = ['clipboard-read', 'clipboard-sanitized-write'];
    const reqUrl = webContents.getURL();
    callback(reqUrl.startsWith('http://127.0.0.1:') && allowed.includes(permission));
  });

  const { passthrough, devtools } = parseArgs(process.argv.slice(1));
  launchPassthrough = passthrough;
  launchDevtools = devtools;
  const backendDir = resolveBackendDir();

  setupUpdater();

  try {
    const url = await startBackend(backendDir, passthrough);
    createWindow(url, backendDir, devtools);
  } catch (err) {
    dialog.showErrorBox('JBL Tune 770NC Control Center', err.message || String(err));
    quitting = true;
    if (appUpdater) appUpdater.stop();
    await stopBackend();
    app.quit();
  }
});

