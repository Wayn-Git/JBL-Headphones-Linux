'use strict';

const { app, BrowserWindow, Menu, dialog, screen, session, shell } = require('electron');
const { spawn } = require('child_process');
const fs = require('fs');
const net = require('net');
const path = require('path');

app.setName('JBL Tune 770NC Control Center');
if (typeof app.setDesktopName === 'function') {
  app.setDesktopName('jbl-tune-770nc.desktop');
}

// Smooth 60/120fps GPU compositing & native Wayland/X11 scaling
app.commandLine.appendSwitch('ozone-platform-hint', 'auto');
app.commandLine.appendSwitch('enable-gpu-rasterization');
app.commandLine.appendSwitch('ignore-gpu-blocklist');
app.commandLine.appendSwitch('enable-features', 'WaylandWindowDecorations');

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
  process.exit(0);
}

let mainWindow = null;
let serverProc = null;
let quitting = false;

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
    'python3',
  ].filter(Boolean);
  for (const cand of candidates) {
    if (cand === 'python3' || fs.existsSync(cand)) {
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
    }, 10000);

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
  if (!proc || proc.killed) return;
  try {
    proc.stdin.end();
  } catch (_) {}
  try {
    proc.kill('SIGTERM');
  } catch (_) {}
  setTimeout(() => {
    try {
      if (proc.exitCode === null) proc.kill('SIGKILL');
    } catch (_) {}
  }, 1200).unref();
}

function createWindow(url, backendDir, devtools) {
  const workArea = screen.getPrimaryDisplay().workAreaSize;
  const width = Math.min(1440, Math.max(960, Math.round(workArea.width * 0.92)));
  const height = Math.min(940, Math.max(660, Math.round(workArea.height * 0.92)));
  const iconPath = path.join(backendDir, 'web', 'assets', 'app-icon.png');

  Menu.setApplicationMenu(null);

  const win = new BrowserWindow({
    width,
    height,
    minWidth: 900,
    minHeight: 620,
    show: false,
    title: 'Tune 770NC — Control Center',
    backgroundColor: '#11100E',
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
      zoomFactor: 1.1,
    },
  });

  mainWindow = win;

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

  win.webContents.on('did-finish-load', () => {
    win.webContents.setZoomFactor(1.1);
  });

  win.once('ready-to-show', () => {
    win.webContents.setZoomFactor(1.1);
    win.maximize();
    win.show();
    if (devtools) {
      win.webContents.openDevTools({ mode: 'detach' });
    }
  });

  win.on('closed', () => {
    mainWindow = null;
  });

  win.loadURL(url);
}

app.on('second-instance', () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  }
});

app.on('before-quit', () => {
  quitting = true;
  stopBackend();
});

app.on('window-all-closed', () => {
  quitting = true;
  stopBackend();
  app.quit();
});

app.whenReady().then(async () => {
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback) => {
    const allowed = ['clipboard-read', 'clipboard-sanitized-write'];
    const reqUrl = webContents.getURL();
    callback(reqUrl.startsWith('http://127.0.0.1:') && allowed.includes(permission));
  });

  const { passthrough, devtools } = parseArgs(process.argv.slice(1));
  const backendDir = resolveBackendDir();

  try {
    const url = await startBackend(backendDir, passthrough);
    createWindow(url, backendDir, devtools);
  } catch (err) {
    dialog.showErrorBox('JBL Tune 770NC Control Center', err.message || String(err));
    quitting = true;
    stopBackend();
    app.quit();
  }
});

