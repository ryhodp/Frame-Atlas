#!/bin/bash
# Copies the current Frame Atlas code into Google Drive's  Frame Atlas/App  folder,
# which is what BOTH computers run. Run this after changing the code:
#   bash local/publish_app.sh            (builds the web interface first)
#   bash local/publish_app.sh <dest>     (copy somewhere else, e.g. for testing)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:-$(ls -d "$HOME"/Library/CloudStorage/GoogleDrive-*/"My Drive/Frame Atlas" | head -1)/App}"

(cd "$REPO/frontend" && npm run build >/dev/null)
rm -rf "$REPO/backend/static" && cp -R "$REPO/frontend/dist" "$REPO/backend/static"

mkdir -p "$DEST"
rsync -a --delete --exclude '__pycache__' --exclude '*.db' --exclude '*.db-journal' \
  "$REPO/backend/" "$DEST/backend/"
cp "$REPO/local/frameatlas_launcher.py" "$REPO/local/Start Frame Atlas (Windows).bat" \
   "$REPO/local/README - Frame Atlas on this computer.txt" \
   "$REPO/local/requirements-local.txt" "$DEST/"
echo "Published $(git -C "$REPO" rev-parse --short HEAD) to: $DEST"
