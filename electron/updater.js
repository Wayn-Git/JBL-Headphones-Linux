'use strict';

const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const https = require('https');
const os = require('os');
const path = require('path');

const DEFAULT_REPO = 'Wayn-Git/JBL-Phone-App-REA';
const ASSET_NAME = 'JBL-Tune-770NC-Control-Center-x86_64.AppImage';
const CHECK_INTERVAL_MS = 4 * 60 * 60 * 1000;
const INITIAL_CHECK_DELAY_MS = 4500;
const REQUEST_TIMEOUT_MS = 15000;
const DOWNLOAD_TIMEOUT_MS = 5 * 60 * 1000;
const MAX_REDIRECTS = 8;

function parseSemver(raw) {
  const m = String(raw || '').trim().match(/^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?/);
  if (!m) return null;
  return {
    major: Number(m[1]),
    minor: Number(m[2]),
    patch: Number(m[3]),
    pre: m[4] || '',
  };
}

function compareVersions(a, b) {
  const va = parseSemver(a);
  const vb = parseSemver(b);
  if (!va || !vb) {
    return String(a || '').localeCompare(String(b || ''));
  }
  for (const key of ['major', 'minor', 'patch']) {
    if (va[key] !== vb[key]) return va[key] > vb[key] ? 1 : -1;
  }
  if (va.pre === vb.pre) return 0;
  if (!va.pre) return 1;
  if (!vb.pre) return -1;
  return va.pre.localeCompare(vb.pre);
}

function isRemoteNewer(remote, local) {
  if (!remote || !remote.version) return false;
  const cmp = compareVersions(remote.version, local.version);
  if (cmp > 0) return true;
  if (cmp < 0) return false;
  if (
    remote.commit &&
    local.commit &&
    remote.commit !== local.commit &&
    remote.publishedAt &&
    local.builtAt
  ) {
    const remoteMs = Date.parse(remote.publishedAt);
    const localMs = Date.parse(local.builtAt);
    if (Number.isFinite(remoteMs) && Number.isFinite(localMs) && remoteMs > localMs + 60000) {
      return true;
    }
  }
  return false;
}

function readBuildInfo(appDir) {
  const pkgPath = path.join(appDir, 'package.json');
  const buildPath = path.join(appDir, 'build-info.json');
  let pkg = {};
  let info = {};
  try {
    if (fs.existsSync(pkgPath)) {
      pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8'));
    }
  } catch (_) {}
  try {
    if (fs.existsSync(buildPath)) {
      info = JSON.parse(fs.readFileSync(buildPath, 'utf8'));
    }
  } catch (_) {}
  return {
    version: String(info.version || pkg.version || '1.1.2'),
    commit: String(info.commit || ''),
    builtAt: String(info.built_at || ''),
    repo: String(info.repo || DEFAULT_REPO),
  };
}

function getConfigPath() {
  const base = process.env.XDG_CONFIG_HOME || path.join(os.homedir(), '.config');
  return path.join(base, 'jbl-tune-770nc', 'config.json');
}

function readAutoUpdateConfig() {
  try {
    const cfgPath = getConfigPath();
    if (fs.existsSync(cfgPath)) {
      const parsed = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
      if (parsed && typeof parsed.auto_update === 'boolean') {
        return parsed.auto_update;
      }
    }
  } catch (_) {}
  return true;
}

function resolveAppImageTarget(envAppImage) {
  const raw = String(envAppImage || '').trim();
  if (!raw) return { path: null, canSelfUpdate: false };
  let resolved = raw;
  try {
    resolved = fs.realpathSync(raw);
  } catch (_) {}
  try {
    const dir = path.dirname(resolved);
    fs.accessSync(dir, fs.constants.W_OK);
    if (fs.existsSync(resolved)) {
      fs.accessSync(resolved, fs.constants.R_OK);
      return { path: resolved, canSelfUpdate: true };
    }
  } catch (_) {}
  return { path: resolved, canSelfUpdate: false };
}

function isAllowedUrl(rawUrl, allowLocalHttp) {
  try {
    const u = new URL(rawUrl);
    if (u.protocol === 'https:') return true;
    if (allowLocalHttp && u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost')) {
      return true;
    }
  } catch (_) {}
  return false;
}

