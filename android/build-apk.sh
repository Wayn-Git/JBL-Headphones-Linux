#!/usr/bin/env bash
# build-apk.sh — Build JBL Tune 770NC Android APKs and optionally install via adb.
#
# Usage:
#   ./build-apk.sh              # runs unit tests + builds dist/JBL-Tune-770NC-debug.apk
#   ./build-apk.sh --release    # builds dist/JBL-Tune-770NC-debug.apk and dist/JBL-Tune-770NC-release.apk
#   ./build-apk.sh --install    # builds and installs debug APK on connected USB phone via adb
#   ./build-apk.sh --release --install  # builds release APK and installs it on phone
set -euo pipefail

AND_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$AND_DIR/.." && pwd)"
cd "$AND_DIR"

INSTALL=0
RELEASE=0
for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=1 ;;
    --release) RELEASE=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 1 ;;
  esac
done

# Prefer JDK 17 or 21 when the host default Java is newer than Gradle supports.
if [ -z "${JAVA_HOME:-}" ]; then
  for cand in /usr/lib/jvm/java-21-openjdk /usr/lib/jvm/java-17-openjdk /usr/lib/jvm/java-21-temurin /usr/lib/jvm/java-17-temurin; do
    if [ -x "$cand/bin/java" ]; then
      export JAVA_HOME="$cand"
      export PATH="$JAVA_HOME/bin:$PATH"
      break
    fi
  done
fi

command -v java >/dev/null 2>&1 || {
  echo "ERROR: JDK 17 or 21 required" >&2
  exit 1
}

if [ -z "${ANDROID_HOME:-}" ] && [ -z "${ANDROID_SDK_ROOT:-}" ]; then
  if [ -d "$HOME/Android/Sdk/platforms/android-35" ]; then
    export ANDROID_HOME="$HOME/Android/Sdk"
  elif [ -d "/opt/android-sdk/platforms/android-35" ]; then
    export ANDROID_HOME="/opt/android-sdk"
  fi
fi

if [ -x "./gradlew" ]; then
  GRADLE="./gradlew"
elif command -v gradle >/dev/null 2>&1; then
  GRADLE="gradle"
else
  echo "ERROR: ./gradlew or gradle not found" >&2
  exit 1
fi

TASKS=(testDebugUnitTest assembleDebug)
if [ "$RELEASE" -eq 1 ]; then
  TASKS+=(assembleRelease)
fi

echo "==> Running unit tests, syncing web/ assets, and building Android APK..."
"$GRADLE" "${TASKS[@]}"

mkdir -p "$ROOT_DIR/dist"
DBG_SRC="$AND_DIR/app/build/outputs/apk/debug/app-debug.apk"
DBG_DST="$ROOT_DIR/dist/JBL-Tune-770NC-debug.apk"
cp "$DBG_SRC" "$DBG_DST"
echo "==> Built Debug APK: $DBG_DST ($(du -h "$DBG_DST" | cut -f1))"

TARGET_APK="$DBG_DST"
if [ "$RELEASE" -eq 1 ]; then
  REL_SRC="$AND_DIR/app/build/outputs/apk/release/app-release.apk"
  REL_DST="$ROOT_DIR/dist/JBL-Tune-770NC-release.apk"
  cp "$REL_SRC" "$REL_DST"
  echo "==> Built Release APK: $REL_DST ($(du -h "$REL_DST" | cut -f1))"
  TARGET_APK="$REL_DST"
fi

if [ "$INSTALL" -eq 1 ]; then
  command -v adb >/dev/null 2>&1 || { echo "ERROR: adb not found" >&2; exit 1; }
  echo "==> Installing $TARGET_APK on connected phone via adb..."
  if ! adb install -r "$TARGET_APK"; then
    echo "==> Signature changed; reinstalling cleanly..."
    adb uninstall io.github.wayngit.jbl770nc || true
    adb install "$TARGET_APK"
  fi
  adb shell am start -n io.github.wayngit.jbl770nc/.MainActivity
  echo "==> Launched on phone!"
fi
