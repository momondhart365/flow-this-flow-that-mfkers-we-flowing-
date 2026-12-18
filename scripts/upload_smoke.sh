#!/usr/bin/env bash
# Offline flow-upload smoke: doctor + dry-run on a generated sample (no tokens, no network).
set -euo pipefail

cd "$(dirname "$0")/.."
OUT_DIR="${1:-out/uploader}"
WORK="$OUT_DIR/sample"
mkdir -p "$WORK"

if [ ! -f "$WORK/sample.mp4" ]; then
  ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "testsrc2=size=1280x720:rate=24:duration=12" \
    -f lavfi -i "sine=frequency=330:sample_rate=48000:duration=12" \
    -c:v libx264 -preset ultrafast -crf 23 -pix_fmt yuv420p -c:a aac -b:a 128k -shortest "$WORK/sample.mp4"
fi

export FLOW_UPLOAD_TOKENS_DIR="$PWD/$WORK/tokens"
export FLOW_UPLOAD_STATE_DB="$PWD/$WORK/state/queue.sqlite"

flow-upload doctor | tee "$OUT_DIR/doctor.txt"

flow-upload upload --video "$WORK/sample.mp4" --platforms all --dry-run --out-dir "$WORK/work" \
  > "$OUT_DIR/dry-run.json"
jq '{dry_run, validation, rendition, entries: [.entries[] | {platform, part, part_count, title, privacy, validation, rendition_mode, parts: (.parts | length)}]}' \
  "$OUT_DIR/dry-run.json"

flow-upload metadata --video "$WORK/sample.mp4" --platforms all --out "$OUT_DIR/metadata.json" > /dev/null
flow-upload thumbnail --video "$WORK/sample.mp4" --out-dir "$OUT_DIR/thumbnails" > "$OUT_DIR/thumbnail.json"

echo "OK -> $OUT_DIR/dry-run.json"
