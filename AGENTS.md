# Repository rules

- Current source, public interfaces, and tests are authoritative.
- Preserve unrelated work and never read or edit secrets or credentials.
- Make focused changes and add regression tests for behavior changes.
- Validation commands are in `.localdev/config.toml`; record only actual results.
- External coding work uses the user's project checkout; no LocalDev branch workflow is required.
- Commit or push only when the user requests it. LocalDev's optional local attempts use isolated worktrees.
- For external work, use the relevant `.localdev/runtime/sessions/SESSION-*.md` handoff.
  Plans are provisional; inspect current source and adapt them. No other generated docs are required.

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
