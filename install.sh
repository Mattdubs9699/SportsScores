#!/usr/bin/env bash
set -euo pipefail

PLUGIN_ID="com_mattdubs9699_SportsScores"
LEGACY_PLUGIN_ID="com_mattw_MLBScores"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_DATA="$HOME/.var/app/com.core447.StreamController/data"
STATIC_SETTINGS="$HOME/.var/app/com.core447.StreamController/static/settings.json"
DATA_PATH="$DEFAULT_DATA"

if [[ -f "$STATIC_SETTINGS" ]] && command -v python3 >/dev/null 2>&1; then
  CUSTOM_DATA="$(python3 - "$STATIC_SETTINGS" <<'PY2'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        print(json.load(f).get("data-path", ""))
except Exception:
    print("")
PY2
)"
  if [[ -n "$CUSTOM_DATA" ]]; then
    DATA_PATH="$CUSTOM_DATA"
  fi
fi

DEST="$DATA_PATH/plugins/$PLUGIN_ID"
mkdir -p "$DATA_PATH/plugins"
rm -rf "$DEST"
mkdir -p "$DEST"

# Copy the Store-compatible runtime layout. Documentation/release helper files are harmless,
# but only the files below are needed by StreamController at runtime.
cp -a "$SOURCE_DIR/main.py" "$SOURCE_DIR/manifest.json" "$SOURCE_DIR/attribution.json" "$SOURCE_DIR/actions.json" "$DEST/"
cp -a "$SOURCE_DIR/plugin" "$DEST/plugin"
cp -a "$SOURCE_DIR/assets" "$DEST/assets"
cp -a "$SOURCE_DIR/store" "$DEST/store"
for file in LICENSE AUTHORS VERSION README.md; do
  [[ -f "$SOURCE_DIR/$file" ]] && cp -a "$SOURCE_DIR/$file" "$DEST/$file"
done

find "$DEST" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$DEST" -type f -name '*.pyc' -delete

LEGACY_DEST="$DATA_PATH/plugins/$LEGACY_PLUGIN_ID"
if [[ "$LEGACY_DEST" != "$DEST" && -d "$LEGACY_DEST" ]]; then
  rm -rf "$LEGACY_DEST"
  echo "Removed pre-publication legacy plugin directory: $LEGACY_DEST"
fi

echo "Installed Sports Scores to: $DEST"
echo "Restart StreamController, then add: Sports Scores -> Live Sports Score"