function fetchText(url, { headers = {}, timeoutMs = REQUEST_TIMEOUT_MS, allowLocalHttp = false, redirectsLeft = MAX_REDIRECTS } = {}) {
  return new Promise((resolve, reject) => {
    if (!isAllowedUrl(url, allowLocalHttp)) {
      reject(new Error(`Disallowed update URL: ${url}`));
      return;
    }
    const client = url.startsWith('https:') ? https : http;
    const req = client.get(url, { headers, timeout: timeoutMs }, (res) => {
      const status = res.statusCode || 0;
      if ([301, 302, 303, 307, 308].includes(status) && res.headers.location) {
        res.resume();
        if (redirectsLeft <= 0) {
          reject(new Error('Too many redirects while checking for updates.'));
          return;
        }
        const nextUrl = new URL(res.headers.location, url).toString();
        fetchText(nextUrl, { headers, timeoutMs, allowLocalHttp, redirectsLeft: redirectsLeft - 1 }).then(resolve, reject);
        return;
      }
      const chunks = [];
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => {
        const body = Buffer.concat(chunks).toString('utf8');
        if (status >= 200 && status < 300) {
          resolve({ status, body, url });
        } else {
          const err = new Error(`HTTP ${status} from update server`);
          err.statusCode = status;
          err.body = body;
          reject(err);
        }
      });
    });
    req.on('timeout', () => req.destroy(new Error('Update check timed out.')));
    req.on('error', reject);
  });
}

function downloadToFile(
  url,
  destPath,
  {
    headers = {},
    timeoutMs = DOWNLOAD_TIMEOUT_MS,
    allowLocalHttp = false,
    redirectsLeft = MAX_REDIRECTS,
    expectedSize = 0,
    onProgress = null,
  } = {}
) {
  return new Promise((resolve, reject) => {
    if (!isAllowedUrl(url, allowLocalHttp)) {
      reject(new Error(`Disallowed download URL: ${url}`));
      return;
    }
    const client = url.startsWith('https:') ? https : http;
    const req = client.get(url, { headers, timeout: timeoutMs }, (res) => {
      const status = res.statusCode || 0;
      if ([301, 302, 303, 307, 308].includes(status) && res.headers.location) {
        res.resume();
        if (redirectsLeft <= 0) {
          reject(new Error('Too many redirects while downloading update.'));
          return;
        }
        const nextUrl = new URL(res.headers.location, url).toString();
        downloadToFile(nextUrl, destPath, {
          headers,
          timeoutMs,
          allowLocalHttp,
          redirectsLeft: redirectsLeft - 1,
          expectedSize,
          onProgress,
        }).then(resolve, reject);
        return;
      }
      if (status < 200 || status >= 300) {
        res.resume();
        reject(new Error(`Download failed with HTTP ${status}`));
        return;
      }

      const totalBytes = Number(res.headers['content-length'] || expectedSize || 0);
      let downloadedBytes = 0;
      let lastEmitAt = 0;
      const hash = crypto.createHash('sha256');
      const out = fs.createWriteStream(destPath, { mode: 0o755 });
      let settled = false;

      const fail = (err) => {
        if (settled) return;
        settled = true;
        res.destroy();
        out.destroy();
        try { fs.unlinkSync(destPath); } catch (_) {}
        reject(err);
      };

      res.on('data', (chunk) => {
        downloadedBytes += chunk.length;
        hash.update(chunk);
        const now = Date.now();
        if (onProgress && (now - lastEmitAt >= 180 || (totalBytes > 0 && downloadedBytes >= totalBytes))) {
          lastEmitAt = now;
          onProgress(downloadedBytes, totalBytes);
        }
      });

      res.on('error', fail);
      out.on('error', fail);
      out.on('finish', () => {
        if (settled) return;
        settled = true;
        resolve({
          bytes: downloadedBytes,
          sha256: hash.digest('hex').toLowerCase(),
        });
      });

      res.pipe(out);
    });
    req.on('timeout', () => req.destroy(new Error('Update download timed out.')));
    req.on('error', reject);
  });
}

