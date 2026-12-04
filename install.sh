#!/usr/bin/env bash
set -euo pipefail

REPO="Wayn-Git/JBL-Phone-App-REA"
BRANCH="main"
APPIMAGE_NAME="JBL-Tune-770NC-Control-Center-x86_64.AppImage"
RELEASE_URL="https://github.com/${REPO}/releases/latest/download/${APPIMAGE_NAME}"
RAW_BASE="https://raw.githubusercontent.com/${REPO}/${BRANCH}"

BIN_DIR="${HOME}/.local/bin"
APP_DIR="${HOME}/.local/share/applications"
ICON_BASE="${HOME}/.local/share/icons/hicolor"
INSTALL_PATH="${BIN_DIR}/${APPIMAGE_NAME}"
CLI_LINK="${BIN_DIR}/jbl-tune-770nc"
DESKTOP_FILE="${APP_DIR}/jbl-tune-770nc.desktop"

if [ "$(uname -m)" != "x86_64" ]; then
  echo "Unsupported architecture: $(uname -m) (x86_64 required)." >&2
  exit 1
fi

for cmd in curl python3; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "Missing required dependency: ${cmd}" >&2
    exit 1
  fi
done

mkdir -p \
  "${BIN_DIR}" \
  "${APP_DIR}" \
  "${ICON_BASE}/512x512/apps" \
  "${ICON_BASE}/128x128/apps" \
  "${ICON_BASE}/scalable/apps"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

echo "==> Installing JBL Tune 770NC Control Center"
if curl -fsSL --retry 2 -o "${TMP_DIR}/${APPIMAGE_NAME}" "${RELEASE_URL}"; then
  if curl -fsSL --retry 1 -o "${TMP_DIR}/${APPIMAGE_NAME}.sha256" "${RELEASE_URL}.sha256" 2>/dev/null; then
    EXPECTED_SHA="$(awk '{print $1}' "${TMP_DIR}/${APPIMAGE_NAME}.sha256" | tr -d '[:space:]')"
    if [ -n "${EXPECTED_SHA}" ] && command -v sha256sum >/dev/null 2>&1; then
      ACTUAL_SHA="$(sha256sum "${TMP_DIR}/${APPIMAGE_NAME}" | awk '{print $1}')"
      if [ "${ACTUAL_SHA}" != "${EXPECTED_SHA}" ]; then
        echo "Checksum verification failed for downloaded AppImage." >&2
        exit 1
      fi
    fi
  fi
  chmod +x "${TMP_DIR}/${APPIMAGE_NAME}"
  cp "${TMP_DIR}/${APPIMAGE_NAME}" "${INSTALL_PATH}.tmp.$$"
  chmod +x "${INSTALL_PATH}.tmp.$$"
  mv -f "${INSTALL_PATH}.tmp.$$" "${INSTALL_PATH}"
else
  echo "==> Release binary unavailable; building AppImage from ${REPO}@${BRANCH}"
  if ! command -v git >/dev/null 2>&1 || ! command -v mksquashfs >/dev/null 2>&1; then
    echo "Fallback build requires git and mksquashfs (squashfs-tools)." >&2
    exit 1
  fi
  git clone --depth 1 --branch "${BRANCH}" "https://github.com/${REPO}.git" "${TMP_DIR}/src"
  bash "${TMP_DIR}/src/build_appimage.sh"
  cp "${TMP_DIR}/src/${APPIMAGE_NAME}" "${INSTALL_PATH}.tmp.$$"
  chmod +x "${INSTALL_PATH}.tmp.$$"
  mv -f "${INSTALL_PATH}.tmp.$$" "${INSTALL_PATH}"
fi

USE_EXTRACT_RUN=0
if ! "${INSTALL_PATH}" --appimage-version >/dev/null 2>&1; then
  if APPIMAGE_EXTRACT_AND_RUN=1 "${INSTALL_PATH}" --appimage-version >/dev/null 2>&1; then
    USE_EXTRACT_RUN=1
    echo "Note: FUSE2 not available; configuring extract-and-run launcher."
  fi
fi

rm -f "${CLI_LINK}"
if [ "${USE_EXTRACT_RUN}" -eq 1 ]; then
  cat > "${CLI_LINK}" <<EOF
#!/usr/bin/env bash
export APPIMAGE_EXTRACT_AND_RUN=1
exec "${INSTALL_PATH}" "\$@"
EOF
  chmod +x "${CLI_LINK}"
  DESKTOP_EXEC="env APPIMAGE_EXTRACT_AND_RUN=1 ${INSTALL_PATH} %U"
else
  ln -sf "${INSTALL_PATH}" "${CLI_LINK}"
  DESKTOP_EXEC="${INSTALL_PATH} %U"
fi

echo "==> Installing icons and desktop entry"
curl -fsSL -o "${ICON_BASE}/512x512/apps/jbl-tune-770nc.png" "${RAW_BASE}/web/assets/app-icon.png"
curl -fsSL -o "${ICON_BASE}/128x128/apps/jbl-tune-770nc.png" "${RAW_BASE}/web/assets/app-icon-128.png"
curl -fsSL -o "${ICON_BASE}/scalable/apps/jbl-tune-770nc.svg" "${RAW_BASE}/web/assets/app-icon.svg"

cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Name=JBL Tune 770NC Control Center
Comment=Bluetooth Control Center, Equalizer, and Live Audio Visualizer for JBL Tune 770NC
Exec=${DESKTOP_EXEC}
Icon=jbl-tune-770nc
Type=Application
Categories=AudioVideo;Audio;Settings;HardwareSettings;
StartupWMClass=JBL Tune 770NC Control Center
Terminal=false
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${APP_DIR}" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "${ICON_BASE}" >/dev/null 2>&1 || true
fi

if ! command -v bluetoothctl >/dev/null 2>&1; then
  echo "Warning: bluetoothctl not found (install bluez for Bluetooth control)." >&2
fi

echo "Installed: ${INSTALL_PATH}"
echo "Launcher:  ${CLI_LINK}"
echo "Desktop:   ${DESKTOP_FILE}"
