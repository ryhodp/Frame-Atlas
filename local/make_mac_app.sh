#!/bin/bash
# Builds the "Frame Atlas" app icon on this Mac's Desktop. Opening it runs the
# launcher in Google Drive; Frame Atlas opens in its own window. Run once per Mac.
#   bash local/make_mac_app.sh [where-to-put-it]
set -euo pipefail
APP="${1:-$HOME/Desktop}/Frame Atlas.app"
LAUNCHER="$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/"My Drive/Frame Atlas/App" | head -1)/frameatlas_launcher.py"
PY="$HOME/FrameAtlas/venv/bin/python"
BREW_PY="$(command -v python3.12)"
if [ ! -x "$PY" ]; then "$BREW_PY" -m venv "$HOME/FrameAtlas/venv"; fi
"$PY" -m pip install -q -r "$(dirname "$LAUNCHER")/backend/requirements.txt" -r "$(dirname "$LAUNCHER")/requirements-local.txt"

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Frame Atlas</string>
  <key>CFBundleIdentifier</key><string>local.frameatlas.launcher</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>run</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
# A tiny real program (not a script), so the Dock, menu bar and Cmd+Tab all say
# "Frame Atlas" with its icon instead of "Python".
BUILD="$(mktemp -d)"
cat > "$BUILD/run.c" <<C
#include <Python.h>
int main(void) {
    char *args[] = {"$PY", "$LAUNCHER", "--app", NULL};
    setenv("__PYVENV_LAUNCHER__", args[0], 1);
    return Py_BytesMain(3, args);
}
C
rm -f "$APP/Contents/MacOS/run"
clang "$BUILD/run.c" -o "$APP/Contents/MacOS/run" $("$BREW_PY"-config --includes) $("$BREW_PY"-config --embed --ldflags)
rm -rf "$BUILD"
"$PY" - "$APP/Contents/Resources/icon.icns" <<'ICON'
import sys
from PIL import Image, ImageDraw
im = Image.new('RGBA', (1024, 1024), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
gold = (217, 164, 65, 255)
d.rounded_rectangle((100, 100, 924, 924), radius=185, fill=(20, 20, 22, 255))
d.rounded_rectangle((260, 260, 764, 764), radius=70, outline=gold, width=34)
for box in ((420, 380, 480, 650), (420, 380, 620, 440), (420, 490, 580, 550)):
    d.rectangle(box, fill=gold)
im.save(sys.argv[1])
ICON
touch "$APP"
echo "Made: $APP"
