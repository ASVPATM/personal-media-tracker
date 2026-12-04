# Native macOS and Desktop Optimization — Implementation Plan

**Prepared:** 2026-12-03

**Status:** Plan only; native hosts and performance improvements have not been implemented or benchmarked.

**Source reviewed:** local HEAD `fa9708f`; public `main` at `3ce9f8c`; latest published release `v3.2.0`.

**Priority:** macOS Apple Silicon first; shared improvements must benefit browser, Windows, and Linux usage too.

This replaces the architecture brief with an executable sequence. The goal is a faster, more responsive PMT with proper native desktop behavior, preserving the existing application, libraries, and customization. It does not restart the separate Apple/iOS project.

## 1. Chosen approach and limits

Build a **Swift/AppKit macOS host with WKWebView**, retaining the Python/FastAPI domain engine and the existing HTML/CSS/JavaScript application. Native code owns window lifecycle, menus, file panels, OS appearance, and process supervision. Python remains the only owner of database access, migrations, metadata, tracking, imports, backups, and provider credentials.

This produces a native macOS executable and native desktop controls. Library cards, Settings, Rankings, and the other application pages remain the shared web interface; this is not a SwiftUI rewrite of those pages.

Implement the initial native host around a **headless PyInstaller one-folder helper**. This isolates the window replacement from a second, unrelated runtime-distribution change. Evaluate relocatable CPython later, only against measured results.

The optimization work must improve actual interaction or readiness, not merely display a splash screen earlier. A window appearing quickly does not prove that its library is ready.

### Corrections to the original brief

| Brief assumption | Current evidence and implementation decision |
| --- | --- |
| Swift introduces WKWebView and therefore faster rendering | The existing Mac wrapper already uses WKWebView. Swift can simplify host behavior; renderer performance still depends on DOM, CSS, images, and the backend. |
| PyInstaller extraction is a demonstrated startup bottleneck | `packaging/watchtracker.spec` uses `COLLECT` plus `BUNDLE`: a one-folder build. Do not attribute one-file extraction costs to this build. Measure boot/import time. |
| Replacing the icon renderer removes Pillow | Pillow also serves backgrounds, artwork palettes, and collection validation. Retain those capabilities; moving Dock icon drawing alone does not remove this dependency. |
| All Python bridge dependencies can simply be excluded | Inspect the helper's actual dependency graph. In particular, do not remove CFFI or native libraries needed by authentication/image/dependency code. |
| The current Windows artifact is necessarily using pythonnet | Current source explicitly selects Qt and excludes pythonnet on Windows. The DLL failure is a historical observed signature, not proof of the current failure's cause. |
| Native WebView2/WebKitGTK necessarily fixes Windows/Linux | These replace substantial dependencies but require fresh diagnostics and real-device verification. No automatic change to the public support claim. |
| One persistent webview directory guarantees settings/session migration | The installed Cocoa adapter uses the default WKWebsiteDataStore. Origin changes, helper layouts, and bundle identity still require compatibility testing. |
| Relaxing SQLite durability is a safe speed optimization | Keep current durability. WAL is already enabled; `synchronous=NORMAL` can lose committed transactions after power loss. |
| `codesign --deep` is the signing strategy | Sign nested components explicitly from the inside out. Deep verification is useful; deep signing is not the packaging strategy. |

