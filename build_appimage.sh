#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="JBL-Tune-770NC-Control-Center"
OUT_APPIMAGE="${ROOT_DIR}/${APP_NAME}-x86_64.AppImage"
BUILD_DIR="${ROOT_DIR}/.appimage-build"
APPDIR="${BUILD_DIR}/AppDir"

ELECTRON_URL="https://github.com/electron/electron/releases/download/v35.7.5/electron-v35.7.5-linux-x64.zip"
ELECTRON_ZIP="${HOME}/.cache/electron/f71d58b9535ad2f1d90f09dd91a30fea648c4fe7e710e38a47d6983edd09e53f/electron-v35.7.5-linux-x64.zip"
RUNTIME_BIN="${HOME}/.cache/appimage-runtime/runtime-x86_64"

if [ ! -f "${ELECTRON_ZIP}" ]; then
  echo "==> Downloading Electron v35.7.5"
  mkdir -p "$(dirname "${ELECTRON_ZIP}")"
  curl -L --fail -o "${ELECTRON_ZIP}" "${ELECTRON_URL}"
fi

if [ ! -f "${RUNTIME_BIN}" ]; then
  mkdir -p "$(dirname "${RUNTIME_BIN}")"
  curl -L --fail -o "${RUNTIME_BIN}" "https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64"
fi

if ! command -v mksquashfs >/dev/null 2>&1; then
  echo "mksquashfs is required (install squashfs-tools)." >&2
  exit 1
fi

echo "==> Preparing AppDir at ${APPDIR}"
rm -rf "${BUILD_DIR}"
mkdir -p \
  "${APPDIR}/usr/lib/electron" \
  "${APPDIR}/usr/share/applications" \
  "${APPDIR}/usr/share/icons/hicolor/512x512/apps" \
  "${APPDIR}/usr/share/icons/hicolor/128x128/apps" \
  "${APPDIR}/usr/share/icons/hicolor/scalable/apps"

echo "==> Unpacking Electron v35.7.5"
python3 - "${ELECTRON_ZIP}" "${APPDIR}/usr/lib/electron" <<'PYEOF'
import os, sys, zipfile

zip_path, dest_dir = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(zip_path) as zf:
    for info in zf.infolist():
        if info.filename.startswith("locales/") and not info.filename.startswith("locales/en-US."):
            continue
        target = os.path.join(dest_dir, info.filename)
        if info.is_dir():
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        perm = info.external_attr >> 16
        if (perm & 0o170000) == 0o120000:
            link_target = zf.read(info).decode("utf-8")
            if os.path.lexists(target):
                os.unlink(target)
            os.symlink(link_target, target)
        else:
            with zf.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read())
            if perm:
                os.chmod(target, perm & 0o777)
PYEOF

rm -f "${APPDIR}/usr/lib/electron/resources/default_app.asar"
ln -sf electron "${APPDIR}/usr/lib/electron/jbl-tune-770nc"

echo "==> Bundling Electron app and Python backend"
mkdir -p "${APPDIR}/usr/lib/electron/resources/app"
cp "${ROOT_DIR}/electron/package.json" "${APPDIR}/usr/lib/electron/resources/app/"
cp "${ROOT_DIR}/electron/main.js" "${APPDIR}/usr/lib/electron/resources/app/"
cp "${ROOT_DIR}/electron/preload.js" "${APPDIR}/usr/lib/electron/resources/app/"
cp "${ROOT_DIR}/electron/updater.js" "${APPDIR}/usr/lib/electron/resources/app/"

PKG_VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["version"])' "${ROOT_DIR}/electron/package.json")"
APP_VERSION="${APP_VERSION:-${PKG_VERSION}}"
APP_COMMIT="${APP_COMMIT:-$(git -C "${ROOT_DIR}" rev-parse HEAD 2>/dev/null || echo "")}"
BUILT_AT="${BUILT_AT:-$(date -u +"%Y-%m-%dT%H:%M:%SZ")}"

python3 - "${APPDIR}/usr/lib/electron/resources/app" "${APP_VERSION}" "${APP_COMMIT}" "${BUILT_AT}" <<'PYEOF'
import json, os, sys
app_dir, version, commit, built_at = sys.argv[1:5]
pkg_path = os.path.join(app_dir, "package.json")
with open(pkg_path, "r", encoding="utf-8") as f:
    pkg = json.load(f)
