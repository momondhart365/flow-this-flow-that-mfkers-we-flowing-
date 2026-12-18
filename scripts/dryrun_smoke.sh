#!/usr/bin/env bash
# Full dry-run smoke: 300 s sample story -> synthetic MP4 + evidence artifacts.
# No browser, no credentials, no network (Piper voice must already be cached or
# will be downloaded once into $FLOW_STORY_VOICES_DIR).
set -euo pipefail

cd "$(dirname "$0")/.."
OUT_DIR="${1:-out}"
mkdir -p "$OUT_DIR"

flow-story doctor | tee "$OUT_DIR/doctor.txt"

flow-story plan --story samples/story.txt --out "$OUT_DIR/scenes.json" --target-seconds 300 \
  | tee "$OUT_DIR/plan-summary.json"

time flow-story run --story samples/story.txt --dry-run --out "$OUT_DIR/final.mp4" \
  --workdir "$OUT_DIR/work" > "$OUT_DIR/run.log" 2>&1
cp "$OUT_DIR/work/report.json" "$OUT_DIR/report.json"
cat "$OUT_DIR/report.json"

ffprobe -v error -show_format -show_streams "$OUT_DIR/final.mp4" > "$OUT_DIR/ffprobe.txt"
ffmpeg -hide_banner -nostats -i "$OUT_DIR/final.mp4" -map 0:a:0 -af volumedetect -f null - 2> "$OUT_DIR/volumedetect-final.txt"
ffmpeg -hide_banner -nostats -i "$OUT_DIR/work/narration.wav" -af volumedetect -f null - 2> "$OUT_DIR/volumedetect-narration.txt"
sha256sum "$OUT_DIR/final.mp4" | tee "$OUT_DIR/sha256.txt"
echo "OK -> $OUT_DIR/final.mp4"
