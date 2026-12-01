#!/bin/bash
# Accessibility checks for the GOV.UK app, built on the existing Maestro flows.
#
# Screen checks (default): walks a journey of existing flows, saving each
# screen's accessibility tree and a screenshot, then checks them against the
# WCAG 2.2 rules that can be tested automatically (see scripts/a11y-audit.py).
#   ./run-accessibility.sh                                     onboarding journey
#   ./run-accessibility.sh accessibility/journeys/<file>.txt   another journey
#
# Accessibility settings: turn settings on for the screen checks, or for any
# existing tests. The device's own settings are put back afterwards.
#   ./run-accessibility.sh --large-text
#   ./run-accessibility.sh --large-text --dark flows/onboarding-select-topics.yaml
#     --large-text    largest text size (WCAG 1.4.4 Resize text)
#     --dark          dark mode
#     --contrast      Increase Contrast (iOS) / high contrast text (Android)
#     --device <id>   device to use (default: as run-tests.sh)
#
# Screen check reports go to test-output/accessibility/: report.html (open in
# a browser) and accessibility.xml (JUnit). Exits 1 on errors; set
# A11Y_FAIL_ON=warning to fail on warnings too, or none to only report.
# Tests run with settings report to test-output/ as run-tests.sh does.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# Load .env: run-tests.sh needs it for sign-in, and the audit uses the account
# details to hide them in the report
if [ -f "$SCRIPT_DIR/.env" ]; then
  set -a
  source "$SCRIPT_DIR/.env"
  set +a
else
  echo "Error: .env file not found in $SCRIPT_DIR"
  exit 1
fi

# Same lookup as run-tests.sh
MAESTRO_BIN="${MAESTRO_BIN:-$(command -v maestro || true)}"
if [ -z "$MAESTRO_BIN" ] && [ -x "$HOME/.maestro/bin/maestro" ]; then
  MAESTRO_BIN="$HOME/.maestro/bin/maestro"
fi
if [ -z "$MAESTRO_BIN" ] || [ ! -x "$MAESTRO_BIN" ]; then
  echo "Error: Maestro CLI not found or not executable."
  exit 1
fi

LARGE_TEXT=0
DARK=0
CONTRAST=0
DEVICE="${DEVICE_ID:-}"
JOURNEY=""
TESTS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --large-text) LARGE_TEXT=1 ;;
    --dark) DARK=1 ;;
    --contrast) CONTRAST=1 ;;
    --device) DEVICE="$2"; shift ;;
    --device=*) DEVICE="${1#*=}" ;;
    -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *.txt) JOURNEY="$1" ;;
    *) TESTS+=("$1") ;;
  esac
  shift
