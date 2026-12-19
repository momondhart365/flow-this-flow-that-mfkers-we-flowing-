# Monid Free Tools (Android)

A small Kotlin + Jetpack Compose (Material 3, MVVM) Android app that lists the **free** Monid
endpoints (TinyFish, Simple Free Tools, DefiLlama), renders each endpoint's form from its
`/v1/inspect` schema, runs it through `POST /v1/run` with a hard **`maxCost: 0`**, and shows
readable results, history, quota-aware errors, the wallet balance and an API-key override.

The UI strings are Indonesian; provider and tool names stay as-is — with one exception:
the launcher label, `Monid Free Tools`, is kept as specified in the plan.

## Features

- **46 → 56 free endpoints, grouped by provider** (`tinyfish` 2, `sft` 25, `defillama` 29).
  The brief said 46 (2/22/22); the live public registry had grown to 56 by the time the
  catalog was bundled (snapshot: `app/src/test/resources/free_endpoints_snapshot.json`).
  Every endpoint from the live registry is bundled, so the brief's list is a subset.
- **Instant search** over name, endpoint, provider and description, **provider filter chips**,
  pull-to-refresh, skeleton list while refreshing.
- **Schema-driven form** in a `ModalBottomSheet` (`SchemaFormMapper`): PATH / QUERY / BODY
  fields; TEXT, NUMBER, BOOLEAN, ENUM (chips), MULTILINE (arrays of scalars, one per line),
  JSON (nested objects / arrays of objects); required + numeric + enum + JSON validation;
  unfilled optional fields are omitted from the request. When `/v1/inspect` returns no
  schema, the bundled fallback form is used.
- **`maxCost` is always 0**: `RunRequest.maxCost` is a non-nullable `Int` with the single
  constant `RunRequest.MAX_COST_FREE = 0`; the wire body literally carries `"maxCost":0`.
- **Result card** with a copy button (clipboard + haptics), cost line and animated reveal.
- **History** (DataStore): last 50 runs, newest first, persisted across launches; tap to
  reopen and copy the result; clear all.
- **Wallet pill** in the top bar (`GET /v1/wallet/balance`), tap to refresh.
- **Settings**: masked API-key field (show/hide), Save, "Pakai kunci bawaan" reset, which key
  is effective (masked, last 4 chars) and where it came from, plus the key-embedding warning.
- **Quota-aware error mapping** (`MonidErrorMapper`): 429 / quota / rate / limit →
  "Batas gratis tercapai" with the tool's limit text; 402 → paid endpoint blocked; 401/403 →
  "API key tidak valid — buka Settings"; timeout → "Waktu habis"; network → "Periksa koneksi";
  anything else → the sanitized server message. No stack trace reaches the UI.
- **Dark-first palette** (light follows the system), provider accent colours, FREE badges.

## API key: where it comes from

The effective key is, in order:

1. **Settings override** (masked field, stored locally in the app's DataStore). Wins when set.
2. **Embedded key** — `BuildConfig.MONID_API_KEY`, injected at build time from the
   `MONID_API_KEY` environment variable. The Gradle build reads `System.getenv("MONID_API_KEY")`
   and defaults to an empty string, so a build without the secret produces a working APK whose
   key the user pastes in Settings.
3. Otherwise no key — the app still lists tools; runs return the 401 message pointing to Settings.

> ⚠️ **The embedded key is extractable from any APK.** Anyone holding the APK can read
> `BuildConfig.MONID_API_KEY`. Use a dedicated workspace key with limited scope/limits, never a
> personal key. The Settings override is never committed and never leaves the device.

### Wiring the secret in CI

Repository → Settings → Secrets and variables → Actions → **New repository secret**
`MONID_API_KEY` = your workspace key. The workflow `.github/workflows/monid-android.yml`
passes it to the Gradle build (`env: MONID_API_KEY: ${{ secrets.MONID_API_KEY }}`). The key is
**never** committed: `git grep -n MONID_API_KEY` shows only the build script
(`System.getenv`), the workflow's secret reference, this README and
`BuildConfig.MONID_API_KEY` usages in app code — no key literal exists in the repository. Fork PRs do not receive
secrets — the build still succeeds with an empty key.

The key is never logged: OkHttp logging is `BASIC` only (no headers).

## Build & test

Requirements: JDK 17, Android SDK platform 35 + build-tools 35.0.0 (`ANDROID_HOME` or
`monid-android/local.properties` with `sdk.dir=…`).

```bash
cd monid-android
export MONID_API_KEY=""            # optional; empty is fine
./gradlew :app:testDebugUnitTest   # JVM-only, offline (MockWebServer), no real key
./gradlew :app:lintDebug
./gradlew :app:assembleDebug       # -> app/build/outputs/apk/debug/app-debug.apk
```

CI (`.github/workflows/monid-android.yml`, on push to `main` touching `monid-android/**` and
`workflow_dispatch`) runs the same three tasks on `ubuntu-latest` (JDK 17 temurin, Android
SDK 35), asserts `aapt2 dump badging` (`package: name='ai.monid.freetools'`,
`minSdkVersion:'26'`, `application-label:'Monid Free Tools'`), prints the APK sha256 and uploads
the artifact **`monid-free-tools-debug-apk`** (30 days).

## Install the APK

1. GitHub → Actions → the latest **monid-android** run → Artifacts → download
   `monid-free-tools-debug-apk.zip`, unzip → `app-debug.apk`.
2. On the phone: allow "install unknown apps" for the browser/file manager, open the APK, install.
3. Open **Monid Free Tools** → Settings (gear) → paste a workspace API key → **Simpan kunci**
   (or rely on the embedded key from the CI secret).
4. Home shows the wallet pill (tap to refresh), the search bar, provider chips and the tool
   list. Tap a tool → fill the form → **Jalankan**. Results can be copied; history keeps the
   last 50 runs.

Min SDK 26 (Android 8.0), target/compile SDK 35.

## Catalog

The bundled catalog (`data/ToolCatalog.kt`) carries provider, endpoint template, path
parameters, the Indonesian one-line description, quota text and fallback form fields. It is
**enriched at runtime**:

- `POST /v1/inspect` → real input schema (`input.pathParams`, `input.queryParams`,
  `input.body`, `bodyType`) — path parameters are taken from inspect when present, and every
  `{param}` in the template always has a PATH field.
- `GET /public/v1/endpoints?tags=free` (public, no auth) → live `offer.limits` quota text and
  any new free endpoint. (`POST /v1/discover/endpoints` is a semantic search that needs a
  query and a key, so the public listing is used for the refresh instead.)

Note on counts: the plan's brief listed 46 endpoints; `GET /public/v1/endpoints?tags=free`
returns 56 today (2 / 25 / 29). The bundle holds all 56.

### Free endpoints

**TinyFish — 2**

| Endpoint | Name |
| --- | --- |
| `/free/fetch` | TinyFish Fetch (free) |
| `/free/search` | TinyFish Web Search (free) |

**Simple Free Tools — 25**

| Endpoint | Name |
| --- | --- |
| `/free/instagram/comments` | Instagram Comments |
| `/free/instagram/posts` | Instagram Posts |
| `/free/instagram/profile` | Instagram Profile |
| `/free/instagram/reels` | Instagram Reels |
| `/free/linkedin/enrich` | LinkedIn Enrich |
| `/free/linkedin/search` | LinkedIn People Search |
| `/free/people/enrich` | People Enrich |
| `/free/people/search-by-description` | People Search by Description |
| `/free/reddit/comments` | Reddit Comments |
| `/free/reddit/post` | Reddit Post |
| `/free/reddit/search` | Reddit Search |
| `/free/reddit/subreddit-posts` | Subreddit Posts |
| `/free/reddit/user` | Reddit User |
| `/free/tiktok/comments` | TikTok Comments |
| `/free/tiktok/profile` | TikTok Profile |
| `/free/tiktok/search` | TikTok Search |
| `/free/tiktok/transcript` | TikTok Transcript |
| `/free/tiktok/video` | TikTok Video |
| `/free/tiktok/videos` | TikTok Videos |
| `/free/youtube/channel` | YouTube Channel |
| `/free/youtube/channel-videos` | YouTube Channel Videos |
| `/free/youtube/comments` | YouTube Comments |
| `/free/youtube/search` | YouTube Search |
| `/free/youtube/transcript` | YouTube Transcript |
| `/free/youtube/video` | YouTube Video |

**DefiLlama — 29**

| Endpoint | Name |
| --- | --- |
| `/free/batchHistorical` | /free/batchHistorical |
| `/free/block/{chain}/{timestamp}` | /free/block/{chain}/{timestamp} |
| `/free/chart/{coins}` | /free/chart/{coins} |
| `/free/overview/dexs` | /free/overview/dexs |
| `/free/overview/dexs/{chain}` | /free/overview/dexs/{chain} |
| `/free/overview/fees` | /free/overview/fees |
| `/free/overview/fees/{chain}` | /free/overview/fees/{chain} |
| `/free/overview/open-interest` | /free/overview/open-interest |
| `/free/overview/options` | /free/overview/options |
| `/free/overview/options/{chain}` | /free/overview/options/{chain} |
| `/free/percentage/{coins}` | /free/percentage/{coins} |
| `/free/prices/current/{coins}` | /free/prices/current/{coins} |
| `/free/prices/first/{coins}` | /free/prices/first/{coins} |
| `/free/prices/historical/{timestamp}/{coins}` | /free/prices/historical/{timestamp}/{coins} |
| `/free/protocol/{protocol}` | /free/protocol/{protocol} |
| `/free/protocols` | /free/protocols |
| `/free/stablecoin/{asset}` | /free/stablecoin/{asset} |
| `/free/stablecoinchains` | /free/stablecoinchains |
| `/free/stablecoincharts/all` | /free/stablecoincharts/all |
| `/free/stablecoincharts/{chain}` | /free/stablecoincharts/{chain} |
| `/free/stablecoinprices` | /free/stablecoinprices |
| `/free/stablecoins` | /free/stablecoins |
| `/free/summary/dexs/{protocol}` | /free/summary/dexs/{protocol} |
| `/free/summary/fees/{protocol}` | /free/summary/fees/{protocol} |
| `/free/summary/options/{protocol}` | /free/summary/options/{protocol} |
| `/free/tvl/{protocol}` | /free/tvl/{protocol} |
| `/free/v2/chains` | /free/v2/chains |
| `/free/v2/historicalChainTvl` | /free/v2/historicalChainTvl |
| `/free/v2/historicalChainTvl/{chain}` | /free/v2/historicalChainTvl/{chain} |

## Architecture

```
app/src/main/java/ai/monid/freetools/
  MonidApp.kt / AppContainer.kt   manual DI: KeyProvider, OkHttp/Retrofit, DataStore stores, repositories
  MainActivity.kt                 NavHost: home, history, settings (Compose Material 3)
  model/Models.kt                 ToolSpec, FieldSpec, FormField, RunRecord
  data/
    Api.kt                        Retrofit interface + DTOs (inspect, run, balance, whoami, public endpoints)
    MonidClient.kt                OkHttp client, Bearer auth interceptor, KeyProvider (override > BuildConfig)
    ToolCatalog.kt                bundled 56-tool catalog
    SchemaFormMapper.kt           JSON Schema -> FormField, validation, BuiltInput, path substitution
    MonidErrorMapper.kt           status/pattern -> MappedError (kind, title, message, nextStep)
    CatalogRepository.kt          bundled catalog + live merge
    RunRepository.kt              inspect cache, /v1/run (maxCost 0), response handling, history append
    WalletRepository.kt           /v1/wallet/balance + SettingsRepository
    SettingsStore.kt              DataStore + in-memory stores, HistoryPolicy (50, newest first)
  ui/
    ViewModels.kt                 ToolList, ToolForm, History, Settings
    ToolListScreen.kt             search, chips, list, wallet pill, skeleton, pull-to-refresh
    ToolFormSheet.kt              ModalBottomSheet form + result card
    HistoryScreen.kt, SettingsScreen.kt
    theme/Theme.kt                dark-first palette, provider colours
```

## Tests (all JVM-only, offline, no real key)

`./gradlew :app:testDebugUnitTest` — MockWebServer + real Retrofit/OkHttp for the wire layer,
in-memory / temp-file DataStore for state.

| Test class | Covers |
| --- | --- |
| `ToolCatalogTest` | count vs snapshot (2/25/29 = 56), no duplicates, every snapshot endpoint present, every `{param}` has a catalog param and form field |
| `SchemaFormMapperTest` | TEXT/NUMBER/BOOLEAN/ENUM, nested object → JSON, arrays, required/numeric/enum/JSON validation, round-trip query/body, omitted optional fields, path substitution |
| `MonidErrorMapperTest` | 429, 402, 401/403, timeout, network, unknown; quota/rate/limit patterns; no stack trace leaks |
| `RunRepositoryTest` | literal `"maxCost":0` on captured request bodies; key precedence override → embedded; 429/402/401/provider-429/BLOCKED/network mapping; validation short-circuit; history 50 newest first |
| `CatalogRepositoryTest` | refresh merge (live quota + new endpoint, skips promo/unknown), pagination fallback, failure keeps bundle, pure/idempotent merge |
| `DataStoreSettingsStoreTest` | history persists across store recreation, newest first, cap 50; override persists/clears |
| `ViewModelTest` | search filter, provider chip, wallet pill, refresh, form → run → Success/Error/Validation states, fallback form, settings save/reset/source, history VM |

AC-3 also has a repository grep check in the evidence: only `RunRequest.MAX_COST_FREE` /
the default `0` may assign `maxCost`.

## Error mapping quick reference

| Condition | Title | Next step |
| --- | --- | --- |
| 429, or message matches quota/rate/limit | Batas gratis tercapai (+ server text + tool limit) | Tunggu sesuai batas, atau coba tool lain. |
| 402 | Endpoint berbayar diblokir | Pilih tool gratis lain — saldo Monid tidak dipakai di sini. |
| 401 / 403 | API key tidak valid — buka Settings | Buka Settings, simpan kunci API yang benar, lalu coba lagi. |
| timeout | Waktu habis | Periksa koneksi lalu coba lagi. |
| network (IOException) | Periksa koneksi | Periksa koneksi internet lalu coba lagi. |
| anything else | Terjadi kesalahan (+ sanitized server message) | Coba lagi beberapa saat lagi. |

## Known limits (v1)

- No release signing / Play upload, no login UI, no notifications, no analytics.
- Output is shown inline (capped at 200 000 chars); asynchronous runs (`202`, status
  READY/RUNNING) are reported as "Masih diproses" instead of being polled.
- No emulator/device test in CI — only JVM unit tests, lint and `aapt2 dump badging`.
- Quota/error payload shapes were not probed live (no real key on the worker VM); the mapper
  is defensive and always falls back to the server's message.
- The install on a physical device is a user-side check.
