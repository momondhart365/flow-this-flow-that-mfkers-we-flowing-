# flow-upload — publish finished videos to YouTube Shorts, Facebook Reels, TikTok and Instagram Reels

`flow-upload` is a companion CLI in this repository. It takes a finished MP4 (typically a
`flow-story` output, or any MP4), prepares a short-form rendition, generates metadata and a
thumbnail, and publishes through the **official APIs only** of:

| Platform | What it is | API flow |
|---|---|---|
| YouTube Shorts | `videos.insert` (resumable) + `thumbnails.set` | YouTube Data API v3 |
| Facebook Reels | `POST /{page-id}/video_reels` start → `rupload` → finish | Graph API (Reels Publishing) |
| Instagram Reels | `POST /{ig-id}/media?media_type=REELS` → poll → `media_publish` | Instagram Content Publishing via Facebook Login |
| TikTok | creator-info → Direct Post init (`FILE_UPLOAD`) → chunked PUT → status poll | TikTok Content Posting API |

It never opens a browser for posting, never scrapes, and never calls an unofficial endpoint.
The Python package is `flow_upload` (console script `flow-upload`); it does not import
`flow_story` and does not change the generator's behaviour.

> **Terms of service / account risk.** Use accounts and apps you control, post content you
> have the rights to, and respect each platform's rules (including mandatory AI-generated
> content disclosure — `ai_disclosure` defaults to **on**). Platform rules, quotas and review
> policies change; everything below is "as of Dec 2026" and should be re-checked.

---

## 1. Install

```bash
sudo apt-get install -y ffmpeg fonts-dejavu-core          # ffmpeg/ffprobe are required
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,upload]'                            # or simply: pip install -e .
flow-upload doctor
```

`flow-upload doctor` exits 0 when python ≥3.11, `ffmpeg`/`ffprobe` are present, prints their
versions, every platform profile as `not configured` / `configured` (never a token value),
whether OAuth client credentials are set, and the quota sources. `flow-story doctor` and the
generator's tests are unaffected.

There are no new dependencies beyond `httpx` + `PyYAML` (already used by `flow-story`); the
OAuth flows use `httpx` directly, without a heavy SDK.

---

## 2. Per-platform prerequisites (what YOU must set up first)

### YouTube (Shorts) — Google Cloud project