function parseManifestJson(body, repo) {
  const data = JSON.parse(body);
  if (!data || !data.version || !data.download_url) {
    throw new Error('Malformed latest.json manifest.');
  }
  return {
    version: String(data.version).replace(/^v/, ''),
    tag: String(data.tag || `v${String(data.version).replace(/^v/, '')}`),
    commit: String(data.commit || ''),
    publishedAt: String(data.published_at || ''),
    downloadUrl: String(data.download_url),
    sha256: data.sha256 ? String(data.sha256).replace(/^sha256:/i, '').trim().toLowerCase() : '',
    size: Number(data.size || 0),
    notes: String(data.notes || ''),
    releaseUrl: String(data.release_url || `https://github.com/${repo}/releases/tag/${data.tag || `v${data.version}`}`),
  };
}

function parseReleaseApiPayload(body, repo) {
  const rel = JSON.parse(body);
  if (!rel || !rel.tag_name) {
    throw new Error('Unexpected GitHub release payload.');
  }
  const assets = Array.isArray(rel.assets) ? rel.assets : [];
  const appAsset = assets.find((a) => a.name === ASSET_NAME) || assets.find((a) => String(a.name || '').endsWith('.AppImage'));
  if (!appAsset || !appAsset.browser_download_url) {
    throw new Error('Release does not contain an x86_64 AppImage asset.');
  }
  const shaAsset = assets.find((a) => a.name === `${appAsset.name}.sha256` || String(a.name || '').endsWith('.sha256'));
  const digestRaw = String(appAsset.digest || '');
  const sha256 = digestRaw.toLowerCase().startsWith('sha256:') ? digestRaw.slice(7).toLowerCase() : '';
  return {
    version: String(rel.tag_name).replace(/^v/, ''),
    tag: String(rel.tag_name),
    commit: '',
    publishedAt: String(rel.published_at || ''),
    downloadUrl: String(appAsset.browser_download_url),
    sha256Url: shaAsset ? String(shaAsset.browser_download_url) : '',
    sha256,
    size: Number(appAsset.size || 0),
    notes: String(rel.body || ''),
    releaseUrl: String(rel.html_url || `https://github.com/${repo}/releases/tag/${rel.tag_name}`),
  };
}

function verifyAppImageFile(filePath, expectedSha256, expectedSize) {
  const stat = fs.statSync(filePath);
  if (expectedSize > 0 && stat.size !== expectedSize) {
    throw new Error(`Downloaded AppImage size mismatch (${stat.size} != ${expectedSize}).`);
  }
  if (stat.size < 1024) {
    throw new Error('Downloaded file is too small to be a valid AppImage.');
  }
  const fd = fs.openSync(filePath, 'r');
  try {
    const hdr = Buffer.alloc(4);
    fs.readSync(fd, hdr, 0, 4, 0);
    if (!hdr.equals(Buffer.from([0x7f, 0x45, 0x4c, 0x46]))) {
      throw new Error('Downloaded file is not a valid ELF AppImage executable.');
    }
  } finally {
    fs.closeSync(fd);
  }
  if (expectedSha256) {
    const actual = crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex').toLowerCase();
    if (actual !== expectedSha256.toLowerCase()) {
      throw new Error('Downloaded AppImage failed SHA-256 verification.');
    }
  }
}

