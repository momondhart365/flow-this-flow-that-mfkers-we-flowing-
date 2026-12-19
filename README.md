# flow-story

One story prompt → scene plan → **Google Flow** clips (Veo 3.1 Lite / Omni Flash) generated from a pool of rotating Google accounts spending their daily free credits → TTS narration → subtitles → music ducking → **one narrated, music-backed, subtitled MP4**.

Runs on your own Linux server, with your own accounts and your own Google session. No credentials, sessions or accounts file ever live in this repository.

The same repository also ships **`flow-upload`** — a companion CLI (package `flow_upload`) that publishes a finished MP4 to **YouTube Shorts, Facebook Reels, TikTok and Instagram Reels** through the official APIs, with short-form preparation (9:16 rendition + scene-boundary splitting), auto metadata + thumbnails, scheduled/resumable local queue, and a headless (copy-paste redirect URL) OAuth flow. See [`docs/uploader.md`](docs/uploader.md).

> ⚠️ **Read this first — ToS / account risk.** Google Flow has no public API. This tool drives Flow through the OSS CLI [`gflow-cli`](https://github.com/ffroliva/gflow-cli) using your logged-in browser profiles. Rotating ~20 accounts to get around a per-account free-credit limit is very likely against Google Flow's terms of service and can get those accounts suspended. You accept that risk. There is no captcha/bot-detection bypass and no automated account creation here — the driver stops and reports when Flow shows a captcha, block, ban or login wall. Keep concurrency low (default 3), use accounts you can afford to lose, and consider a paid tier if you need reliable volume.

---

## What it does

```
story.txt ──planner──▶ scenes.json ──generate──▶ clips/*.mp4 ──┐
   (deterministic split or optional LLM)    (account pool,     │
                                             live balance,     ▼
                                             peak-hour guard)  assemble (ffmpeg)
                                                               ├─ narration (Piper offline | ElevenLabs)
                                                               ├─ subtitles (SRT/VTT, burned or soft)
                                                               ├─ music bed with sidechain ducking
                                                               └─ out/final.mp4  (H.264 + AAC)
```

| Module | Role |
|---|---|
| `flow_story/planner.py` | Deterministic story → sequential scenes (`id, index, text, prompt, target_seconds, continuity_ref, prev_scene_tail`); optional OpenAI-compatible / Ollama planner (off by default, falls back to deterministic on any error). Reproducible byte-for-byte. |
| `flow_story/pool.py` | SQLite account pool: live credit balance, rolling-24 h reset anchor, cooldown/backoff, statuses (`active/exhausted/cooldown/login_required/banned`), 14:00–17:00 UTC peak-hour guard for non-subscribers, round-robin scheduling. |
| `flow_story/driver/gflow_cli.py` | **Live driver**: wraps `gflow-cli` (`gflow credits user --json`, `gflow video t2v … --profile <name> --json`, `gflow auth login --profile <name>`). Error taxonomy from exit codes + messages. |
| `flow_story/driver/mock.py` | **MockDriver**: offline, no browser, no network; still enforces live balance/cost rules and renders real H.264/AAC clips with ffmpeg. Used by every test and by `--dry-run`. |
| `flow_story/generator.py` | Scenes × pool orchestrator: resumable `job.json`, retries, per-account spend accounting, `manifest.json` (path, sha256, duration, account), stops cleanly when credits run out. |
| `flow_story/tts.py` | Narration: **ElevenLabs** when `ELEVENLABS_API_KEY` is set, otherwise offline **Piper**. Cache by `sha256(engine|voice|text)`. |
| `flow_story/subs.py` | Subtitles: **faster-whisper** word timestamps (optional extra) or deterministic proportional alignment; ASR timing + original story text; SRT + VTT; monotonic-cue validation. |
| `flow_story/assemble.py` | ffmpeg: normalise clips (1280×720, 24 fps, clip audio muted by default), concat, narration track, looped music with sidechain ducking, subtitles burned (default) or soft-muxed, H.264 + AAC. |
| `flow_story/music.py` | CC0 ambient pad synthesised with ffmpeg on first run into `<workdir>/music/` (no media files in the repo) or your own `--music FILE`. |
| `flow_story/doctor.py` | `flow-story doctor`: python / ffmpeg / ffprobe / piper versions, optional tools, key presence (never printed). |

**Credit accounting is live on both sides.** The balance is read before a generation and re-read after it (`GFlowCliDriver._credits_after_generation`); if the post-read fails the pool falls back to `pre_balance - cost` rather than recording a stale pre-spend number.

**Credit balance is never hardcoded.** `credits_per_clip` in the config is only the *cost* of one clip. Before every generation the driver reads the balance shown by the Flow UI (`gflow credits user --json`, which reads the number in Flow's account menu) and the account is skipped when the live balance is below the cost.

---

## Requirements

- Linux, Python **≥ 3.11**, `ffmpeg` + `ffprobe` on `PATH` (**with `libx264`, `aac`, `libass`/`subtitles` filter** — the Debian/Ubuntu `ffmpeg` package has all of them), fonts for burned subtitles (e.g. `fonts-dejavu-core`).
- For live generation: `gflow-cli==0.119.0` (extra `[live]`) and a browser for the headed login bootstrap (or `Xvfb`). `gflow-cli` uses the Google session in a per-profile browser profile on **your** server.
- Optional: `faster-whisper` (extra `[whisper]`) for word-level subtitle timing; `ELEVENLABS_API_KEY` for ElevenLabs narration.

```bash
# Debian/Ubuntu
sudo apt-get install -y python3 python3-venv ffmpeg fonts-dejavu-core git

git clone <your-repo-url> flow-story && cd flow-story
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[live,whisper]'      # or: pip install -e .   (offline/mock use only)
flow-story doctor
```

`doctor` exits 0 when python, ffmpeg/ffprobe and Piper are present and prints their versions, plus the status of optional tools and whether `ELEVENLABS_API_KEY` is set (reported optional — unset means Piper is used).

---

## Quick start (no credentials, no network)

```bash
# full pipeline with MockDriver + offline Piper -> synthetic 300 s MP4
flow-story run --story samples/story.txt --dry-run --out out/final.mp4
ffprobe -v error -show_entries format=duration -show_entries stream=codec_name -of default=nw=1 out/final.mp4
```

`--dry-run` uses 20 in-memory mock accounts (seed balance 50 credits each, treated as subscribers so the run is deterministic at any UTC hour), the `MockDriver` (ffmpeg-synthesised clips, no browser), and Piper narration even if `ELEVENLABS_API_KEY` is set. **No network call is made.**

Step by step:

```bash
flow-story plan --story samples/story.txt --out scenes.json --target-seconds 300
flow-story generate --plan scenes.json --workdir work --dry-run     # copies scenes.json into work/
flow-story assemble --workdir work --out out/final.mp4 --dry-run    # reads work/scenes.json
```

`generate --plan FILE` copies the plan into `<workdir>/scenes.json`, so a following
`assemble --workdir work` (which defaults to `<workdir>/scenes.json`) always finds it.
Progress/diagnostic logs from `generate`, `assemble` and `run` go to **stderr**; **stdout
carries only the JSON result**, so `flow-story generate … | jq .status` works unmodified.
`login --dry-run --account a1` is a real no-op (prints a mock-session note to stderr and
exits 0; no browser, no accounts file needed).

Useful flags: `--model veo-3.1-lite|omni-flash-1.2`, `--resolution 720p|360p`, `--scene-seconds`, `--target-seconds`, `--config config.yaml`, `--align-mode auto|whisper|proportional`, `--music FILE`, `--voice en_US-lessac-medium`.

`out/` (or your `--workdir`) holds: `scenes.json`, `clips/`, `tts/`, `mock/`, `norm/`, `narr/`, `subtitles.srt`, `subtitles.vtt`, `narration.wav`, `job.json`, `manifest.json`, `pool.sqlite`, `report.json`.

---

## Live setup (on your server — AC8 checklist)

Nothing here is done on CI or a worker VM: credentials never leave your server.

1. **Install the live extra and the browser**
   ```bash
   pip install -e '.[live]'
   playwright install --with-deps chromium          # gflow-cli drives Chromium
   ```
2. **Create `accounts.yaml`** (gitignored) from `accounts.example.yaml`: aliases, email, `subscriber: false/true`, `enabled`. **Never put passwords in it** — the loader refuses a file containing `password`/`secret` keys.
3. **Headed login bootstrap per account** (one time, manual sign-in, no 2FA accounts):
   ```bash
   # headless server: run a virtual display first
   Xvfb :99 -screen 0 1920x1080x24 &
   export DISPLAY=:99
   flow-story login --account a1        # opens Flow's login in a browser; sign in manually
   ```
   `gflow-cli` stores the session / `storage_state` in its own profile directory **outside this repo** (`~/.gflow-cli` / platformdirs). Reuse the same account alias in `accounts.yaml` and `--profile`.
   - If Google refuses the automated browser: try `gflow auth login --profile a1 --browser chrome` (system Chrome), or `gflow auth open --profile a1`, or log in once in a normal browser profile that `gflow-cli` can read (`gflow auth status --profile a1` to check).
4. **Check the live balance**
   ```bash
   flow-story status --accounts accounts.yaml --workdir work --refresh
   ```
   Each account shows the balance read from the Flow UI (fresh free accounts: whatever Flow displays — do not assume a number), plus status/cooldown/reset anchor.
5. **Generate one scene**
   ```bash
   flow-story plan --story samples/story.txt --out work/scenes.json --target-seconds 16
   flow-story generate --plan work/scenes.json --workdir work --accounts accounts.yaml --scenes 1
   ffprobe work/clips/scene_001.mp4
   ```
   `--scenes 1` limits the run to scene 1 (1-based index or scene id; `--scenes 1,3` also works). If the account's session is missing the status becomes `login_required` and the pool moves to the next account; if credits are below cost it becomes `exhausted` and waits for the rolling reset.
6. **Full run**
   ```bash
   flow-story run --story samples/story.txt --out out/final.mp4 --accounts accounts.yaml
   ```
   With all accounts exhausted the run exits **3** and prints `resume_at`; run the same command again after that time (the job resumes from `job.json`, finished scenes are not regenerated).
7. **Before you push**: `gitleaks detect --source . --no-banner` must be clean and `git status` must show no `accounts.yaml`, `.env`, `storage_state*.json`, `state/`, media files.

### Live smoke checklist (AC8 — user-side, **not verified on the build VM**)

| # | Step | Expected |
|---|---|---|
| 1 | `flow-story doctor` on your server | exit 0; python/ffmpeg/piper versions; `gflow-cli: … OK`; `ELEVENLABS_API_KEY: not set (optional)` |
| 2 | `export DISPLAY=:99` (Xvfb) + `flow-story login --account a1` | browser opens Flow login; after manual sign-in, `gflow auth status --profile a1` shows the account |
| 3 | `flow-story status --accounts accounts.yaml --workdir work --refresh` | each account's balance equals the number shown in Flow's account menu |
| 4 | `flow-story generate --plan work/scenes.json --workdir work --accounts accounts.yaml --scenes 1` | clip downloaded to `work/clips/scene_001.mp4`, ffprobe shows a playable video, balance decreased by the clip cost |
| 5 | Run again with an exhausted account | account marked `exhausted`, not used again before `reset_anchor_at + 24 h` |
| 6 | `flow-story run … --dry-run` on a fresh clone of the published repo | exit 0, H.264+AAC MP4 |

---

## Configuration

`config.example.yaml` documents every key; CLI flags override it. Defaults:

| Key | Default | Notes |
|---|---|---|
| `model` | `veo-3.1-lite` | or `omni-flash-1.2` |
| `resolution` | `720p` | `360p` allowed for Omni |
| `scene_seconds` | `8` | 4/6/8 for Veo 3.1 Lite; 3–15 for Omni Flash 1.2 (gflow-cli limits: 4–10 on `omni-1.2-flash`) |
| `credits_per_clip` | `10` | Veo 3.1 Lite 720p 8 s = 10 credits. Cost only — never a balance |
| `target_seconds` | `300` | scene count = round(target / scene_seconds); planned = count × scene_seconds |
| `concurrency` | `3` | simultaneous generations across accounts |
| `peak_guard` / `peak_hours_utc` | `true` / `[14, 17]` | non-subscriber accounts are skipped 14:00–17:00 UTC |
| `narration_language` | `auto` | same language as the story (Piper voice is chosen by the `voice` name) |
| `voice` | `en_US-lessac-medium` | Piper voice; downloaded on demand to `~/.cache/flow-story/voices` or `$FLOW_STORY_VOICES_DIR` |
| `music_volume` / `narration_volume` / `clip_volume` | `0.25` / `1.0` / `0.0` | clip audio muted at 0 |
| `burn_subtitles` | `true` | `false` → soft-muxed `mov_text` track |
| `align_mode` | `auto` | `whisper` if faster-whisper is installed, else `proportional` |
| `llm.enabled` | `false` | optional OpenAI-compatible `/chat/completions` planner (`base_url`, `model`, `api_key_env`) |

### Timeline rule

Each scene occupies `max(clip_duration, narration_duration)` seconds. A clip shorter than its narration is held on its last frame (`tpad` clone) so the narration always finishes before the next scene; the final duration is the sum of those slots. For the bundled 300 s sample the planner emits 38 scenes × 8 s = 304 s of clips while Piper narration totals ≈ 215 s; two scenes (scene_034 ≈ 10.8 s, scene_037 ≈ 10.2 s) carry more narration than the 8 s slot, so the final dry-run MP4 is **≈ 309 s**, not 304 s (narration length depends on the voice, so treat 309 s as approximate).

---

## Capacity math (why ~20 accounts)

Flow's help page ([Manage your Google Flow credits](https://support.google.com/labs/answer/16526234)) says a free account gets **50 credits/day** (refreshed on the first generation, rolling 24 h, no rollover) and non-subscribers may not be able to generate video **14:00–17:00 UTC**. `flow-story` reads the real balance at runtime instead of assuming any number. Treat these figures as an estimate, not a guarantee (`unverified` against a live account in this repo's tests):

| Model / resolution | Cost per clip | Clips per 50 cr/day | Clips for 20 accounts | Video per day |
|---|---|---|---|---|
| Veo 3.1 Lite 720p 8 s | 10 cr | 5 | 100 | 800 s ≈ 13.3 min |
| Omni Flash 1.2 720p 10 s | 30 cr (3 cr/s) | 1 | 33 | ≈ 330 s ≈ 5.5 min |
| Omni Flash 1.2 360p 10 s | 10 cr (1 cr/s) | 5 | 100 | 1000 s ≈ 16.7 min |

A 300 s story with Veo 3.1 Lite is 38 clips = 380 credits ≈ 8 accounts' daily allowance. Scale the number of accounts to your length; the pool simply pauses (exit 3) when everyone is exhausted and resumes after the reset.

---

## CLI reference

```
flow-story doctor      [--config F] [--model M ...]
flow-story plan        --story FILE [--out scenes.json] [--target-seconds N] [--scene-seconds N] [--llm]
flow-story login       --account NAME [--accounts accounts.yaml]            # live only, headed browser; --dry-run = no-op
flow-story status      [--accounts FILE] [--workdir DIR] [--refresh] [--dry-run]
flow-story generate    [--plan scenes.json] [--scenes all|1|1,3] [--accounts F] [--workdir DIR] [--dry-run]
flow-story assemble    [--scenes scenes.json] [--workdir DIR] --out out/final.mp4 [--music F] [--dry-run]
flow-story run         --story FILE [--out out/final.mp4] [--workdir DIR] [--dry-run] [--resume]
```

Exit codes: `0` ok · `1` error/assembly failure · `2` config or schema error · `3` paused waiting for credits/reset (`resume_at` printed).

Model aliases passed to gflow-cli: `veo-3.1-lite` → `veo-lite`, `omni-flash-1.2` → `omni-1.2-flash`.

---

## Publishing to YouTube Shorts, Facebook Reels, TikTok & Instagram Reels (`flow-upload`)

`flow-upload` takes a finished MP4 (typically `out/final.mp4`, or any video) and publishes it
via the four **official** APIs. Full guide, per-platform prerequisites and live-smoke checklist:
**[`docs/uploader.md`](docs/uploader.md)**. Example config: [`uploader.example.yaml`](uploader.example.yaml).

```bash
flow-upload doctor                                      # ffmpeg/ffprobe versions + per-platform token status (no secrets)
flow-upload upload --video out/final.mp4 --platforms all --dry-run | jq '.entries[] | {platform, title, privacy, validation}'
flow-upload auth youtube                                # browser; add --manual on a headless server (copy-paste redirect URL)
flow-upload upload --video out/final.mp4 --platforms youtube --now            # publish now (private by default)
flow-upload schedule --video out/final.mp4 --platforms all --at 2026-12-20T18:00:00Z
flow-upload run-queue --once                            # run from cron/systemd timer every minute
flow-upload queue list                                  # cancel ID / retry ID
```

What it does for you:

- **Short-form preparation (`shortform.mode=auto`)** — a compliant vertical clip is passed
  through as a stream copy; a horizontal/long one (e.g. the generator's 1280×720 ~300 s output)
  becomes a **1080×1920** rendition (center-crop by default, `--vertical pad-blur` fallback) split
  into the fewest parts per platform (YouTube ≤180 s, Facebook ≤90 s, Instagram ≤900 s,
  TikTok ≤600 s), cutting on scene boundaries from `manifest.json` / `scenes.json` when present.
  `--longform` opts out (refused for Facebook >90 s).
- **Metadata** — deterministic title/description/tags/hashtags from `scenes.json` / `story.txt`
  / filename, truncated per platform (YouTube title ≤100 chars & description ≤5,000 UTF-8 bytes,
  IG caption ≤2,200 chars & ≤30 hashtags, TikTok title ≤2,200 UTF-16 units); optional LLM
  refinement off by default. AI-disclosure flags on by default (`containsSyntheticMedia`,
  `is_aigc`), configurable.
- **Thumbnails** — a frame at `min(2 s, 10 %)` → `1280×720` (YouTube) + `1080×1920` cover (IG);
  `--thumbnail FILE` for your own.
- **Auth** — OAuth 2.0 (PKCE for Google/TikTok; Facebook Login → long-lived user token → Page
  token for Facebook + Instagram). Works on a **headless server**: with no browser available (or
  `--manual`) the CLI prints the auth URL, you approve anywhere and paste the full redirect URL
  back. Tokens: `~/.config/flow-upload/tokens`, dir 0700 / files 0600, gitignored.
- **Queue** — local SQLite (`~/.local/state/flow-upload/queue.sqlite`): idempotent scheduling,
  `run-queue --once` for cron/systemd, resume-by-poll (never re-init when a remote id exists),
  exponential backoff retries, `needs_auth` state, 429/`Retry-After`, quota/policy errors fail fast.
- **Quota table (as of Dec 2026, in `flow_upload/limits.py`)** — YouTube: `videos.insert` = 1
  call from its own **100/day** bucket, `thumbnails.set` = **50 units** of the shared 10,000/day
  pool (the old ~1,600-unit figure is kept as a historical note); Facebook ≈30 posts/24 h;
  Instagram 50/24 h (read `content_publishing_limit`); TikTok 6 req/min, ~15 posts/24 h,
  **unaudited apps: `SELF_ONLY` only** (the tool maps that error to `policy_blocked` with
  remediation; public posting needs the Content Posting API audit).

Exit codes: `0` ok · `1` validation/media/upload failure · `2` configuration error. stdout is
JSON only; logs go to stderr. Working files: `upload-out/<stem>/` (`prepared/`, `thumbnails/`).
Live API behaviour is **unverified on the build VM** (offline fakes + mocked HTTP only); run the
checklist in `docs/uploader.md` §12 on your own server.

---

## Tests

```bash
pip install -e '.[dev]'
pytest -q                    # flow-story + flow_upload suites (unit + small ffmpeg integration, ~4 min)
PYTHONPATH=tests pytest -p netguard_plugin -o addopts="" -q   # same suite with all outbound sockets blocked (loopback allowed)
scripts/dryrun_smoke.sh      # full 300 s flow-story dry-run + ffprobe/volumedetect + sample artifacts
scripts/upload_smoke.sh      # offline flow-upload dry-run (no tokens, no network) + evidence artifacts
```

Covered: planner (schema, continuity, byte-for-byte determinism, LLM adapter with mocked HTTP + fallback), account pool/scheduler with a fake clock (20 accounts × oversized scene list → no budget overrun, cooldown, 14–17 UTC guard, reset-time resume, round-robin), generator (resume, retries, auth/credits/content-block handling), driver (gflow-cli wrapper against a stub `gflow` binary; error classification), ElevenLabs adapter with mocked HTTP, Piper offline synthesis, subtitle alignment + validation, ffmpeg assembly (burned and soft subtitles, ducked music, held last frame, volumedetect). **flow_upload** (`tests/uploader/`): limits/quota table, deterministic metadata + limits + LLM adapter, prepare (vertical crop/pad-blur, scene-boundary split, passthrough stream copy, `--longform` refusal), thumbnails, token store perms/expiry, OAuth flows incl. the headless copy-paste redirect-URL flow and loopback listener, all four adapters against a fake HTTP gateway (exact method/URL/params/headers + error mapping), queue idempotency/backoff/resume-by-poll, CLI (doctor, dry-run with sockets blocked, schedule/queue/run-queue, auth status), and a hostname-leak check.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `gflow CLI not found` | `pip install -e '.[live]'` and make sure the venv is active |
| `login --account a1` opens nothing | no display → run `Xvfb :99 …` and `export DISPLAY=:99`; or use `--browser chrome` via gflow-cli |
| gflow exit 8/12/14/15 | session missing/expired → account marked `login_required`; run `flow-story login --account <name>` again |
| gflow exit 37 | insufficient credits → account marked `exhausted`, waits for reset |
| gflow exit 40/47 | rate limit / quota → 15 min cooldown |
| gflow exit 23 | Flow UI selectors drifted → `pip install -U gflow-cli`; check gflow-cli issues |
| gflow exit 36 | Flow host migrated → `pip install -U gflow-cli`; the account is parked on a 6 h cooldown, not banned |
| gflow exit 39 | Flow access/entitlement unavailable for this account (not a ban) → 6 h cooldown; check the account's Flow access/subscription |
| gflow exit 11 | Request refused before submit (flag/model combination, e.g. `--resolution` on a model without a resolution row; no credits spent) → the scene is marked failed without retrying; fix the config |
| gflow exit 10 / captcha | account marked `banned` and never reused; solve manually or drop the account |
| "non-subscribers cannot generate 14:00–17:00 UTC" | peak-hour guard defers non-subscriber accounts; mark real subscribers `subscriber: true` or wait |
| subtitles missing / font errors | install `fonts-dejavu-core`; or `--config` with `burn_subtitles: false` (soft subs) |
| Piper voice download fails | pre-download on a networked machine: `python -m piper.download_voices --download-dir ~/.cache/flow-story/voices en_US-lessac-medium`, copy the folder |
| run exits 3 | all accounts exhausted/cooldown/peak → wait until `resume_at`, rerun the same command (resumes from `job.json`) |

---

## Security & privacy

- `.gitignore` excludes `.env*`, `accounts.yaml`, `storage_state*.json`, `state/`, `out/`, `work/`, media, voice models (`.onnx`), SQLite state.
- `gitleaks` pre-commit hook (`.pre-commit-config.yaml`); run `gitleaks detect` before pushing.
- No passwords are read, stored or transmitted by flow-story; the login is interactive through gflow-cli on your machine. `doctor` never prints key values.

## Verified vs unverified

**Verified on the build VM (offline):** tests, plan, dry-run pipeline with MockDriver, Piper narration, whisper + proportional subtitles, ffmpeg assembly (H.264/AAC, burned/soft subtitles, ducking), gitleaks history scan, gflow-cli wrapper against a stub binary, ElevenLabs adapter against mocked HTTP. For `flow-upload`: limits/quota table, prepare (vertical crop/pad-blur, splits, passthrough copy), metadata/thumbnail generation, token store perms, OAuth flows against a fake HTTP gateway (incl. headless copy-paste redirect URL), all four adapters against fake APIs, queue/scheduler, CLI dry-run with sockets blocked. **Unverified:** every live social-API call, review/audit states, real quota counters and AC12 (see `docs/uploader.md` §12).

**Unverified (live Flow UI, no credentials/display on the build VM):** every selector/endpoint/credit display/download path inside Flow; the real balance value; the 14:00–17:00 UTC behaviour; the actual credit costs; gflow-cli behaviour against a real account; the full AC8 checklist above. The gflow-cli JSON shapes and exit codes used by the wrapper were taken from the gflow-cli 0.119.0 source code, not from a live run.

## License

MIT (see `LICENSE`). The generated ambient pad is CC0 (synthesised locally with ffmpeg, no third-party samples). Piper voices and ElevenLabs are subject to their own licences/terms; gflow-cli is a separate OSS project (MIT).