1. Create a Google Cloud project (https://console.cloud.google.com) and **enable the
   YouTube Data API v3**.
2. Configure the **OAuth consent screen**: External, add your Google account as a **test
   user** while the app is in *Testing*.
   - ⚠️ In *Testing* mode Google expires **refresh tokens after ~7 days**; when that happens
     the job goes to `needs_auth` — run `flow-upload auth youtube` again. Publish the consent
     screen (or use an Internal app in a Workspace) for long-lived tokens.
3. Create an **OAuth client ID** of type *Web application* (or *Desktop app*) and add the
   redirect URI `http://127.0.0.1:8765/callback` (must match `youtube.redirect_uri`).
4. Scopes: `https://www.googleapis.com/auth/youtube.upload` (optionally add
   `https://www.googleapis.com/auth/youtube.readonly`).
5. Put the client id/secret in `uploader.yaml` (`youtube.client_id` / `client_secret`) or in
   the environment (`FLOW_UPLOAD_YT_CLIENT_ID` / `FLOW_UPLOAD_YT_CLIENT_SECRET`).
6. `flow-upload auth youtube` → a browser opens (or the headless copy-paste flow, below).
   A video uploaded as `private` stays private; `public`/`unlisted` are accepted (unverified
   projects may post public/unlisted since Nov 2026 per Google's revision history).

### Facebook Page + Instagram professional account — Meta app

1. Create a **Meta app** (https://developers.facebook.com/apps) of type *Business*.
2. Add the **Facebook Login** product. Add your redirect URI
   `http://127.0.0.1:8765/callback` (must match `meta.redirect_uri` — a server without a
   browser can still paste the final redirect URL back; see "Headless auth").
3. Permissions requested by `flow-upload auth facebook` (default `meta.permissions`, all five):
   `pages_manage_posts`, `pages_read_engagement`, `pages_show_list`, **`instagram_basic`**,
   **`instagram_content_publish`**. The Instagram scopes are requested in the same Facebook
   Login so the resulting Page token can publish **both Facebook Reels and Instagram Reels**
   (v1 uses one Meta token). Enable all five permissions on the Meta app (App Dashboard →
   Permissions) and manage the restricted ones through **App Review**. If you customise
   `meta.permissions`, keep the two `instagram_*` scopes or IG publishing will fail with a
   permission error.
4. You need a **Facebook Page** you manage with `CREATE_CONTENT` (the Reels endpoint posts
   as the Page). For **Instagram Reels**, the Page must have a **linked Instagram
   professional account** (Business/Creator) — `auth` discovers `instagram_business_account`
   automatically and stores its id.
5. While the app is in *Development* mode only app roles/testers can authorise; switch to
   **Live** and complete **App Review** for the permissions before using accounts outside
   your team.
6. Both Facebook Reels and Instagram Reels use **Facebook Login** (one flow, one token file
   `meta__<profile>.json`). Instagram Login (`graph.instagram.com`) is not used in v1.

### TikTok — TikTok for Developers app

1. Create an app at https://developers.tiktok.com, add the **Login Kit** product with the
   redirect URI `http://127.0.0.1:8765/callback` (must match `tiktok.redirect_uri`) and the
   **Content Posting API** product (Direct Post).
2. Scopes: `video.publish` (+ `user.info.basic`).
3. **Audit wall (accepted):** while your app is **unaudited**, TikTok only lets it post
   `SELF_ONLY` (private) videos to at most **5 users per 24 h**, and the API returns
   `unaudited_client_can_only_post_to_private_accounts`. `flow-upload` maps that to
   `policy_blocked` with remediation text and the dry-run warns when a public privacy level is
   requested. Public posting requires the **Content Posting API audit** (user's job). Use the
   TikTok sandbox/test account during development.
4. `flow-upload auth tiktok` → Login Kit (PKCE) → token stored in `tiktok__<profile>.json`.

> The 20 Google burner accounts from `flow-story` apply **only to YouTube**. Facebook,
> Instagram and TikTok need their own accounts (one profile per platform in v1; the config
> schema allows more profiles per platform later).

---

## 3. Auth & tokens

```bash
flow-upload auth youtube            # or facebook | instagram | tiktok | status
flow-upload auth status             # JSON: configured / expired / scopes — never token values
```

* **Token store:** `$FLOW_UPLOAD_TOKENS_DIR` or `~/.config/flow-upload/tokens` (outside the
  repository), directory mode **0700**, files **0600**, atomic write (`mkstemp` in the same
  dir + `os.replace`), JSON per `(platform, profile)`. Tokens are never logged, never echoed
  by `doctor`/`status`, and `tokens/` is gitignored.
* **Refresh:** an expired access token is refreshed automatically before a publish
  (`grant_type=refresh_token` for Google/TikTok; Meta re-exchanges the stored long-lived user
  token and re-reads `/me/accounts`). If refresh is impossible the publisher raises
  `needs_auth` (and the queue marks the job `needs_auth` until you re-auth and
  `flow-upload queue retry <id>`).
* **Profiles:** `--profile NAME` selects a profile (default `default`); each platform section
  in `uploader.yaml` has a `profiles:` mapping (v1: one profile per platform; add more later).
  For Meta the profile may pin `page_id` / `ig_user_id` if the user manages several Pages.

### Headless auth (no browser on the server) — copy-paste redirect-URL flow

When no browser can be opened (no `DISPLAY`/`WAYLAND_DISPLAY` on Linux, or
`FLOW_UPLOAD_MANUAL=1`) — or explicitly with `--manual` / `--no-browser` — `flow-upload`
does **not** rely on a localhost loopback listener:

```
$ flow-upload auth youtube --manual
Headless / manual OAuth flow — no browser is opened on this machine.

1. Open this URL in a browser on any device (phone, laptop, ...):

https://accounts.google.com/o/oauth2/v2/auth?client_id=...&redirect_uri=http%3A%2F%2F127.0.0.1%3A8765%2Fcallback&...&state=...&code_challenge=...&code_challenge_method=S256

2. Sign in and approve. The browser will be redirected to http://127.0.0.1:8765/callback?code=...&state=...
   The page itself may fail to load (that is expected on a headless server).
3. Copy the ENTIRE URL from the browser's address bar and paste it below.

Paste the full redirect URL (or just the code): <paste http://127.0.0.1:8765/callback?code=...&state=...>
```

The pasted URL is parsed for `code` (and `state`, checked against the attempt), then exchanged
with the same `redirect_uri` and PKCE `code_verifier` — no listening socket, no browser on the
server. The same flow works for Facebook Login and TikTok Login Kit. A local browser + loopback
listener is still used automatically when a display is available (and is what `--manual`
overrides). Non-interactive runs/tests can pass `--redirect-url "http://127.0.0.1:8765/callback?code=...&state=..."`.

---

## 4. Quick start

```bash
# 0) no credentials, no network: prepare + metadata + thumbnail + validation + planned requests
flow-upload upload --video out/final.mp4 --platforms all --dry-run | jq '.entries[] | {platform, title, privacy, validation, parts}'

# 1) metadata / thumbnail only
flow-upload metadata --video out/final.mp4 --platforms all --out out/metadata.json
flow-upload thumbnail --video out/final.mp4 --at 2.5

# 2) prepare only (per-platform parts, ffprobe-verified limits)
flow-upload prepare --video out/final.mp4 --platforms youtube,facebook

# 3) publish immediately (private by default) on one platform
flow-upload upload --video out/final.mp4 --platforms youtube --now

# 4) schedule (local queue) and drain it from cron/systemd
flow-upload schedule --video out/final.mp4 --platforms all --at 2026-12-20T18:00:00Z
flow-upload run-queue --once
flow-upload status
flow-upload queue list
```

Output: **stdout is JSON only** (`entries`, `results`, `scheduled`, `jobs`, …); progress logs
go to **stderr**, so `flow-upload upload … --dry-run | jq` works.

### `upload --dry-run` output (one entry per platform/part)

```
{
  "dry_run": true, "validation": "pass",
  "rendition": {"mode": "vertical-crop", "width": 1080, "height": 1920, "fps": 30, "vertical": "crop"},
  "thumbnail": {"youtube": ".../thumb_youtube_1280x720.jpg", "vertical": ".../thumb_vertical_1080x1920.jpg", "at_seconds": 2.0},
  "parts": [{"platform": "youtube", "part": 1, "part_count": 1, "path": ".../prepared/parts/youtube/part_01.mp4", "duration_seconds": 309.2, ...}],
  "entries": [
    {"platform": "youtube", "title": "...", "description": "...", "tags": ["story", "ai"], "hashtags": ["#story"],
     "privacy": "private", "ai_disclosure": true, "thumbnail_path": ".../thumb_youtube_1280x720.jpg",
     "parts": ["..."], "rendition": {...}, "rendition_mode": "vertical-crop", "validation": "pass", "violations": [],
     "dry_run_plan": {"steps": [{"step": "videos.insert (resumable session)", "method": "POST", "url": "..."}, ...]}}
  ]
}
```

`--dry-run` never reads tokens, never creates a client and never touches the network
(the test-suite blocks `socket.connect` to prove it).

---

## 5. Short-form rule (`shortform.mode=auto`, default)

1. `ffprobe` the source.
2. **Compliant already?** (9:16 or — for YouTube — vertical/square, duration ≤ platform max
   [YouTube 180 s, Facebook 90 s, Instagram 900 s, TikTok 600 s], minimum 540×960, size/codec/audio
   limits) → **passthrough**: a single stream-copy remux (`-c copy`), no re-encode.
3. **Otherwise** (e.g. the generator's default 1280×720 ~300 s horizontal MP4): build a
   **1080×1920** rendition — `shortform.vertical: crop` (center-crop, default) or `pad-blur`
   (blurred background + fitted foreground) — and split into the fewest parts that fit each
   platform's max.
   * Cuts prefer **scene boundaries** from `manifest.json` (clip durations) or `scenes.json`
     (scaled `target_seconds`) found next to the video; **without those sidecars the split falls
     back to equal chunks** (see the numbers below — they depend on which case applies).
   * Implementation detail: the source is encoded once into *atomic chunks* no longer than
     `min(platform max over the requested platforms that need conversion) − 2 × 0.1 s`; each
     platform's parts are `-c copy` concatenations of those chunks (one encode pass total).
     Atomic chunks are **probed after encoding** and parts are grouped from the probed
     durations against `platform max − 0.1 s`: ffmpeg's `-t` plus AAC/container priming makes a
     real chunk/concat a few ms longer than its nominal span (e.g. 2 × 90 s nominal → 180.02 s),
     so the headroom guarantees a probed part can never exceed the limit by a frame.
   * Part titles get ` (part i/n)`; metadata limits are applied per platform with the suffix.
4. `--longform` (or `--no-split`, `shortform.longform: true`): never convert/split; validate
   the source as long-form. YouTube accepts horizontal long-form (single video); **Facebook
   Reels is refused for >90 s** with a clear error and exit code 1; Instagram/TikTok keep their
   own limits (≤900 s / ≤600 s, vertical).

**What the numbers look like depends on the sidecars** (all parts ffprobe-verified):

* **With `manifest.json`/`scenes.json` next to a 309.2 s 1280×720 clip** (the `flow-story`
  layout, scene boundaries available): YouTube **2 parts** (179.4 s + 130.5 s), Facebook
  **4 parts** (89.7 + 89.7 + 89.7 + 40.8 s), Instagram 1 part (309.9 s), TikTok 1 part
  (309.9 s).
* **A bare 309.2 s 1280×720 MP4 with NO sidecars** (equal chunks, atomic limit 89.8 s when
  Facebook is among the platforms): the source is cut into equal chunks of ≈89.8 s
  (89.8, 89.8, 89.8, 39.8 s); YouTube groups two chunks per part → **2 parts** (≈179.6 s +
  ≈129.6 s, never 90+90 = 180.02 s), Facebook **4 parts** (≈89.8 s × 3 + ≈39.8 s),
  Instagram 1 part, TikTok 1 part.

So "YouTube 2 parts" is not a fixed rule: for a bare long MP4 the split is by equal chunks
whose size is the *smallest requested platform max* minus headroom (90 s − 0.2 s = 89.8 s when
Facebook is requested, 180 s − 0.2 s = 179.8 s for YouTube alone).

---

## 6. Metadata & thumbnails

* **Deterministic** by default (same inputs → byte-identical output): title/description/tags/
  hashtags come from CLI overrides → `scenes.json` (`title`, scene texts) → `story.txt` →
  filename, plus `default_tags`/`default_hashtags` and keywords from the title.
* Per-platform truncation: YouTube title ≤100 chars (no `<`/`>`), description ≤5,000 **UTF-8
  bytes**, tags ≤500 chars comma-joined; Instagram caption ≤2,200 chars and ≤30 hashtags;
  TikTok title ≤2,200 **UTF-16 code units**; hashtags preserved through TikTok truncation.
* Privacy mapping: YouTube `private|unlisted|public`; Facebook `PUBLISHED`/`DRAFT` (private →
  DRAFT) and `SCHEDULED`; TikTok `PUBLIC_TO_EVERYONE`/`SELF_ONLY`; Instagram Reels are always
  public once published (the tool says so in `notes`).
* AI disclosure: `ai_disclosure: true` by default → YouTube `status.containsSyntheticMedia`,
  TikTok `post_info.is_aigc`. Configurable (`ai_disclosure: false`).
* Optional LLM refinement (`llm.enabled: false` by default, `--llm` to force): OpenAI-compatible
  `/chat/completions`; on any error it falls back to the deterministic metadata with a warning.
* Thumbnails: a frame is grabbed at `min(2 s, 10 % of duration)` (override `--thumb-at` /
  `thumbnail.at`) and rendered as `thumb_youtube_1280x720.jpg` + `thumb_vertical_1080x1920.jpg`;
  `--thumbnail FILE` uses your own image (PNG/JPG). YouTube gets the 16:9 JPEG via
  `thumbnails.set`; Instagram gets `thumb_offset` (ms) on the REELS container; TikTok gets
  `video_cover_timestamp_ms` = the same offset when the request carries one, else the default
  **1000 ms**.

---

## 7. Quota table (as of **Dec 2026**) — the numbers live in `flow_upload/limits.py`

| Platform | Rule | Source |
|---|---|---|
| YouTube Data API v3 | `videos.insert` = **1 call from its own 100 calls/day bucket** (+100/min). `thumbnails.set` = **50 units** of the shared **10,000 units/day** pool. *Historical:* an upload was quoted as ~1,600 units of the shared pool before the 2025-12-04 quota-documentation revision; uploads have their own bucket since 2026-06-01. | https://developers.google.com/youtube/v3/determine_quota_cost |
| Facebook Reels Publishing | ~30 posts / 24 h per Page (plus app rate limits). | https://developers.facebook.com/docs/video-api/guides/reels-publishing |
| Instagram Content Publishing | 50 posts / 24 h per IG user (some docs say 100; the tool reads `GET /{ig-id}/content_publishing_limit` and defaults to the conservative 50); 400 containers/24 h; containers expire after 24 h. | https://developers.facebook.com/docs/instagram-platform/content-publishing |
| TikTok Content Posting API | 6 requests/min/token; ~15 posts/24 h per creator; unaudited apps: `SELF_ONLY` only, ≤5 users/24 h. | https://developers.tiktok.com/doc/content-posting-api-reference-direct-post |

`flow-upload status` prints this table (machine-readable); `doctor` prints the sources.
Quota/rate errors map to `quota_exceeded` (fail, no retry) or `rate_limited` (retry with
`Retry-After`/backoff).

Platform video/text limits (from `flow_upload/limits.py`):

| Platform | Duration | Aspect / min size | Text |
|---|---|---|---|
| YouTube Shorts | 1–180 s (long-form ≤12 h) | vertical or square; ≥540 px wide; ≤128 GB | title ≤100 chars (`<`/`>` stripped), desc ≤5,000 UTF-8 bytes, tags ≤500 chars |
| Facebook Reels | 3–90 s | 9:16 (ratio 0.50–0.625), ≥540×960, mp4/mov | description, optional title |
| Instagram Reels | 3–900 s | 9:16, ≥540×960, mp4/mov, AAC ≤48 kHz, ≤25 Mbps, ≤300 MB | caption ≤2,200 chars, ≤30 hashtags |
| TikTok | 3–600 s (and ≤ creator's `max_video_post_duration_sec`) | 9:16 preferred, ≥540×960, mp4/mov/webm | title ≤2,200 UTF-16 units |

---

## 8. Local queue & scheduling (`run-queue --once` from cron/systemd)

Scheduling is **local by default** (uniform across the four platforms): `schedule --at T`
(or `upload --at T`) creates one job per platform/part in a SQLite queue
(`state_db`, default `~/.local/state/flow-upload/queue.sqlite`); `run-queue --once` processes
everything due at the moment it runs.

States: `pending → running → processing → published | failed | needs_auth` (+ `cancelled`).

* **Idempotency:** unique key = sha256(platform, profile, video sha256, part, title, schedule).
  Re-running `schedule` never duplicates a job; a `published` job is never claimed again.
* **Resume = poll only:** a job with a `remote_id` is always resumed via `uploader.poll()`
  (never a new init): Instagram polls the container and calls `media_publish` once FINISHED;
  TikTok polls the publish id; YouTube/Facebook confirm status.
* **Retries:** transient/rate-limit errors retry with exponential backoff
  (`backoff_seconds × 2^(attempt-1)`, `retry_after` respected) up to `max_attempts` (default
  3), then `failed`. `policy_blocked`, `quota_exceeded`, `invalid` fail immediately.
  `needs_auth` waits for `flow-upload auth <platform>` then `flow-upload queue retry <id>`.
* **Native scheduling (optional):** the queue is the default and works the same on all four
  platforms. Platform-side scheduling is available in the adapters when a `PublishRequest`
  carries `scheduled_at` and the immediate-publish path is used: Facebook finishes with
  `video_state=SCHEDULED` + `scheduled_publish_time`, YouTube sets `status.publishAt` on a
  private video. `upload --at T --now` therefore publishes immediately using those native
  mechanisms where supported; plain `--at T` (default) enqueues in the local queue.

Cron (every minute):

```cron
* * * * * cd /opt/flow-story && . .venv/bin/activate && flow-upload run-queue --once >> ~/.cache/flow-upload/cron.log 2>&1
```

systemd timer:

```ini
# /etc/systemd/system/flow-upload-queue.service
[Service]
Type=oneshot
WorkingDirectory=/opt/flow-story
ExecStart=/opt/flow-story/.venv/bin/flow-upload run-queue --once
Environment=FLOW_UPLOAD_CONFIG=/etc/flow-upload/uploader.yaml
```
```ini
# /etc/systemd/system/flow-upload-queue.timer
[Timer]
OnCalendar=*:0/1
Persistent=true
[Install]
WantedBy=timers.target
```
`systemctl enable --now flow-upload-queue.timer`.

Other queue commands: `flow-upload queue list [--state S] [--platform P]`,
`flow-upload queue cancel ID`, `flow-upload queue retry ID`, `flow-upload status`.

The queue runner is also available as a library: `flow_upload.scheduler.run_queue(store,
uploaders, cfg, now=...)`.

---

## 9. CLI reference

```
flow-upload doctor [--json] [--config F]
flow-upload auth <youtube|facebook|instagram|tiktok|status> [--profile P] [--manual|--no-browser] [--redirect-url URL]
flow-upload prepare --video F [--platforms all|list] [--vertical crop|pad-blur] [--longform|--no-split] [--out-dir DIR]
flow-upload thumbnail --video F [--at SECONDS] [--thumbnail IMAGE] [--out-dir DIR]
flow-upload metadata --video F [--platforms …] [--title T] [--description D] [--tags a,b] [--hashtags x,y] [--privacy …] [--out metadata.json] [--llm]
flow-upload upload --video F [--platforms …] [--title/--description/--tags/--hashtags] [--thumbnail IMG] [--thumb-at S]
                   [--privacy public|private|unlisted] [--at ISO|EPOCH] [--now] [--dry-run] [--longform]
                   [--vertical crop|pad-blur] [--profile P] [--source-dir DIR] [--out-dir DIR]
flow-upload schedule --video F --at ISO [same options as upload]
flow-upload run-queue [--once] [--now ISO|EPOCH]
flow-upload status
flow-upload queue list|cancel ID|retry ID
```

Exit codes: `0` ok · `1` validation/media/upload failure · `2` configuration/usage error · `3`
(flow-story) paused. For `run-queue`: `1` if any job failed on this pass, else `0`.
Errors go to stderr as `error: <class>: <message>`.

Working files go to `upload-out/<video stem>/` by default: `prepared/` (chunks + per-platform
`parts/`, `prepared.json`), `thumbnails/`, `metadata.json` (with `metadata --out`).

---

## 10. Troubleshooting

| Symptom | Meaning / fix |
|---|---|
| `error: config: youtube.client_id / FLOW_UPLOAD_YT_CLIENT_ID is not configured` | Set OAuth client credentials in `uploader.yaml` or env before `auth` |
| `auth` prints a URL, then `timed out … waiting for the OAuth redirect` | Headless server → use `--manual` (copy-paste redirect URL flow) |
| `OAuth state mismatch` | The pasted redirect URL belongs to another login attempt — re-run `auth` |
| Job state `needs_auth` (401 / token rejected) | Token expired/revoked (Google *Testing* consent expires refresh tokens after ~7 days) → `flow-upload auth <platform>` then `flow-upload queue retry <id>` |
| `quota_exceeded` (YouTube 403 `quotaExceeded`) | 100 uploads/day bucket or 10,000 units pool exhausted (thumbnails.set costs 50 units) — wait for the Pacific-time reset |
| `rate_limited` | 429/Retry-After or platform rate limit; the queue retries with backoff |
| `policy_blocked … unaudited_client_can_only_post_to_private_accounts` | TikTok app not audited → only `private`/`SELF_ONLY`; request the Content Posting API audit for public posts |
| `policy_blocked … HTTP 403` (Meta) | Missing permission / App Review / not Live, or Page token without `CREATE_CONTENT` |
| `invalid: HTTP 400 … aspect/duration` | Should be caught by `--dry-run` validation first; check `prepare` output and `limits.py` |
| `facebook: this Facebook user manages no Page` | Facebook Login needs a Page you manage; create/assign one to the account |
| `instagram: no linked Instagram professional account` | Link an IG professional (Business/Creator) account to the Facebook Page; re-run `flow-upload auth facebook` |
| `TikTok: max_video_post_duration_sec` | The creator's cap is lower than the clip → split (`prepare`) |
| `prepared media does not satisfy platform limits` with `--longform` on Facebook | Reels max is 90 s — drop `--longform` (auto split) or remove Facebook |
| Subtitles / thumbnails fail on a minimal server | install `fonts-dejavu-core` / `ffmpeg`; `doctor` shows versions |

---

## 11. Security

* No passwords are stored. OAuth tokens live in the token dir (0700/0600, outside the repo);
  `tokens/`, `upload-state/`, `upload-out/`, `prepared/`, `uploader.yaml` are gitignored.
* Example files (`.env.example`, `uploader.example.yaml`, `accounts.example.yaml`) contain
  key **names** only, no values. `gitleaks detect` runs in CI and must stay clean.
* `doctor`, `status` and `auth status` never print token or secret values.
* The only network destinations are the official API hosts in `flow_upload/platforms/` and the
  OAuth endpoints/token URLs in `flow_upload/auth/` (a test asserts no API hostname appears
  elsewhere; `limits.py` only carries documentation URLs).

---

## 12. Live smoke checklist (AC12 — **user-side, unverified on the build VM**)

No live API call was made while building this repository. Run this on your own machine:

| # | Step | Expected |
|---|---|---|
| 1 | `flow-upload doctor` | exit 0; ffmpeg/ffprobe versions; platforms `not configured` |
| 2 | `flow-upload auth youtube` (browser or `--manual`) | browser consent / pasted redirect URL accepted; `flow-upload auth status` → `configured: true`; token file mode 0600, dir 0700 |
| 3 | `flow-upload auth facebook` | FB Login → Page token + `page_id` + `ig_user_id` shown in `auth status` |
| 4 | `flow-upload auth tiktok` | Login Kit → `configured: true`, `open_id_set: true` |
| 5 | `flow-upload upload --video samples/sample.mp4 --platforms youtube --now --privacy private` | JSON `results[0].status == "published"` with a video id; the video is visible (private) in YouTube Studio |
| 6 | `… --platforms facebook --now --privacy private` | `status == "published"`, `detail == "draft"`; draft Reel visible in Meta Business Suite |
| 7 | `… --platforms instagram --now` | published Reel id/URL; `content_publishing_limit` usage increases |
| 8 | `… --platforms tiktok --now --privacy private` | published (`SELF_ONLY`) post id; a public attempt on an unaudited app returns the documented `policy_blocked` + remediation |
| 9 | `flow-upload schedule … --at <+2 min> ; flow-upload run-queue --once` | nothing before T; published once at/after T; second `run-queue --once` does nothing |
| 10 | `git status --porcelain` after auth/publish | clean (no tokens/state/media in the repo) |

**Unverified on the build VM:** every live API response (endpoints, request-id fields,
review/audit states, real quota counters, thumbnail acceptance, TikTok creator caps, Meta App
Review/Live behaviour), the exact public Reel URL shape returned/stored for a published
Facebook Reel (`https://www.facebook.com/reels/<video_id>/` is the documented form, kept as
`url` while `remote_id` is the authoritative graph video id), and AC12 as a whole. The
adapters' request shapes are verified against offline fakes built from the public API
documentation; flags/headers may still drift.

---

## 13. What is intentionally NOT supported (v1)

* Instagram Login (`graph.instagram.com`) — Facebook Login covers both Meta platforms.
* Public TikTok posting from an unaudited app (blocked by TikTok, not by this tool).
* Multi-account rotation / analytics / comment management / hosting.
* Browser automation, scraping, captcha workarounds, or buying engagement.
* Automated creation of apps/accounts or App Review submissions.
