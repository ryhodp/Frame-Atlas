#!/bin/bash
# Builds the "Frame Atlas" app icon on this Mac's Desktop. Opening it runs the
# launcher in Google Drive with no Terminal window. Run once per Mac.
#   bash local/make_mac_app.sh [where-to-put-it]
set -euo pipefail
APP="${1:-$HOME/Desktop}/Frame Atlas.app"
LAUNCHER="$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/"My Drive/Frame Atlas/App" | head -1)/frameatlas_launcher.py"
PY="$HOME/FrameAtlas/venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3.12)"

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
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
cat > "$APP/Contents/MacOS/run" <<RUN
#!/bin/bash
nohup "$PY" "$LAUNCHER" --app >/dev/null 2>&1 &
RUN
chmod +x "$APP/Contents/MacOS/run"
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
