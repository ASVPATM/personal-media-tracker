"""Stage 2 regression tests for the unified PMTNativeHost bridge and strict CSP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from watchtracker.app import create_app

ROOT = Path(__file__).resolve().parents[1]
NATIVE_HOST_JS = ROOT / "src" / "watchtracker" / "static" / "native-host.js"
BRIDGE_FIXTURE = ROOT / "tests" / "fixtures" / "native_host" / "bridge_contract.json"


def test_native_bridge_transport_controls_strict_csp(settings, app):
    legacy_settings = settings.model_copy(
        update={
            "native_actions": True,
            "native_bridge_transport": "pywebview",
            "access_mode": "local",
        }
    )
    legacy_app = create_app(
        legacy_settings,
        metadata_service=app.state.metadata,
        secret_store=app.state.secrets,
    )
    with TestClient(legacy_app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as c:
        assert "'unsafe-eval'" in c.get("/").headers["content-security-policy"]

    native_settings = settings.model_copy(
        update={
            "native_actions": True,
            "native_bridge_transport": "native_host",
            "access_mode": "local",
        }
    )
    native_app = create_app(
        native_settings,
        metadata_service=app.state.metadata,
        secret_store=app.state.secrets,
    )
    with TestClient(native_app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as c:
        csp = c.get("/").headers["content-security-policy"]
        assert "script-src 'self'" in csp
        assert "'unsafe-eval'" not in csp


def test_native_host_adapter_contract_fallbacks_and_validation():
    playwright_api = pytest.importorskip("playwright.sync_api")
    contract = json.loads(BRIDGE_FIXTURE.read_text(encoding="utf-8"))

    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            # 1. Browser mode: ?desktop=macos must not grant native authority.
            page = browser.new_page()
            page.route(
                "http://127.0.0.1:41234/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="<!doctype html><html><body></body></html>",
                ),
            )
            page.goto("http://127.0.0.1:41234/?desktop=macos")
            page.add_script_tag(path=str(NATIVE_HOST_JS))
            browser_caps = page.evaluate(
                """async () => {
                  const caps = await window.PMTNativeHost.getCapabilities();
                  const appearance = await window.PMTNativeHost.setWindowAppearance({backgroundColor: '#111111'});
                  const folder = await window.PMTNativeHost.revealFolder('data');
                  return {available: window.PMTNativeHost.isAvailable(), caps, appearance, folder};
                }"""
            )
            assert browser_caps["available"] is False
            assert browser_caps["caps"]["hostKind"] == "browser"
            assert browser_caps["caps"]["nativeActions"] is False
            assert browser_caps["caps"]["supportedOperations"] == []
            assert browser_caps["appearance"]["status"] == "unavailable"
            assert browser_caps["folder"]["status"] == "unavailable"

            # 2. Delayed pywebview readiness & repeated whenReady deduplication.
            pywebview_result = page.evaluate(
                """async () => {
                  let readyCount = 0;
                  const calls = [];
                  window.PMTNativeHost.whenReady(() => { readyCount += 1; });
                  window.PMTNativeHost.whenReady(() => { readyCount += 1; });
                  window.pywebview = {
                    api: {
                      set_window_background: async color => { calls.push(['bg', color]); return true; },
                      set_application_icon: async (bg, fg) => { calls.push(['icon', bg, fg]); return true; },
                      save_export: async url => { calls.push(['save', url]); return false; },
                      open_external: async url => { calls.push(['ext', url]); return true; },
                      install_update: async () => { calls.push(['update']); return true; },
                    }
                  };
                  window.dispatchEvent(new Event('pywebviewready'));
                  window.dispatchEvent(new Event('pywebviewready'));
                  await new Promise(resolve => setTimeout(resolve, 10));
                  const caps = await window.PMTNativeHost.getCapabilities({refresh: true});
                  const bg = await window.PMTNativeHost.setWindowAppearance({backgroundColor: '#123456'});
                  const icon = await window.PMTNativeHost.setApplicationIcon({backgroundColor: '#111010', textColor: '#24cd09'});
                  const cancelled = await window.PMTNativeHost.saveExport('/api/exports/watch-log.csv');
                  const ext = await window.PMTNativeHost.openExternal('https://github.com/ASVPATM/personal-media-tracker');
                  const upd = await window.PMTNativeHost.installPreparedUpdate();
                  return {readyCount, caps, bg, icon, cancelled, ext, upd, calls};
                }"""
            )
            assert pywebview_result["readyCount"] == 2
            assert pywebview_result["caps"]["hostKind"] == "legacy-pywebview"
            assert pywebview_result["caps"]["dialogMode"] == "managed-nonmodal"
            assert pywebview_result["bg"]["status"] == "applied"
            assert pywebview_result["icon"]["status"] == "applied"
            assert pywebview_result["cancelled"]["status"] == "cancelled"
            assert pywebview_result["ext"]["status"] == "opened"
            assert pywebview_result["upd"]["status"] == "installing"

            # 3. Native WebKit host contract & input validation.
            page2 = browser.new_page()
            page2.route(
                "http://127.0.0.1:41235/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="<!doctype html><html><body></body></html>",
                ),
            )
            page2.goto("http://127.0.0.1:41235/?desktop=macos")
            page2.add_script_tag(path=str(NATIVE_HOST_JS))
            webkit_result = page2.evaluate(
                """async fixture => {
                  const posted = [];
                  window.webkit = {
                    messageHandlers: {
                      pmtHost: {
                        postMessage: async message => {
                          posted.push(message);
                          if (message.method === 'getCapabilities') {
                            return {
                              ok: true,
                              result: {
                                hostKind: 'macos-swift',
                                nativeActions: true,
                                dialogMode: 'browser-modal',
                                supportedOperations: fixture.valid_operations.map(op => op.method).filter(m => m !== 'getCapabilities')
                              }
                            };
                          }
                          return {ok: true, status: 'ok', method: message.method};
                        }
                      }
                    }
                  };
                  const caps = await window.PMTNativeHost.getCapabilities({refresh: true});
                  const invalidResults = [];
                  for (const item of fixture.rejected_inputs) {
                    let res;
                    if (item.method === 'setWindowAppearance') res = await window.PMTNativeHost.setWindowAppearance(item.payload);
                    else if (item.method === 'saveExport') res = await window.PMTNativeHost.saveExport(item.payload.path);
                    else if (item.method === 'openExternal') res = await window.PMTNativeHost.openExternal(item.payload.url);
                    else if (item.method === 'revealFolder') res = await window.PMTNativeHost.revealFolder(item.payload.kind);
                    invalidResults.push({method: item.method, code: res.error?.code, ok: res.ok});
                  }
                  const validResults = [];
                  for (const item of fixture.valid_operations) {
                    let res;
                    if (item.method === 'getCapabilities') res = await window.PMTNativeHost.getCapabilities();
                    else if (item.method === 'setWindowAppearance') res = await window.PMTNativeHost.setWindowAppearance(item.payload);
                    else if (item.method === 'setApplicationIcon') res = await window.PMTNativeHost.setApplicationIcon(item.payload);
                    else if (item.method === 'saveExport') res = await window.PMTNativeHost.saveExport(item.payload.path);
                    else if (item.method === 'openExternal') res = await window.PMTNativeHost.openExternal(item.payload.url);
                    else if (item.method === 'revealFolder') res = await window.PMTNativeHost.revealFolder(item.payload.kind);
                    else if (item.method === 'installPreparedUpdate') res = await window.PMTNativeHost.installPreparedUpdate(item.payload.updateId);
                    validResults.push({method: item.method, ok: res.ok ?? true});
                  }
                  const receivedCmds = [];
                  const unsubSync = window.PMTNativeHost.onHostCommand(cmd => receivedCmds.push(cmd.action));
                  const allowedOutcomes = fixture.allowed_host_commands.map(action => window.PMTNativeHost.dispatchHostCommand({action}).status || 'ok');
                  const rejectedOutcomes = fixture.rejected_host_commands.map(action => window.PMTNativeHost.dispatchHostCommand({action}).status);
                  unsubSync();
                  const unsubAsync = window.PMTNativeHost.onHostCommand(async cmd => cmd.action !== 'guardedQuit');
                  const asyncAllowed = await window.PMTNativeHost.dispatchHostCommandAsync({action: 'guardedReload'});
                  const asyncBlocked = await window.PMTNativeHost.dispatchHostCommandAsync({action: 'guardedQuit'});
                  unsubAsync();
                  return {caps, invalidResults, validResults, postedCount: posted.length, receivedCmds, allowedOutcomes, rejectedOutcomes, asyncAllowed, asyncBlocked};
                }""",
                contract,
            )
            assert webkit_result["caps"]["hostKind"] == "macos-swift"
            assert webkit_result["caps"]["dialogMode"] == "browser-modal"
            assert webkit_result["asyncAllowed"] is True
            assert webkit_result["asyncBlocked"] is False
            for expected, actual in zip(
                contract["rejected_inputs"], webkit_result["invalidResults"], strict=True
            ):
                assert actual["ok"] is False
                assert actual["code"] == expected["error_code"]
            assert all(item["ok"] is True for item in webkit_result["validResults"])
            assert webkit_result["receivedCmds"] == contract["allowed_host_commands"]
            assert all(
                status in {"rejected", "invalid"}
                for status in webkit_result["rejectedOutcomes"]
            )
        finally:
            browser.close()


def test_device_ui_preferences_persist_and_stay_local(client):
    from watchtracker.services.preferences import (
        LOCAL_PREFERENCE_KEYS,
        PORTABLE_PREFERENCE_KEYS,
    )

    for key in ("page_size", "watching_scope", "list_scope", "workspace"):
        assert key in LOCAL_PREFERENCE_KEYS
        assert key not in PORTABLE_PREFERENCE_KEYS

    response = client.put(
        "/api/settings/general",
        json={
            "page_size": 48,
            "watching_scope": "rewatching",
            "list_scope": "shared",
            "workspace": "books",
        },
    )
    assert response.status_code == 200
    general = client.get("/api/settings/general").json()
    assert general["page_size"] == 48
    assert general["watching_scope"] == "rewatching"
    assert general["list_scope"] == "shared"
    assert general["workspace"] == "books"
    assert client.put("/api/settings/general", json={"page_size": 50}).status_code == 422
    assert client.put("/api/settings/general", json={"workspace": "games"}).status_code == 422


def test_macos_swift_modal_dialogs_and_host_commands_stay_clickable(settings, app):
    playwright_api = pytest.importorskip("playwright.sync_api")
    from watchtracker.desktop_runtime import ServerController

    native_settings = settings.model_copy(
        update={
            "native_actions": True,
            "native_bridge_transport": "native_host",
            "access_mode": "local",
        }
    )
    native_app = create_app(
        native_settings,
        metadata_service=app.state.metadata,
        secret_store=app.state.secrets,
    )
    init_script = """
    window.webkit = {
      messageHandlers: {
        pmtHost: {
          postMessage: async (msg) => {
            if (msg && msg.method === 'getCapabilities') {
              return {
                ok: true,
                result: {
                  protocol: 1,
                  hostKind: 'macos-swift',
                  nativeActions: true,
                  dialogMode: 'browser-modal',
                  supportedOperations: [
                    'getCapabilities', 'setWindowAppearance', 'setApplicationIcon',
                    'saveExport', 'openExternal', 'revealFolder', 'installPreparedUpdate'
                  ]
                }
              };
            }
            return {ok: true, status: 'applied'};
          }
        }
      }
    };
    """

    with TestClient(native_app) as client:
        created = client.post(
            "/api/entries/manual",
            json={
                "canonical_title": "Native Dialog Regression Film",
                "release_year": 2024,
                "media_type": "movie",
                "status": "watched",
                "provider_genres": ["Drama"],
            },
        )
        assert created.status_code in (200, 201)

    server = ServerController(native_app, host="127.0.0.1", port=0)
    server.start(wait_for_http=False)
    try:
        with playwright_api.sync_playwright() as playwright:
            browser = playwright.webkit.launch()
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 840})
                context.add_init_script(init_script)
                page = context.new_page()
                page.goto(f"{server.url}/?desktop=macos", wait_until="networkidle")
                page.locator("#library .entry-card [data-details]").first.wait_for(
                    state="visible", timeout=15000
                )

                attrs = page.evaluate(
                    """() => ({
                      desktop: document.documentElement.dataset.desktop,
                      hostKind: document.documentElement.dataset.nativeHostKind,
                      dragDisplay: getComputedStyle(document.querySelector('.native-titlebar-drag')).display,
                    })"""
                )
                assert attrs["desktop"] == "macos"
                assert attrs["hostKind"] == "macos-swift"
                assert attrs["dragDisplay"] == "none"

                # Dismiss first-run onboarding via real click (must not freeze the UI).
                if page.locator("#onboarding-dialog[open]").count():
                    assert (
                        page.evaluate(
                            "() => getComputedStyle(document.querySelector('#onboarding-dialog')).pointerEvents"
                        )
                        == "auto"
                    )
                    page.locator("#skip-onboarding").click(timeout=5000)
                    page.wait_for_function(
                        "() => !document.querySelector('#onboarding-dialog').open", timeout=3000
                    )

                # Open Quick Add, assert modal dialog accepts pointer events and real click closes it.
                page.locator("#quick-add-shortcut").click(timeout=5000)
                page.locator("#quick-add-dialog[open]").wait_for(state="visible", timeout=5000)
                hit = page.evaluate(
                    """() => {
                      const d = document.querySelector('#quick-add-dialog');
                      const b = d.querySelector('button.dialog-close');
                      const r = b.getBoundingClientRect();
                      const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                      return {
                        pe: getComputedStyle(d).pointerEvents,
                        hit: Boolean(el && (el === b || b.contains(el))),
                      };
                    }"""
                )
                assert hit["pe"] == "auto"
                assert hit["hit"] is True
                page.locator("#quick-add-dialog button.dialog-close").click(timeout=3000)
                page.wait_for_function(
                    "() => !document.querySelector('#quick-add-dialog').open", timeout=3000
                )

                # Host command openSettings must close a clean modal instead of switching behind it.
                page.locator("#quick-add-shortcut").click(timeout=5000)
                page.locator("#quick-add-dialog[open]").wait_for(state="visible", timeout=5000)
                assert (
                    page.evaluate(
                        "() => window.PMTNativeHost.dispatchHostCommandAsync({action: 'openSettings'})"
                    )
                    is True
                )
                page.locator("#settings-view").wait_for(state="visible", timeout=5000)
                assert page.evaluate("() => !document.querySelector('#quick-add-dialog').open")

                # Navigating back to Library and opening Entry Detail -> Delete Confirm remains clickable.
                page.locator('.nav-button[data-view="library"]').click(timeout=3000)
                page.locator("#library .entry-card [data-details]").first.click(timeout=5000)
                page.locator("#entry-dialog[open]").wait_for(state="visible", timeout=5000)
                page.locator("#entry-dialog .more-actions > summary").click(timeout=3000)
                page.locator("#delete-entry").click(timeout=3000)
                page.locator("#confirm-dialog[open]").wait_for(state="visible", timeout=5000)
                page.locator('#confirm-dialog button[value="cancel"].quiet').click(timeout=3000)
                page.wait_for_function(
                    "() => !document.querySelector('#confirm-dialog').open", timeout=3000
                )
                page.locator("#entry-dialog button.dialog-close").click(timeout=3000)
                page.wait_for_function(
                    "() => !document.querySelector('#entry-dialog').open", timeout=3000
                )
            finally:
                browser.close()
    finally:
        server.stop()