pkg["version"] = version
with open(pkg_path, "w", encoding="utf-8") as f:
    json.dump(pkg, f, indent=2)
    f.write("\n")
with open(os.path.join(app_dir, "build-info.json"), "w", encoding="utf-8") as f:
    json.dump({
        "version": version,
        "commit": commit,
        "built_at": built_at,
        "repo": "Wayn-Git/JBL-Phone-App-REA",
    }, f, indent=2)
    f.write("\n")
PYEOF

BACKEND_DIR="${APPDIR}/usr/lib/electron/resources/backend"
mkdir -p "${BACKEND_DIR}"
cp "${ROOT_DIR}/jbl.py" "${BACKEND_DIR}/"
cp "${ROOT_DIR}/server.py" "${BACKEND_DIR}/"
cp -r "${ROOT_DIR}/web" "${BACKEND_DIR}/web"

echo "==> Installing desktop entry and icons"
cp "${ROOT_DIR}/web/assets/app-icon.png" "${APPDIR}/jbl-tune-770nc.png"
cp "${ROOT_DIR}/web/assets/app-icon.png" "${APPDIR}/.DirIcon"
cp "${ROOT_DIR}/web/assets/app-icon.png" "${APPDIR}/usr/share/icons/hicolor/512x512/apps/jbl-tune-770nc.png"
cp "${ROOT_DIR}/web/assets/app-icon-128.png" "${APPDIR}/usr/share/icons/hicolor/128x128/apps/jbl-tune-770nc.png"
cp "${ROOT_DIR}/web/assets/app-icon.svg" "${APPDIR}/usr/share/icons/hicolor/scalable/apps/jbl-tune-770nc.svg"

cat > "${APPDIR}/jbl-tune-770nc.desktop" <<'EOF'
[Desktop Entry]
Name=JBL Tune 770NC Control Center
Comment=Bluetooth Control Center, Equalizer, and Live Audio Visualizer for JBL Tune 770NC
Exec=AppRun %U
Icon=jbl-tune-770nc
Type=Application
Categories=AudioVideo;Audio;Settings;HardwareSettings;
StartupWMClass=JBL Tune 770NC Control Center
Terminal=false
EOF
cp "${APPDIR}/jbl-tune-770nc.desktop" "${APPDIR}/usr/share/applications/jbl-tune-770nc.desktop"

cat > "${APPDIR}/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
unset ELECTRON_RUN_AS_NODE
export ELECTRON_DISABLE_SANDBOX=1
export ELECTRON_OZONE_PLATFORM_HINT="${ELECTRON_OZONE_PLATFORM_HINT:-auto}"
export PATH="${PATH}:/opt/android-sdk/platform-tools:${HOME}/Android/Sdk/platform-tools"
exec "${SELF_DIR}/usr/lib/electron/jbl-tune-770nc" \
  "${SELF_DIR}/usr/lib/electron/resources/app" \
  --no-sandbox \
  --ozone-platform-hint="${ELECTRON_OZONE_PLATFORM_HINT}" \
  "$@"
EOF
chmod +x "${APPDIR}/AppRun"

echo "==> Building SquashFS image and assembling AppImage"
SQUASH_IMG="${BUILD_DIR}/app.squashfs"
mksquashfs "${APPDIR}" "${SQUASH_IMG}" -root-owned -noappend -comp zstd -Xcompression-level 15 -b 262144 >/dev/null

cat "${RUNTIME_BIN}" "${SQUASH_IMG}" > "${OUT_APPIMAGE}.tmp"
chmod +x "${OUT_APPIMAGE}.tmp"
mv "${OUT_APPIMAGE}.tmp" "${OUT_APPIMAGE}"

rm -rf "${BUILD_DIR}"
if command -v sha256sum >/dev/null 2>&1; then
  (cd "${ROOT_DIR}" && sha256sum "$(basename "${OUT_APPIMAGE}")" > "${OUT_APPIMAGE}.sha256")
fi
ls -lh "${OUT_APPIMAGE}"
echo "Built: ${OUT_APPIMAGE}"