done
if [ -z "$JOURNEY" ] && [ ${#TESTS[@]} -eq 0 ]; then
  JOURNEY="accessibility/journeys/onboarding.txt"
fi

# Pick a device the same way as run-tests.sh (iPhone 18 Pro simulator unless
# DEVICE_ID / DEVICE_NAME / --device say otherwise), else the first Android
# device. The settings and screenshots below need to know which one.
if [ -z "$DEVICE" ] && command -v xcrun >/dev/null; then
  DEVICE_NAME="${DEVICE_NAME:-iPhone 18 Pro}"
  DEVICE=$(xcrun simctl list devices available | grep -F "    $DEVICE_NAME (" | grep -oE '[0-9A-F]{8}-([0-9A-F]{4}-){3}[0-9A-F]{12}' | head -1 || true)
  if [ -n "$DEVICE" ]; then
    xcrun simctl boot "$DEVICE" 2>/dev/null || true
    xcrun simctl bootstatus "$DEVICE" -b >/dev/null
  fi
fi
if [ -z "$DEVICE" ] && command -v adb >/dev/null; then
  DEVICE=$(adb devices | awk 'NR > 1 && $2 == "device" { print $1; exit }')
fi
if [ -z "$DEVICE" ]; then
  echo "Error: no device found. Start a simulator/emulator or pass --device"
  exit 1
fi
if command -v xcrun >/dev/null && xcrun simctl list devices | grep -qF "$DEVICE"; then
  PLATFORM=ios
else
  PLATFORM=android
fi
echo "Using device: $DEVICE ($PLATFORM)"

# --- Accessibility settings -------------------------------------------------
# Each change records the command that undoes it; they all run on exit, so the
# device is put back even if a test fails or the run is stopped.
RESTORE=()
SETTINGS=()
restore_settings() {
  local cmd
  for cmd in ${RESTORE[@]+"${RESTORE[@]}"}; do
    eval "$cmd" >/dev/null 2>&1 || true
  done
}
trap restore_settings EXIT

# <option> <value>: xcrun simctl ui setting (appearance, content_size, ...)
ios_ui() {
  local old
  old=$(xcrun simctl ui "$DEVICE" "$1")
  RESTORE+=("xcrun simctl ui '$DEVICE' $1 '$old'")
  xcrun simctl ui "$DEVICE" "$1" "$2"
}

# <namespace> <key> <value>: adb shell settings
adb_setting() {
  local old
  old=$(adb -s "$DEVICE" shell settings get "$1" "$2" | tr -d '\r')
  if [ "$old" = "null" ]; then
    RESTORE+=("adb -s '$DEVICE' shell settings delete $1 $2")
  else
    RESTORE+=("adb -s '$DEVICE' shell settings put $1 $2 '$old'")
  fi
  adb -s "$DEVICE" shell settings put "$1" "$2" "$3"
}

# yes | no: Android dark mode
adb_night() {
  local old
  old=$(adb -s "$DEVICE" shell cmd uimode night | tr -d '\r' | awk '{ print $NF }')
  RESTORE+=("adb -s '$DEVICE' shell cmd uimode night '$old'")
  adb -s "$DEVICE" shell cmd uimode night "$1" >/dev/null
}

if [ "$LARGE_TEXT" = 1 ]; then
  SETTINGS+=("Largest text size")
  if [ "$PLATFORM" = ios ]; then ios_ui content_size accessibility-extra-extra-extra-large
  else adb_setting system font_scale 2.0; fi
fi
if [ "$DARK" = 1 ]; then
  SETTINGS+=("Dark mode")
  if [ "$PLATFORM" = ios ]; then ios_ui appearance dark
  else adb_night yes; fi
fi
if [ "$CONTRAST" = 1 ]; then
  SETTINGS+=("Increased contrast")
  if [ "$PLATFORM" = ios ]; then ios_ui increase_contrast enabled
  else adb_setting secure high_text_contrast_enabled 1; fi
fi
SETTINGS_TEXT="Default settings"
if [ ${#SETTINGS[@]} -gt 0 ]; then
  SETTINGS_TEXT=$(IFS=,; echo "${SETTINGS[*]}" | sed 's/,/, /g')
fi
echo "Accessibility settings: $SETTINGS_TEXT"

# --- Existing tests with the settings on ------------------------------------
if [ ${#TESTS[@]} -gt 0 ]; then
  set +e
  "$SCRIPT_DIR/run-tests.sh" --device "$DEVICE" "${TESTS[@]}"
  STATUS=$?
  set -e
  exit "$STATUS"
fi

# --- Screen checks along a journey ------------------------------------------
if [ ! -f "$JOURNEY" ]; then
  echo "Error: journey file not found: $JOURNEY"
  exit 1
fi

OUT="$SCRIPT_DIR/test-output/accessibility"
rm -rf "$OUT"
mkdir -p "$OUT/screens"
: > "$OUT/screens.tsv"

# Android positions are in pixels; WCAG sizes are in CSS pixels, which match
# iOS points and Android dp, so tell the audit how to convert
SCALE=1
if [ "$PLATFORM" = android ]; then
  DENSITY=$(adb -s "$DEVICE" shell wm density | tr -d '\r' | awk '{ print $NF }' | tail -1)
  SCALE=$(awk -v d="$DENSITY" 'BEGIN { print 160 / d }')
fi

# <number> <screen name> <flow>: save the accessibility tree and screenshot.
# A flow can end while the next screen is still loading (e.g. the topics list
# on Android), so wait for it to settle (A11Y_SETTLE seconds), and take the
# screenshot after the tree so it shows at least what was checked.
capture() {
  local dir="$OUT/screens/$1"
  mkdir -p "$dir"
  sleep "${A11Y_SETTLE:-3}"
  "$MAESTRO_BIN" --device "$DEVICE" hierarchy > "$dir/hierarchy.json" 2> "$dir/hierarchy.log" || true
  if [ "$PLATFORM" = ios ]; then
    xcrun simctl io "$DEVICE" screenshot "$dir/screen.png" >/dev/null 2>&1 || true
  else
    adb -s "$DEVICE" exec-out screencap -p > "$dir/screen.png" 2>/dev/null || true
  fi
  printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$OUT/screens.tsv"
}

# Read the journey first: Maestro reads from stdin, so it can't share it
STEPS=()
while IFS= read -r line || [ -n "$line" ]; do
  line="${line%%#*}"
  [ -n "${line//[[:space:]]/}" ] && STEPS+=("$line")
done < "$JOURNEY"

FAILED_STEP=""
n=0
for line in "${STEPS[@]}"; do
  flow=$(echo "${line%%|*}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
  name=$(echo "${line#*|}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
  n=$((n + 1))
  num=$(printf '%02d' "$n")
  echo ""
  echo "=== $num $name ($flow)"
  if ! "$SCRIPT_DIR/run-tests.sh" --device "$DEVICE" --format NOOP \
      --debug-output "$OUT/steps/$num" --flatten-debug-output "$flow"; then
    FAILED_STEP="$flow"
    capture "$num" "$name (step failed)" "$flow"
    break
  fi
  capture "$num" "$name" "$flow"
done

set +e
python3 "$SCRIPT_DIR/scripts/a11y-audit.py" "$OUT" \
  --platform "$PLATFORM" --scale "$SCALE" --settings "$SETTINGS_TEXT" \
  --journey "$JOURNEY" --flows "$SCRIPT_DIR/flows" \
  ${FAILED_STEP:+--failed-step "$FAILED_STEP"}
STATUS=$?
set -e
echo ""
echo "Report: test-output/accessibility/report.html"
exit "$STATUS"