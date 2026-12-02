#!/usr/bin/env bash
# Install the shell APK on a running emulator and open its first-run screen.
#
#   scripts/android/emulator_smoke_test.sh [APK] [OUT]
#
# The build job packages the APK; this is what shows the package is one a phone
# can take: it installs, its launcher activity starts, and the first-run screen -
# the player's "choose your disc" page - is on screen with its own text. Nothing
# in libmain.so runs here (that screen is Java), so the test needs no disc and no
# game module.
#
# .github/workflows/build-android-shell.yml runs it on the emulator its action starts:
# a google_apis x86_64 image. The app is arm64 only, and those images carry the
# libndk_translation native bridge, so arm64 libraries install and run on them
# (plain AOSP images advertise no arm64 ABI and refuse the install).
#
# Everything the emulator said - the screen dump, the activity state, logcat, the
# crash buffer and a screenshot - is written into OUT, which the workflow keeps.
set -uo pipefail

APK=${1:-build/android/BlueWake-app-shell.apk}
OUT=${2:-build/android/smoke-test}
ACTIVITY=dev.bluewake.android.FirstRunActivity
BOOT_TIMEOUT=${SMOKE_BOOT_TIMEOUT:-180}
SCREEN_TIMEOUT=${SMOKE_SCREEN_TIMEOUT:-90}
PROVENANCE=$(dirname "$APK")/BuilderProvenance.json
DUMP=/sdcard/window_dump.xml

log() { echo "==> $*"; }

record() {
  mkdir -p "$OUT"
  adb exec-out screencap -p > "$OUT/first-run.png" 2>/dev/null || true
  adb shell uiautomator dump "$DUMP" > /dev/null 2>&1 || true
  adb pull "$DUMP" "$OUT/window_dump.xml" > /dev/null 2>&1 || true
  adb shell dumpsys activity activities > "$OUT/activity.txt" 2>/dev/null || true
  adb shell dumpsys window windows > "$OUT/windows.txt" 2>/dev/null || true
  adb shell getprop ro.product.cpu.abilist > "$OUT/abilist.txt" 2>/dev/null || true
  adb shell getprop ro.dalvik.vm.native.bridge > "$OUT/native-bridge.txt" 2>/dev/null || true
  adb shell pidof "$PKG" > "$OUT/pid.txt" 2>/dev/null || true
  adb logcat -d -v threadtime > "$OUT/logcat.txt" 2>/dev/null || true
  adb logcat -d -b crash -v threadtime > "$OUT/crash.txt" 2>/dev/null || true
  log "the emulator's record is in $OUT"
}

fail() {
  echo "smoke test: $*" >&2
  record
  exit 1
}

test -s "$APK" || fail "no APK at $APK (build it with scripts/android/build_shell.py)"
test -f "$PROVENANCE" || fail "no $PROVENANCE beside the APK to take the package name from"
PKG=$(sed -n 's/.*"package": *"\([^"]*\)".*/\1/p' "$PROVENANCE" | head -1)
test -n "$PKG" || fail "no package name in $PROVENANCE"
log "APK $APK, package $PKG"

adb wait-for-device || fail "no emulator to talk to"
for ((i = 0; i < BOOT_TIMEOUT; i++)); do
  test "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 && break
  sleep 1
done
test "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 || fail "the emulator did not finish booting in ${BOOT_TIMEOUT}s"
log "the emulator booted: $(adb shell getprop ro.product.cpu.abilist | tr -d '\r'), native bridge $(adb shell getprop ro.dalvik.vm.native.bridge | tr -d '\r')"

log "installing $APK"
adb install -r "$APK" || fail "the emulator refused to install the APK"
adb shell dumpsys package "$PKG" | sed -n 's/^ *versionName=.*/&/p' | head -1 || true

log "starting $PKG/$ACTIVITY"
started=$(adb shell am start -W -n "$PKG/$ACTIVITY" 2>&1)
echo "$started"
case "$started" in
  *"Status: ok"*) ;;
  *) fail "the first-run activity did not start" ;;
esac

# The activity being on top is not the screen being drawn: wait for the page's
# own text in the accessibility tree, which is what a player would read.
screen=""
for ((i = 0; i < SCREEN_TIMEOUT; i++)); do
  adb shell uiautomator dump "$DUMP" > /dev/null 2>&1
  screen=$(adb shell cat "$DUMP" 2>/dev/null)
  case "$screen" in
    *"Choose Disc Image"*) break ;;
  esac
  screen=""
  sleep 1
done
test -n "$screen" || fail "the first-run screen never showed its \"Choose Disc Image\" button"
case "$screen" in
  *"needs your own disc image"*) ;;
  *) fail "the first-run screen is missing its explanation of the disc it needs" ;;
esac

resumed=$(adb shell dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity' | head -2)
case "$resumed" in
  *"$PKG/$ACTIVITY"*) ;;
  *) fail "the resumed activity is not $PKG/$ACTIVITY: $resumed" ;;
esac

adb shell pidof "$PKG" | tr -d '\r' | grep -q . || fail "the app is not running after its screen was shown"
if adb logcat -d -b crash | grep -q "Process: $PKG"; then
  fail "the app's process crashed"
fi

record
log "the app installed, started and drew its first-run screen"