function createUpdater({
  appDir,
  envAppImage = process.env.APPIMAGE,
  manifestUrl = process.env.JBL_UPDATE_URL || '',
  onState = null,
  onRestartRequested = null,
  allowLocalHttp = Boolean(process.env.JBL_UPDATE_URL),
} = {}) {
  const build = readBuildInfo(appDir);
  const target = resolveAppImageTarget(envAppImage);
  const ua = `jbl-tune-770nc-updater/${build.version}`;
  const defaultManifestUrl = `https://github.com/${build.repo}/releases/latest/download/latest.json`;
  const apiReleaseUrl = `https://api.github.com/repos/${build.repo}/releases/latest`;

  let autoUpdate = readAutoUpdateConfig();
  let checkInFlight = null;
  let downloadInFlight = null;
  let pendingRelease = null;
  let appliedBuild = null;
  let intervalTimer = null;
  let initialTimer = null;

  let state = {
    status: 'idle',
    currentVersion: build.version,
    currentCommit: build.commit,
    availableVersion: null,
    availableTag: null,
    releaseNotes: '',
    releaseUrl: `https://github.com/${build.repo}/releases`,
    progress: 0,
    downloadedBytes: 0,
    totalBytes: 0,
    checkedAt: null,
    error: null,
    autoUpdate,
    canSelfUpdate: target.canSelfUpdate,
    appImagePath: target.path,
    appliedOnDisk: false,
    runtime: target.path ? 'appimage' : 'source',
  };

  function emit(patch) {
    state = { ...state, ...patch };
    if (typeof onState === 'function') {
      try {
        onState({ ...state });
      } catch (_) {}
    }
    return { ...state };
  }

  async function fetchLatestManifest() {
    const primary = manifestUrl || defaultManifestUrl;
    try {
      const res = await fetchText(primary, {
        headers: { 'User-Agent': ua, Accept: 'application/json' },
        allowLocalHttp,
      });
      return parseManifestJson(res.body, build.repo);
    } catch (err) {
      if (manifestUrl) throw err;
      const res = await fetchText(apiReleaseUrl, {
        headers: { 'User-Agent': ua, Accept: 'application/vnd.github+json' },
        allowLocalHttp,
      });
      const parsed = parseReleaseApiPayload(res.body, build.repo);
      if (!parsed.sha256 && parsed.sha256Url) {
        try {
          const shaRes = await fetchText(parsed.sha256Url, {
            headers: { 'User-Agent': ua },
            allowLocalHttp,
          });
          const m = shaRes.body.trim().match(/^([0-9a-fA-F]{64})\b/);
          if (m) parsed.sha256 = m[1].toLowerCase();
        } catch (_) {}
      }
      return parsed;
    }
  }

  async function installUpdate(release = pendingRelease) {
    if (downloadInFlight) return downloadInFlight;
    if (!release) return { ...state };
    if (!target.canSelfUpdate || !target.path) {
      return emit({
        status: 'available',
        availableVersion: release.version,
        availableTag: release.tag,
        releaseNotes: release.notes,
        releaseUrl: release.releaseUrl,
        error: null,
      });
    }
    if (
      appliedBuild &&
      appliedBuild.version === release.version &&
      (!release.sha256 || appliedBuild.sha256 === release.sha256)
    ) {
      return emit({ status: 'ready', appliedOnDisk: true });
    }

    const dir = path.dirname(target.path);
    const tmpPath = path.join(dir, `.${path.basename(target.path)}.update.tmp`);

    downloadInFlight = (async () => {
      emit({
        status: 'downloading',
        availableVersion: release.version,
        availableTag: release.tag,
        releaseNotes: release.notes,
        releaseUrl: release.releaseUrl,
        progress: 0,
        downloadedBytes: 0,
        totalBytes: release.size || 0,
        error: null,
      });

      try {
        try { fs.unlinkSync(tmpPath); } catch (_) {}
        const dl = await downloadToFile(release.downloadUrl, tmpPath, {
          headers: { 'User-Agent': ua },
          allowLocalHttp,
          expectedSize: release.size || 0,
          onProgress: (downloadedBytes, totalBytes) => {
            const pct = totalBytes > 0 ? Math.min(99, Math.round((downloadedBytes / totalBytes) * 100)) : 0;
            emit({
              status: 'downloading',
              progress: pct,
              downloadedBytes,
              totalBytes,
            });
          },
        });

        verifyAppImageFile(tmpPath, release.sha256, release.size || 0);
        if (release.sha256 && dl.sha256 !== release.sha256) {
          throw new Error('Downloaded AppImage SHA-256 mismatch.');
        }

        fs.chmodSync(tmpPath, 0o755);
        fs.renameSync(tmpPath, target.path);

        appliedBuild = {
          version: release.version,
          commit: release.commit,
          sha256: dl.sha256,
        };

        return emit({
          status: 'ready',
          availableVersion: release.version,
          availableTag: release.tag,
          releaseNotes: release.notes,
          releaseUrl: release.releaseUrl,
          progress: 100,
          downloadedBytes: dl.bytes,
          totalBytes: dl.bytes,
          appliedOnDisk: true,
          error: null,
        });
      } catch (err) {
        try { fs.unlinkSync(tmpPath); } catch (_) {}
        return emit({
          status: 'error',
          error: err.message || String(err),
          progress: 0,
        });
      } finally {
        downloadInFlight = null;
      }
    })();

    return downloadInFlight;
  }

  async function checkForUpdates({ manual = false } = {}) {
    if (checkInFlight) return checkInFlight;
    if (downloadInFlight) return { ...state };

    checkInFlight = (async () => {
      emit({
        status: state.appliedOnDisk ? state.status : 'checking',
        error: null,
      });
      try {
        const remote = await fetchLatestManifest();
        const checkedAt = new Date().toISOString();

        if (
          appliedBuild &&
          appliedBuild.version === remote.version &&
          (!remote.sha256 || appliedBuild.sha256 === remote.sha256)
        ) {
          return emit({
            status: 'ready',
            availableVersion: remote.version,
            availableTag: remote.tag,
            releaseNotes: remote.notes,
            releaseUrl: remote.releaseUrl,
            checkedAt,
            appliedOnDisk: true,
          });
        }

        if (!isRemoteNewer(remote, build)) {
          pendingRelease = null;
          return emit({
            status: 'up-to-date',
            availableVersion: remote.version,
            availableTag: remote.tag,
            releaseNotes: remote.notes,
            releaseUrl: remote.releaseUrl,
            checkedAt,
            error: null,
          });
        }

        pendingRelease = remote;
        emit({
          status: 'available',
          availableVersion: remote.version,
          availableTag: remote.tag,
          releaseNotes: remote.notes,
          releaseUrl: remote.releaseUrl,
          checkedAt,
          error: null,
        });

        if (target.canSelfUpdate && (autoUpdate || manual)) {
          return await installUpdate(remote);
        }
        return { ...state };
      } catch (err) {
        return emit({
          status: manual ? 'error' : (state.appliedOnDisk ? 'ready' : 'idle'),
          checkedAt: new Date().toISOString(),
          error: manual ? (err.message || String(err)) : null,
        });
      } finally {
        checkInFlight = null;
      }
    })();

    return checkInFlight;
  }

  function setAutoUpdate(enabled) {
    autoUpdate = Boolean(enabled);
    emit({ autoUpdate });
    if (autoUpdate && pendingRelease && target.canSelfUpdate && !state.appliedOnDisk) {
      installUpdate(pendingRelease);
    }
    return { ...state };
  }

  async function restartToApply() {
    if (!target.path || typeof onRestartRequested !== 'function') {
      return { ok: false, error: 'Restart only applies when running from the packaged AppImage.' };
    }
    await onRestartRequested(target.path);
    return { ok: true };
  }

  function start() {
    if (initialTimer || intervalTimer) return;
    initialTimer = setTimeout(() => {
      initialTimer = null;
      if (autoUpdate) {
        checkForUpdates({ manual: false });
      }
    }, INITIAL_CHECK_DELAY_MS);
    initialTimer.unref();

    intervalTimer = setInterval(() => {
      if (autoUpdate) {
        checkForUpdates({ manual: false });
      }
    }, CHECK_INTERVAL_MS);
    intervalTimer.unref();
  }

  function stop() {
    if (initialTimer) {
      clearTimeout(initialTimer);
      initialTimer = null;
    }
    if (intervalTimer) {
      clearInterval(intervalTimer);
      intervalTimer = null;
    }
  }

  return {
    getState: () => ({ ...state }),
    checkForUpdates,
    installUpdate,
    restartToApply,
    setAutoUpdate,
    start,
    stop,
  };
}

module.exports = {
  ASSET_NAME,
  DEFAULT_REPO,
  compareVersions,
  createUpdater,
  isRemoteNewer,
  parseManifestJson,
  parseReleaseApiPayload,
  parseSemver,
  readBuildInfo,
  verifyAppImageFile,
};
