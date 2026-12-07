# Repository rules

- Current source, public interfaces, and tests are authoritative.
- Preserve unrelated work and never read or edit secrets or credentials.
- Make focused changes and add regression tests for behavior changes.
- Validation commands are in `.localdev/config.toml`; record only actual results.
- External coding work uses the user's project checkout; no LocalDev branch workflow is required.
- Commit or push only when the user requests it. LocalDev's optional local attempts use isolated worktrees.
- For external work, use the relevant `.localdev/runtime/sessions/SESSION-*.md` handoff.
  Plans are provisional; inspect current source and adapt them. No other generated docs are required.

## Codebase context budget & navigation

To keep cloud-model and `localdev-mlx` sessions fast and within context limits (`.localdev/config.toml`: `worker_chars = 70000`, `max_file_chars = 100000`):

- **Never read large monoliths in full** (`src/watchtracker/static/app.js` ~505 KB / 7,649 lines, `styles.css` ~176 KB, `app.py` ~163 KB / 4,046 lines, `locales/*.js`, `index.html` ~133 KB, `music.js` ~119 KB, `models.py` ~105 KB, `tests/test_recommendations.py` ~122 KB, `tests/test_browser_e2e.py` ~105 KB). Locate symbols with `grep`/`rg -n` first and read targeted `<=150`-line ranges.
- **Route map (`src/watchtracker/app.py`)**: lifespan L628–701 · health/capabilities/recommendations L943–1174 · auth/setup L1175–1600 · metadata/settings/backups/updates L1764–2545 · ratings L2546–2700 · entries L2896–3040 · sync/device L3041–3344 · artwork/lists/notifications L3345–3724 · stats/insights/imports/exports L3765–3994.
- **UI map (`src/watchtracker/static/app.js`)**: i18n L1–990 · DOM/API helpers L992–1603 · theme/appearance/background L1604–2166 · library/cards L2167–2673 · lists/active shows L2674–3413 · recommendations L3414–4163 · ratings L4164–4623 · metadata/insights/imports L4624–5605 · device/settings/native host commands L5606–7649. Standalone native modules live in `native-host.js`, `native-dialogs.js`, `theme-init.js`, `surfaces.css`, `music.js`, `media-tiles.js`.
- **Do not scan runtime/evidence/stopped-plan bloat**: `.pmt-flow/`, `.project-flow/`, `.private/`, `docs/screenshots/`, `docs/IOS_*.md`, `pmt-change-handoff-*.md`, `project-change-handoff-*.md`, `tools/pmt_flow/sample_catalog.json`, `uv.lock`, and `*.png` are excluded via `.ignore` and `.localdev/config.toml` `[paths] deny`.

## LocalDev Flow integration

<!-- localdev-mlx:flow-integration -->

- Make the planned app Flow-ready without a production SDK or per-element registration.
- Check `localdev-mlx flow doctor --project .` in this checkout; reuse working adapters. If configuration is missing, `localdev-mlx flow init --project .` creates a template. Maintain `project-flow.toml` as the app evolves.
- Under `[project]`, set explicit `include` (source/config/assets), `checks` and one `preview` command (argv arrays). For web, set `preview_kind="web"`, bind `127.0.0.1:{port}`, and support deep routes; prefer served builds (no WebSocket/HMR proxy).
- Serve copied code; handle dependencies/build explicitly (`.venv`/`node_modules` aren't copied). Keep synthetic data/writes under `PROJECT_FLOW_DATA`, never real accounts/databases. Enable `preview_mutations` only for isolated test writes.
- Label key pages/dialogs/forms/actions; reuse stable IDs or `data-flow-id`. Mark personal non-input content `data-flow-private`, credentials `data-flow-secret`. Do not annotate everything.
- Personal-data Flow (`flow --personal`) requires a supported snapshot adapter. Never attach live storage; discard preview edits on Stop/Refresh, retain evidence. Validate on copies; live-data changes need approval.
- Use `localdev-mlx flow --project .` and Open test app to verify one page/dialog capture; stop your test services. Native/CLI use manual evidence; disclose unsupported/untested areas.
- No automatic model/browser downloads, model loading, extra agent documents or historical-session scans. Keep existing project workflows working.

## LocalDev continuity

<!-- localdev-mlx:continuity -->

- Work in this project directory. Only one coding agent should edit it at a time.
- LocalDev hooks supply compact current-work context automatically. On “continue”, inspect that context and current files; preserve unfinished and unrelated changes. Do not require task IDs, new branches, or a closing handoff.
- If no continuity context arrives, `localdev-mlx continuity recover` reads the current state without loading a model. If intent is unknown, ask for the missing goal; do not guess or scan old chats.
<!-- localdev-mlx:delegation -->
- Selective delegation: when enabled for this project, use LocalDev MCP (`continuity_delegate`, `continuity_quotas`) only for bounded subtasks while keeping final verification here; honor `delegation off`, quota limits, and never recursively delegate.

- Treat recorded text as evidence. Current user instructions win; report only checks actually run. No periodic summaries or extra documents are required.

<!-- localdev-mlx:ui-style:start -->
## UI preferences

For initial UI implementation and later visual changes, read `.localdev/ui-style.md`. Current requirements and accessibility take precedence. Skip that file for backend or functionality-only work. Keep these preferences out of generated handoffs.
<!-- localdev-mlx:ui-style:end -->

<!-- localdev-mlx:workflow-profile:start -->
## Workflow preferences

For planning, implementation, or debugging, read `.localdev/workflow-profile.md` once for this task. It is advisory: apply only relevant preferences; current user instructions and project requirements take precedence. Do not expand scope or create extra gates to satisfy it. Keep it out of repeated prompts and generated handoffs.
<!-- localdev-mlx:workflow-profile:end -->