The PyInstaller distinction is documented in its [operating-mode guide](https://pyinstaller.org/en/stable/operating-mode.html). SQLite documents the durability distinction in [PRAGMA synchronous](https://sqlite.org/pragma.html#pragma_synchronous). Apple documents [nested-code signing](https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac/).

## 2. Scope and invariants

### Required for the first Mac candidate

- Preserve Screen, Music, Books, lists, rankings/refinement, recommendations, Insights, metadata maintenance, imports/exports, appearance, and English/French/Simplified Chinese.
- Preserve the visible design, including glass strength, background colour strength, artwork reveal, and compact detail pages. Native window chrome should match it.
- Open an immediately responsive native window while preparing the backend asynchronously.
- Maintain close-to-hide, Dock reopening, normal Quit, single-instance focus, and a usable drag strip while dialogs are open.
- Preserve saved libraries and settings without export/re-import.
- Retain browser/CLI/Docker behavior and Personal Tailscale access.
- Provide measurable startup, interaction, resource, and packaging comparisons.
- Produce a testable Mac app/DMG/ZIP before proposing a public release.

### Explicitly outside this implementation

- No SwiftData/CloudKit migration, account redesign, new server release, or iOS work.
- No new metadata providers, recommendation models, sync functionality, or notification feature expansion.
- No simultaneous redesign of all product pages or adoption of another web framework.
- No background LaunchAgent or always-running system service.
- No new live-library migrations solely to replace the desktop wrapper.
- No telemetry, automatic runtime/model/browser downloads, or automatic changes to the installed app.
- No assumption that signing/notarization credentials exist.

Retired account/playback interfaces remain retired. Existing compatibility paths and stored records are preserved without exposing those features again.

## 3. Current implementation map

| Current location | Relevant responsibility | Planned treatment |
| --- | --- | --- |
| `src/watchtracker/launcher.py` | CLI, bound socket, readiness, instance lock, bridge, window lifecycle, remote connection compatibility | Extract shared lifecycle carefully; retain CLI entry points and legacy host until replacements pass. |
| `runtime.py`, `config.py` | Packaged detection, platform/legacy paths, explicit test-data overrides | Extend explicit packaged-helper context without changing directory selection. |
| `frontend.py`, root route in `app.py` | Content-derived UI revision, versioned assets, no-store document | Preserve exactly; both native and browser launches use the same generated document. |
| `db.py`, `app.py::lifespan` | Migration/backup/integrity checks, taxonomy, recurring work | Instrument first; optimize redundant work without weakening startup correctness. |
| `services/entries.py::refresh_catalog_taxonomy` | Classification, taxonomy version, external identity synchronization | A skip optimization must preserve all three effects, not just the taxonomy version. |
| `services/preferences.py` | Canonical settings and device/account separation | Keep one writer; native host stores only a small non-sensitive presentation cache. |
| `services/updates.py` | Release lookup, digest checks, staging, signature checks, replacement helper | Reuse verification; adapt ownership to the host plus backend process tree. |
| `security.py` | Host/origin checks, local/native distinction, legacy bridge CSP exception | Introduce an explicit bridge-transport distinction; strict no-eval policy for the new host. |
| `static/app.js` | Five pywebview calls, readiness listener, native window flag | Replace direct host coupling with one tested adapter. |
| `static/native-dialogs.js`, `styles.css`, `surfaces.css` | Managed native modal stack and WebKit paint workarounds | Change only after native titlebar/modal testing; preserve legacy behavior conditionally. |
| `static/collection-images.js`, `collection-navigation.js`, `media-tiles.js`, `music.js` | Visible-first images, navigation revisions, cards and reveal | Profile and reuse existing bounds; do not add a competing cache/prefetch layer. |
| `packaging/watchtracker.spec`, `scripts/desktop_entry.py` | Existing full desktop bundle | Retain for fallback and unmigrated platforms; add a separate headless-core spec. |
| `scripts/benchmark_local.py`, `docs/development/PERFORMANCE.md` | Synthetic 500/5,000-entry measurements and cache budgets | Extend with native host measurements instead of replacing the harness. |
| `scripts/verify_standard_distribution.py` | Standard build boundary and private-file exclusions | Verify the assembled host, helper, wheels, and archives. |
| `.github/workflows/ci.yml`, `release.yml` | Platform checks, packaging, publication | Add independent native verification before switching the public Mac packaging job. |

Current identity remains **`com.personalmediatracker.app`**, app name **Personal Media Tracker**, and version source **`src/watchtracker/__init__.py`**. Current Mac deployment metadata specifies **12.0**; retain it initially and verify actual API/web-feature compatibility before claiming support.

Do not use old line counts, archive sizes, or an old test count as performance evidence. Generate measurements against the exact candidate and comparator.

## 4. Target boundary

```text
Swift/AppKit host                         Windows/Linux hosts later
  window, menus, panels, Dock              same protocol and fixtures
  WKWebView + validated bridge
             |
     private parent/child control pipes
             |
      packaged Python core helper
      existing single-instance/profile lock
      existing migrations and services
      127.0.0.1:<bound port>
             |
      existing FastAPI routes + shared SPA
```

- **HTTP:** application data and static pages continue through the existing loopback API. Do not replace it with a custom URL scheme in the first implementation.
- **Control pipes:** start/readiness/shutdown, helper identity, and host-only capabilities. These are not a second data API.
- **JavaScript bridge:** narrow native actions only. No generic shell, filesystem, SQL, Python, or HTTP proxy.
- **Ownership:** the helper owns database/session lifetimes and the existing profile lock. The host owns its window and the specific helper it started.
- **Distribution:** native binaries are built on their corresponding platform from this repository. Shared behavior is expressed through common protocol fixtures and tests, not a large cross-platform native framework.

## 5. Implementation order

Each stage is a reviewable change with its own completion evidence. Do not combine the host switch, a new Python distributor, database tuning, and frontend redesign in one change.

| Order | Deliverable | Depends on | Difficulty /10 |
| --- | --- | --- | --- |
| 0 | Baseline and isolated upgrade fixtures | — | 4 |
| 1 | Supervised desktop-core protocol and single-instance ownership | 0 | 7 |
| 2 | Shared native bridge and legacy/browser adapters | 1 | 6 |
| 3 | Swift/AppKit host with complete window lifecycle | 1–2 | 7 |
| 4 | File panels, preferences, theme, and security parity | 3 | 8 |
| 5 | Measured backend startup and resource improvements | 0–1 | 7 |
| 6 | Measured rendering/input improvements across all workspaces | 0, 2–4 | 7 |
| 7 | Mac bundle, updater compatibility, signing, and artifact checks | 3–6 | 8 |
| 8 | Native acceptance, rollback rehearsal, and manual Mac candidate | 7 | 7 |
| 9 | Optional embedded-CPython experiment | 8; only if worthwhile | 8 |
| 10 | Windows diagnostics and WebView2 host | Stable shared contract | 8 |
| 11 | Linux diagnostics and GTK4/WebKitGTK host | Stable shared contract | 8 |

**First usable native preview:** after stage 4, using synthetic data.

**Mac candidate suitable for manual upgrade testing:** after stage 8.

**Public default change:** only after artifact acceptance and a separately requested release.

Stages 9–11 do not block a validated Mac release.

### Stage 0 — Establish a trustworthy baseline

**Change scope:** benchmark extensions, synthetic fixtures, and validation configuration.

1. Reconfirm current source, working-tree changes, installed build tooling, and supported CLI arguments. Preserve unrelated edits.
2. Obtain the release comparator from a verified public v3.2.0 package or a matching build. Record source revision, Python/dependency lock, OS, architecture, build mode, and archive digest.
3. Use disposable profiles with 0, 500, and 5,000 entries per existing benchmark scenario; include Screen, Music, Books, multilingual metadata, uploaded art, missing art, long descriptions, and saved appearance options.
4. Include a synthetic v3.2.0 upgrade fixture and a legacy product-directory fixture. Never read an installed personal database or vault to build these fixtures.
5. Extend the existing harness to distinguish:
   - launch request → native window displayed;
   - launch → core migration/readiness complete;
   - launch → visible library controls usable;
   - first/all visible local artwork decoded;
   - search input, page navigation, details open/close, and Settings interaction;
   - complete process-family memory, idle CPU, wakeups, and disk writes;
   - app/helper/dependency size and final compressed downloads.
6. Record at least 10 fresh-process and 10 warm repetitions on the same Mac, alternating baseline/candidate order. Name them accurately: a fresh process is not necessarily an OS-cache-cold launch. Record a reboot-cold trial separately when available; do not purge global caches.
7. Run provider-independent scenarios with networking blocked or deterministic test providers. Measure real-provider latency separately, never as a host-speed claim.
8. `.localdev/config.toml` currently has empty quick/full command arrays. When implementation begins, populate appropriate existing commands rather than claiming LocalDev already runs them.
9. Store measurements as ignored, bounded local artifacts using the existing performance-output convention. Do not create a new documentation system.

**Acceptance:** reproducible baseline report, unchanged synthetic personal fields, and a performance comparison that measures real readiness as well as first paint.

### Stage 1 — Separate the core's lifecycle from the UI wrapper

**Proposed files:** `src/watchtracker/desktop_runtime.py`, `desktop_protocol.py`, `scripts/native_core_entry.py`; focused changes to `launcher.py`, `runtime.py`, and `config.py`.

1. Extract reusable socket/controller and instance coordination without importing pywebview/AppKit. Preserve existing imports/CLI behavior through compatibility re-exports if tests or callers use them.
2. Add an internal desktop-child entry mode used only by the native host. It must not start a browser, load a Python UI toolkit, prompt for account setup, or consult the checkout's `.env` in isolated tests. Validate the bundled helper identity/protocol before database initialization; reject a mismatched host/core build.
3. Use framed JSON on inherited stdin/stdout for control; reserve stderr for bounded application diagnostics. Drain both streams asynchronously to avoid pipe-buffer deadlock.
4. The helper acquires the existing profile lock **before migrations or writes**, binds the actual server socket, and reports the chosen port. Do not choose a free port in Swift, close it, then ask Python to bind it.
5. Preserve Personal Tailscale's configured port policy. Do not move a configured Serve route on each launch, replace unrelated routes, or make disconnected Tailscale block local access.
6. For a normal duplicate launch, activate the existing native host. For an independent CLI/headless owner, preserve the current explicit conflict/browser behavior; do not silently attach a privileged bridge to an unknown process.
7. Extend instance state with host PID/core PID/role/protocol identity while retaining legacy fields. Legacy native `pid` semantics must point to an activatable UI process. Never remove another process's live lock or kill a PID based only on a stale file.
8. Publish readiness only after existing migration, integrity, ownership, and mandatory initialization checks complete. The ready event includes the current UI revision from `frontend.py`.
9. Host shutdown requests Uvicorn/service shutdown, waits for the helper, and releases resources. EOF on the host-owned control pipe also initiates graceful shutdown. Bound waits and report a stuck shutdown; any last-resort termination must target only the owned process tree and never silently interrupt a migration/backup. A failed app launch must not leave a new persistent service behind.
10. Keep migration/backup work visible as a distinct state. Do not treat a slow migration as a hung startup and kill it with a short universal timer.

**Protocol v1 proposal:**

```json
{"protocol":1,"kind":"hello","runtime":"pmt-core","version":"<app-version>"}
{"protocol":1,"kind":"stage","name":"migration"}
{"protocol":1,"kind":"ready","origin":"http://127.0.0.1:<bound-port>","ui_revision":"<content-hash>","profile_id":"<opaque-id>"}
{"protocol":1,"kind":"request","id":"<unique-id>","method":"shutdown","params":{}}
{"protocol":1,"kind":"result","id":"<unique-id>","ok":true}
```

Specify a maximum frame size (start with 64 KiB), bounded pending calls, version rejection, cancellation, duplicate-ID rejection, and typed error codes. Correlation IDs and timing values may be logged; credentials, cookies, paths to personal files, and raw control frames may not.

Transfer any per-launch native authorization value only through the private channel, never argv, URLs, durable state, or logs. Do not confuse it with existing provider credentials or remote-account tokens.

**Acceptance tests:** late readiness, failed migration, malformed/oversized frames, protocol mismatch, stderr flooding, parent exit, helper crash, duplicate launch, stale state, independent headless process, Tailscale offline, and clean shutdown with an in-flight save.

### Stage 2 — Define the native bridge without breaking browser/legacy hosts

**Proposed files:** `static/native-host.js`, shared protocol fixtures under `tests/fixtures/native_host/`, focused `app.js`/HTML/security updates.

Provide one `window.PMTNativeHost` adapter before `app.js` initializes. It should offer promise-based, typed operations with explicit capabilities.

| Operation | Input/result | Boundary |
| --- | --- | --- |
| `getCapabilities` | Protocol, host kind, supported operations, dialog mode | No paths, credentials, or arbitrary environment details. |
| `setWindowAppearance` | Validated theme and resolved colours | Native chrome only; does not replace canonical preferences. |
| `setApplicationIcon` | Validated background/text colours | Running Dock icon only; never modify signed resources. |
| `saveExport` | Same-origin export path → saved/cancelled/failed | No arbitrary URL download or JS-selected destination. |
| `openExternal` | User-initiated HTTPS/mailto URL → outcome | Reject file/javascript/data schemes and hidden redirects. |
| `revealFolder` | `data`, `backups`, or `logs` | Resolve an approved folder internally; never accept a raw path. |
| `installPreparedUpdate` | Opaque verified update identity → outcome | No caller-selected app path or executable. |
| Host → page commands | Settings, search, Quick Add, guarded reload/quit | Explicit action names, no dynamic code strings. |

- Keep a **pywebview compatibility adapter** for the existing five methods: `open_external`, `set_window_background`, `set_application_icon`, `save_export`, `install_update`.
- Replace all direct call sites and the `pywebviewready` initialization with the adapter. Test delayed bridge readiness and repeated initialization.
- Browser mode uses ordinary downloads/file inputs/external links. Unsupported host operations report unavailable rather than reporting false success.
- A `?desktop=macos` query flag may affect layout, but must never grant native authority.
- Add an explicit runtime bridge-transport setting. Preserve the scoped legacy eval exception only for legacy pywebview. New hosts, browser mode, and remote/Tailscale clients use `script-src 'self'`.
- Preserve normal API error envelopes and render plain localized error messages. Cancellation is not an error.
- Maintain existing same-version cache invalidation tests. Include the new adapter in content-versioned static assets.

**Acceptance:** existing packages still operate, browser exports still download, native operations no longer depend on scattered pywebview calls, and strict CSP passes for the new transport.

### Stage 3 — Implement the native Swift window and supervisor

**Proposed structure:**

```text
native/macos/
  PMTHost.xcodeproj/             App, unit-test, UI-test targets; shared schemes
  Sources/PMTHost/
    AppDelegate.swift
    MainWindowController.swift
    CoreSupervisor.swift
    NativeBridge.swift
    NavigationPolicy.swift
    NativeFileActions.swift
    AppearanceController.swift
  Tests/                        Protocol/lifecycle/validation tests
  UITests/                      Installed-artifact interaction scenarios
  Resources/                    Minimal startup/error UI and app metadata
```

Use one checked-in Xcode project with standard Apple frameworks and no new UI framework dependencies. Derive version build settings from `__init__.py`; do not maintain another version number by hand.

1. Create the AppKit window on the main actor before spawning the backend. Show a calm preparation state with a real failure/retry path; report stages, not invented percentage progress.
2. Keep file I/O, process reads, hashing, and HTTP work off the main actor. Read helper stderr continuously and redact/rotate output.
3. Restore window dimensions with the current 1360 × 880 default and 760 × 560 minimum; clamp saved positions to available screens. Test display removal, full screen, and scaling.
4. Use a real native titlebar/drag strip, including a small draggable area below the traffic lights. Web dialogs must never occupy this native region.
5. Closing the last window hides it and retains the running app/core, matching current Mac behavior. Dock activation restores it. Quit stops the owned process tree; it does not merely hide the window.
6. Implement standard App/File/Edit/View/Window/Help menus. Support standard clipboard/undo and Cmd-Q/W/H/M/comma/F; avoid double-firing existing shortcuts or stealing keys while typing.
7. Route reload/quit through existing dirty-edit protection. Hiding the window preserves open editors. A dead WebContent process must not silently report that an unsaved edit was saved.
8. Load only the exact helper origin with the supplied UI revision; handle renderer termination with a visible recoverable error.
9. Reuse authenticated remote-client compatibility only when explicitly requested and enabled. Remote pages get no privileged local bridge. The normal local launch never creates an Owner login or activates Server mode.
10. Do not implement a new persistent service, login item, or browser fallback that opens without the user's action after a host error.

**Acceptance:** native app launch/reopen/close/quit tests pass against an isolated helper; slow or failed initialization leaves a responsive window; no helper remains after normal Quit or a completed host-crash recovery.

### Stage 4 — Finish native actions, state preservation, and trust boundaries

#### WebKit bridge and navigation

Use `WKScriptMessageHandlerWithReply` for request/reply messages. Validate the sending webview, main frame, exact scheme/host/port, protocol, method, and payload on **every** call. Remove or disable privileged handlers before a navigation leaves the trusted local origin. A subframe, external site, remote server, or Tailscale page must not invoke local actions.

Replies are structured values, not interpolated executable strings. Use a fixed command dispatcher for native menu actions; never evaluate user content as code. Apple provides the [message/reply API](https://developer.apple.com/documentation/webkit/wkscriptmessagehandlerwithreply); origin enforcement remains application work.

Do not globally disable ATS, TLS validation, WebKit sandboxing, CSP, or origin checks. If a local-network exception is needed, scope it narrowly and verify it on the minimum supported OS.

#### Preferences and webview persistence

- Python's PreferenceStore remains authoritative. Swift must not independently rewrite `preferences.json` and race JS/backend updates.
- Maintain a small host-owned cache of resolved window colour, frame, and non-sensitive display options for pre-backend rendering. On readiness, canonical settings win; later appearance edits update the cache through the bridge.
- Preserve the same bundle identifier and persistent WebKit store policy. Test with a synthetic legacy store rather than copying or parsing WebKit's private database files.
- Audit existing localStorage keys: appearance, interface language, sidebar, page size, list/watching scope, and `pmt-workspace`. Rehydrate canonical options before first content paint; persist previously browser-only device options through a narrow device-UI preference API if necessary.
- Loopback ports can change, so localStorage cannot be the sole durable store for device preferences. Do not solve this by forcing one fixed port and breaking multi-instance/port behavior.
- New state must be profile-specific. Native acceptance tests must use disposable/nonpersistent web storage and isolated UserDefaults, not the installed application's defaults.
- Keep optional Keychain access behind its existing user choice. Preserve service/account identifiers and credential references; do not read a real vault, migrate it automatically, or inject credentials into JavaScript.
- Synthetic migration tests must prove settings survive before making a claim about existing webview-session persistence. If a remote session cannot be reused safely, use the existing secure handoff or explicit reauthentication; never weaken authentication.
- If an old browser-only option cannot be recovered through supported APIs, identify that specific limitation before shipping. Do not claim complete browser-profile migration or copy WebKit's internal storage files to hide the gap.

Apple distinguishes [persistent and nonpersistent website data stores](https://developer.apple.com/documentation/webkit/wkwebsitedatastore). Use APIs available on the declared deployment target; a newer profile-store API must be availability-guarded, not a silent minimum-OS increase.

#### Native save/open actions

- Implement `NSSavePanel` and WKUIDelegate file-open panels so existing import forms continue receiving normal browser File objects.
- Support CSV, JSON, Markdown, Obsidian ZIP, Everything archive, and collection exports. Handle zero-byte/error responses as failures.
- Export URLs must remain on the approved origin and export route. Disable cross-origin redirects; forward only applicable cookies/authorization to that origin.
- Sanitize suggested filenames; stream large output to a temporary sibling file, then atomically replace the selected destination. Keep existing files unchanged on cancellation or interrupted download.
- The page receives completion only after the file is committed. Cancellation restores controls without a success toast.
- Native reveal/open operations accept approved kinds or safe URL schemes, never arbitrary paths/commands.
- Keep import preview, validation, duplicate handling, and apply logic in Python. Swift does not parse media files or invent import rules.

#### Appearance and dialogs

Port the existing background-strength calculation and verify it against Python/JS fixtures for light/dark/system modes. Custom full background colour must remain exact; vibrancy must not wash it out. Respect Reduce Transparency/Reduce Motion and retain readable text.

Draw the temporary Dock monogram with AppKit/Core Graphics; keep packaged icon resources unchanged.

Use a capability such as `dialogMode: "browser-modal"` for the Swift host. Restore standard `showModal()` only after nested dialog, confirmation, tooltip, popover, focus, Escape, and drag tests pass. Keep the managed stack for legacy hosts that still need it. Do not remove all WebKit paint workarounds because the wrapper language changed.

**Acceptance:** downloads never replace the application page; settings and appearance survive reopening; foreign-frame bridge calls fail; unsaved edits survive hide/reopen; native titlebar stays draggable with every modal combination.

### Stage 5 — Optimize measured backend costs

Work in short measured changes; keep each optimization independently reversible.

1. **Import path:** profile interpreter/app imports. Delay only expensive work shown on the startup path. Moving an import must preserve first-use errors and packaged dependency collection.
2. **Database setup:** evaluate reusing a validated engine/connection for revision checks. Preserve explicit URLs, SQLite/PostgreSQL behavior, backup-before-migration, integrity checks, and disposal on failure.
3. **Taxonomy refresh:** current startup iterates the catalog and synchronizes external identities. Introduce a version/dirty-work mechanism only after tests cover classification changes, taxonomy changes, and missing identity repair. A taxonomy-version match alone is not sufficient to skip everything.
4. **Deferred work:** begin nonessential enrichment/maintenance after initial readiness when safe, preserving durable leases, job coalescing, cancellation, and existing metadata results. Migrations, auth/ownership setup, and correctness-critical work stay ahead of editable readiness.
5. **Foreground scheduling:** retain the current provider lanes, bounded caches, coalescing, and fairness. Metadata filling must not monopolize foreground search or page traversal.
6. **Blocking image work:** measure decode/resize/palette CPU time on the event loop. If needed, move bounded work to a small worker pool with cancellation and queue limits; do not create an unbounded thread/task queue.
7. **Database queries:** inspect representative plans and serialization before adding indexes or caches. The wrapper project should normally require no new migration; propose any index/schema change with a separate migration/rollback test.
8. **Durability:** retain WAL, foreign keys, busy timeout, backup semantics, and current synchronous policy. Do not introduce `NORMAL`, large mmap, or large per-connection caches as default tuning.
9. **Dependencies:** trim UI-only packages from the helper, retaining image/auth/keyring dependencies that remain used. Do not replace working provider or image logic with separate Mac implementations.

**Acceptance:** attributable improvement in the selected startup/foreground metric, identical synthetic tracking data, unchanged metadata/source semantics, and bounded idle work.

### Stage 6 — Optimize shared rendering and input paths

1. Profile native WKWebView, then use Playwright WebKit/Chromium to identify shared regressions. Do not assume Playwright WebKit is the same OS WebKit build.
2. Instrument DOM creation/commit, layout, first image, all visible images, paint, and input separately.
3. Inspect full-card redraws, localization MutationObserver work, repeated event attachment, forced layout, and nested blur layers. Fix the demonstrated bottleneck across Screen/Music/Books.
4. Reuse existing navigation generations and targeted tile updates. A late metadata response must not restore a previous page, erase edits, hide pagination, or reset workspace selection.
5. Preserve current visible-first loading and artwork fallback behavior. Music/Books already have lazy/async decoding, bounded cover caches, and adjacent-page warming.
6. Do not eagerly load every cover, increase cache ceilings without evidence, add service workers, or add a second native image cache.
7. Reduce redundant compositing layers while preserving the chosen transparency and artwork appearance. Native vibrancy is optional chrome treatment, not a replacement for artwork-specific web overlays.
8. Keep filter/search focus, scroll position, keyboard use, reduced-motion behavior, and long multilingual labels intact.
9. If an optimization does not improve the measured problem, revert it rather than keeping speculative complexity.

**Acceptance:** repeated navigation/search/dialog scenarios pass in all three workspaces; current performance budgets are met or improved without increased request/cache growth.

### Stage 7 — Assemble, sign, and validate the Mac distribution

**Proposed additions:** `packaging/native-core.spec`, `scripts/build_macos_native.sh`, and a native artifact verifier. Retain the original desktop spec until replacement support is established.

1. Build a console-capable, headless one-folder helper from `native_core_entry.py`. Do not install the full desktop extra just to obtain keyring; introduce a small explicit native-core dependency extra if needed.
2. Preserve static files, locales, Alembic migrations, distribution manifest, and importlib metadata. Exclude development tools, Flow, tests, personal files, and advanced recommendation dependencies.
3. Assemble the Swift app with the helper and libraries using code/resource locations compatible with Apple bundle rules. Audit Mach-O architectures, load paths, symlinks, Python extension modules, and read-only resources.
4. Keep bundle identity, product name, artifact naming, and the single version source. Provide an explicit validated app-bundle context to the helper; do not depend solely on Python's executable being the outer app executable.
5. Resolve default runtime paths through existing Python logic, including legacy product directories. Pass `--data-dir` only for explicit alternate/test profiles.
6. Build a private preview with a distinct development identity or isolated launch mode so it cannot collide with the installed app's webview/defaults. Final compatibility testing uses the production identity in an isolated OS account or equivalent isolated environment.
7. Add native CI build/unit/UI checks alongside the existing Python, browser, launcher, Docker, PostgreSQL, dependency, and package-boundary jobs.
8. Preserve the functional CLI interface. The new app executable forwards supported maintenance flags to the helper with exact exit codes/output and no window; CLI behavior must not accidentally start a second UI.
9. Produce a DMG with the Applications shortcut and a ZIP preserving executable modes/symlinks. Validate the exact archived/downloaded artifact, not just a build-directory executable.

#### Updates

Continue using Python's release lookup, asset selection, checksum, version, and bundle validation initially. Adapt the installer boundary rather than implementing a competing update system.

- Keep **Open the Release** working.
- Unsigned/ad-hoc or Gatekeeper-unapproved builds continue to disable **Download in App**.
- The host requests an opaque verified staging result over the private control channel; JavaScript cannot supply replacement paths.
- A replacement helper must wait for both the host and its owned core to exit before replacing the bundle. The existing single-PID wait is insufficient for this architecture.
- Preserve safe extraction, architecture/version/bundle validation, atomic replacement, and rollback. Verify both running and incoming distribution identity, including signing identity continuity when signed.
- Do not auto-reopen an old binary against a database migrated beyond its compatibility. A host-only release should avoid schema changes; restore a verified backup if a later migration requires rollback.
- Keep recovery app copies compressed/outside Applications so they do not create duplicate Dock/Spotlight entries.
- No self-update or installation against the user's real app during automated testing.

#### Signing

Sign embedded libraries/helpers explicitly before the outer app, with only necessary entitlements. Verify signatures deeply afterward. Retain optional notarization/stapling when configured; do not access or create signing credentials during implementation without authorization.

Do not add sandbox/App Store conversion to this phase; it would change file/network/child-process behavior. Do not claim Gatekeeper acceptance from an ad-hoc signature. See Apple's [distribution-signing guidance](https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac/).

**Acceptance:** runnable isolated Mac artifact, current UI revision, working CLI and native exports, clean shutdown, no private content, and truthful signing/update availability.

### Stage 8 — Native acceptance and manual-test candidate

Run the matrix in section 7 against the assembled app and mounted DMG. Verify actual rendered interactions, not only imports or HTTP health.

Then:

1. Produce the candidate artifacts and a short actual-results summary in the normal task response.
2. Record which OS versions, signing paths, and hardware scenarios were not exercised.
3. Provide the exact test-app location and how to quit it. Use a synthetic library by default.
4. Do not replace `/Applications/Personal Media Tracker.app`, mutate its library, push, tag, or publish unless specifically requested.
5. When a live upgrade test is requested, first prepare a verified consistent backup and recovery package, close the existing app cleanly, install one canonical app, and verify that it opens the existing library.
6. Do not automatically start metadata fill, correct artists, change provider links, or import records during an installation test.
7. Switch the public Mac packaging default only after acceptance. Keep the old builder as a developer fallback initially; do not ship two competing Mac apps in one download.

**Acceptance:** the user can test a complete native candidate, measured improvements are real, and rollback has been rehearsed on disposable data.

### Stage 9 — Optional embedded CPython evaluation

This is not a prerequisite for the initial native Mac candidate.

Build a second helper variant from a pinned, checksum-verified relocatable CPython distribution plus locked wheels. Compare it against the headless PyInstaller helper with the same code, dependencies, fixture, native host, and optimization settings.

Check importlib resources, Alembic, Pillow, authentication libraries, keyring compatibility, relocatable dylibs, licenses, signature compatibility, read-only installation, offline startup, and vulnerability-update maintenance. No system Python, developer checkout, pip download, or network bootstrap may be required on the user's machine.

Use isolated interpreter configuration and sanitized runtime environment. Keep bytecode caches out of signed resources; do not use stripping or optimization flags that change required program behavior.

Adopt only if startup/footprint or maintenance benefits are material, reproducible, and worth a second packaging change. Otherwise retain the verified helper and close this experiment.

### Stage 10 — Windows diagnostics and a native WebView2 host

The preferred initial host is **C++/Win32 + WebView2**, built with a small CMake/MSBuild project. This avoids both Python.NET and a new full managed UI runtime. If measured maintenance constraints justify C# instead, record the tradeoff before changing the choice.

1. Capture the current failure using the bounded diagnostic sequence in [the existing diagnostic plan](WINDOWS_LINUX_DIAGNOSTIC_CAPTURE_PLAN.md). Verify the exact archive/version/hash and selected GUI backend first.
2. Reuse protocol v1, origin rules, synthetic fixtures, API/UI, and headless-core packaging.
3. Implement a standard-user host, per-profile instance activation, HWND/DPI handling, file panels, safe external links, and a writable per-user WebView2 data directory.
4. Supervise the owned helper with a Windows Job Object and graceful shutdown, ensuring child cleanup after host failure. Follow Windows close/quit conventions rather than copying Mac close-to-hide behavior without a product requirement.
5. Detect the WebView2 Evergreen Runtime; do not assume Windows guarantees its presence. Offer the official prerequisite installation path with clear user action and an offline option. Do not silently download it.
6. Use JSON web messages, verify sender origin, reject foreign frames/navigation, and avoid generic COM host-object exposure.
7. Test Windows 11 x64 on real hardware, including 100/150/200% scaling, Unicode/spaced paths, no development runtimes installed, offline startup, exports/imports, and process cleanup. Expand older Windows support only when tested and supported by the chosen runtime.
8. Preserve browser/Docker alternatives and the known-broken legacy-build notice until the replacement artifact passes actual-device acceptance.

Microsoft documents [Evergreen deployment](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/evergreen-vs-fixed-version) and [WebView2 security boundaries](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/security). Shared runtime storage savings do not mean the browser runtime has no resource cost.

### Stage 11 — Linux diagnostics and a native WebKitGTK host

The preferred initial host is **C + GTK4/WebKitGTK 6.0**, using Meson and distribution-provided libraries. Avoid adding Rust or another application framework solely to create a thin host.

1. Capture the existing failure before declaring the renderer replaced or repaired. Correlate display server, scaling, graphics/runtime, and the operation that crashes.
2. Target a specific first environment, initially Ubuntu 24.04 x64; do not claim a universal self-contained Linux tarball.
3. Reuse the headless core, protocol, single-instance ownership, bridge fixtures, and shared UI.
4. Use GTK application activation, asynchronous dialogs, safe export writes, and explicit helper process supervision. Parent-pipe EOF must release the owned helper/lock.
5. Preserve XDG directories, per-user installation, desktop-file/icon integration, and root refusal.
6. Declare required GTK/WebKitGTK dependencies and minimum versions. Detect missing prerequisites with clear setup instructions; do not disable sandboxing or force software rendering globally as a fix.
7. Test Wayland and X11, multiple scaling levels, available graphics paths, Unicode filenames, window/dialog positioning, rapid search, downloads, and close/quit behavior.
8. Retain browser/Docker as the supported fallback. Consider Flatpak only after the host works, with explicit filesystem/portal/subprocess testing; do not introduce it during the initial Mac work.
9. Keep the legacy native warning until real-device results establish a supported replacement.

WebKit's [GTK4 migration reference](https://github.com/WebKit/WebKit/blob/main/Source/WebKit/gtk/migrating-to-webkitgtk-6.0.md) identifies the GTK4/libsoup3 API family. Availability and packaging still need validation on each supported distribution.

## 6. Performance budgets and decision rules

Initial targets below are **proposed acceptance budgets**, not measurements or promised speedups. Stage 0 records the reference machine, variance, and whether each target is reasonable.

| Measurement | Candidate requirement |
| --- | --- |
| First native window | Target p95 ≤ 250 ms after app process entry, reported separately from OS launch/Gatekeeper work. |
| Actual library interactivity | No regression beyond measured noise; target ≥ 15% improvement where startup profiling identifies meaningful work. |
| Warm page API | Preserve the existing local p95 reference of < 100 ms. |
| Card insertion | Preserve the existing local reference of < 250 ms. |
| Warm visible artwork | Preserve the existing local reference of < 350 ms; report uncached/provider time separately. |
| Search, navigation, dialogs | No p95 regression above 10% outside measured noise; improve the specific observed slow scenario. |
| Idle CPU / wakeups | No recurring health poll after readiness; no busy-loop IPC or new background maintenance. |
| Memory | Measure host + helper + associated WebContent/network/GPU processes; investigate > 10% steady-state growth. |
| Storage | Report compressed package, installed bundle, and bounded cache separately; exclude neither Python nor shared webview costs from discussion. |
| Cache / provider work | Preserve current limits and cancellation; faster appearance must not come from crawling the whole library. |
| Stability | Repeated open/close and navigation runs show no growing process count, retained webviews, or unbounded memory/FD growth. |

Measure native physical footprint where tooling supports it. Summed RSS can double-count shared pages; label it honestly rather than calling it total physical RAM saved.

The performance exit condition requires at least one meaningful **actual readiness or interaction** improvement beyond observed variance, alongside correct native behavior. If only first-window timing improves, report that limitation and keep optimizing before presenting this as a general performance upgrade.

## 7. Verification matrix

| Area | Required scenarios | Evidence |
| --- | --- | --- |
| Fresh startup | Empty/500/5,000-entry profiles; slow or unavailable network | Timings plus visible native readiness. |
| Upgrade | Synthetic v3.2.0 + legacy directory; changed port; same-version UI rebuild | Record/preferences/artwork preservation; new content revision. |
| Data ownership | Old app running, new app running, CLI owner, stale state, two profiles | One writer per profile; correct activation; no lock theft. |
| Shutdown | Cmd-Q, close/hide, Dock reopen, helper failure, host crash, sleep/wake | Correct lifecycle and no orphan after graceful cleanup. |
| Edits | No-change save, pending/failed save, source change, nested confirmation, hide/reopen | Persisted values and preserved unsaved drafts. |
| Files | Every export type; import previews; cancel, Unicode path, permission failure, partial transfer | Actual file content/round trip; page remains open. |
| Appearance | Light/dark/system, accents, strength extremes, glass, backgrounds, artwork reveal | Native screenshots and interaction checks across workspaces. |
| Window/UI | Narrow/wide/full screen, display removal, modal dragging, tooltip dismissal | Rendered native behavior, not source assertions. |
| Security | Foreign origin/frame, malformed bridge input, redirects, forbidden paths/schemes, wrong helper | Explicit rejection; no credentials in output; strict new-host CSP. |
| Browser/Tailscale | Browser downloads, offline tailnet, existing route, independent remote client | Normal web behavior; remote requests cannot access the native bridge. |
| Packaging | Installed layout, mounted DMG, ZIP extraction, no checkout/Python present | Exact-artifact launch, dependency inventory, signature truthfulness. |
| Updates | Wrong hash/version/identity, malformed ZIP, cancellation, unsigned host, process-tree shutdown | Safe refusal or verified staged replacement/rollback on synthetic setup. |
| Windows/Linux | Real machine GUI/search/export checks for new hosts | Support remains unclaimed until these pass. |

### Existing commands to reuse

These are **future implementation validation commands**, not checks claimed as run while writing this plan. Use existing dependencies; do not automatically download browsers or models.

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/test_release_security_and_runtime.py tests/test_frontend_updates.py
uv run pytest tests/test_backups_secrets_updates.py tests/test_tailscale_access.py
uv run pytest tests/test_migrations_and_isolation.py tests/test_collection_optimization.py
uv run python scripts/benchmark_local.py
uv run python scripts/benchmark_local.py --collections-only --browser chromium --output metrics.json
uv run python scripts/benchmark_local.py --collections-only --browser webkit --output metrics-webkit.json
uv run python scripts/verify_standard_distribution.py
```

Also run focused native-bridge/lifecycle tests added by this work. Run the full Python/browser suite and existing release checks after integration, rather than repeating every expensive gate after every small change. Include PostgreSQL checks if shared database initialization changes, even though the Mac desktop uses SQLite.

On macOS, run `bash scripts/test_macos_native.sh` for Swift tests. This supplies the active Command Line Tools framework paths to the generated SwiftPM runner when needed and rejects a zero-test success; CI and release builds use the same command.

The new Xcode project must expose shared unit/UI-test schemes runnable by `xcodebuild test`. The assembled app must support the existing `--smoke-test --data-dir <disposable-directory>` path, plus a separate native-window smoke scenario. An HTTP-only smoke test is not native acceptance.

If a host platform, old macOS version, signing path, or GUI automation is unavailable, report it as **not tested**, not passed.

## 8. Flow and developer workflow

The existing `project-flow.toml` is a configured **web** adapter using disposable source copies. Keep it working; do not convert the one preview command into a native-only launcher.

- Include new shared JS/config assets and relevant source files in copied previews.
- Add appropriate project checks when implementing; current `[project]` has no explicit checks list.
- Keep synthetic data/writes under `PROJECT_FLOW_DATA`; never attach the installed library.
- Reuse current page/action identifiers, adding only key bridge/error controls. Personal evidence remains private.
- Verify one page/dialog capture with **Open test app** after shared UI changes, then stop test services.
- Native titlebar, Dock, save-panel, signing, and process-lifecycle checks require native UI tests/manual evidence. A successful browser capture cannot prove them.
- Do not introduce a production Flow SDK or per-element registration, and do not ship local tooling/evidence.
- No model is required to run the native app or these checks.

## 9. Safe handoff for implementation

Begin with stages **0–2**, preserving the current desktop package as the comparator. Continue through **3–8** to finish the usable Mac candidate. Do not call the work complete at the skeleton-window stage.

For every stage:

1. Inspect the relevant current source and adapt this plan if implementation has moved.
2. Make focused changes, add behavior regressions, and run the checks that exercise the changed boundary.
3. Record only actual results; explain material performance or compatibility gaps.
4. Preserve unrelated work and keep all development writes in disposable profiles.
5. Do not install over the personal app, commit, push, or publish without the user's explicit instruction.

There is no requirement to create additional agent instructions, historical summaries, or a new plan per stage. Update existing build/performance documentation when behavior actually changes.

## 10. Planning validation performed on 2026-12-03

- Inspected current launcher, runtime paths, bridge call sites, frontend cache identity, lifecycle, migrations, taxonomy, preferences, updater, packaging, tests, and CI definitions.
- Confirmed the GitHub latest release is `v3.2.0` and public `main` resolves to `3ce9f8c`.
- Read the supplied LocalDev continuity. No `.localdev/runtime/sessions/` directory is present in this checkout; no historical-session scan was performed.
- Read the workflow profile. `.localdev/config.toml` has no configured quick/full validation commands.
- Ran `localdev-mlx flow doctor --project .`: exit 0; v0.7.2, configured web adapter, sample mode stopped, browser extra/image support available.
- Consulted primary Apple, PyInstaller, SQLite, Microsoft, and WebKit references linked above.
- No runtime code was changed; no application tests, performance benchmarks, native builds, installation, or live-data checks were run for this planning-only task.
