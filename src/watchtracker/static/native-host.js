/* Unified native desktop host bridge adapter with legacy pywebview and browser fallbacks. */
(() => {
  "use strict";

  const PROTOCOL_VERSION = 1;
  const HEX_COLOR_PATTERN = /^#[0-9a-fA-F]{6}$/;
  const ALLOWED_FOLDERS = new Set(["data", "backups", "logs"]);
  const ALLOWED_HOST_COMMANDS = new Set([
    "openSettings",
    "focusSearch",
    "openQuickAdd",
    "guardedReload",
    "guardedQuit",
    "revealLibrary",
    "switchWorkspace",
  ]);
  const ALL_CAPABILITIES = [
    "setWindowAppearance",
    "setApplicationIcon",
    "saveExport",
    "openExternal",
    "revealFolder",
    "installPreparedUpdate",
  ];

  const readyListeners = new Set();
  const commandHandlers = new Set();
  let notifiedReady = false;
  let pywebviewListenerBound = false;
  let cachedCapabilities = null;

  function currentNativeAuthToken() {
    try {
      const injected = window.__PMT_NATIVE_HOST_AUTH__;
      if (typeof injected === "string" && /^[A-Za-z0-9_-]{32,}$/.test(injected)) {
        return injected;
      }
    } catch (_) {
      // Optional private memory token.
    }
    return "";
  }

  function hasWebKitHost() {
    try {
      return typeof window.webkit?.messageHandlers?.pmtHost?.postMessage === "function";
    } catch (_) {
      return false;
    }
  }

  function hasPywebviewHost() {
    try {
      return Boolean(window.pywebview?.api);
    } catch (_) {
      return false;
    }
  }

  function validateExternalUrl(value) {
    try {
      const parsed = new URL(String(value || ""));
      if (parsed.protocol !== "https:" && parsed.protocol !== "mailto:") return null;
      return parsed.href;
    } catch (_) {
      return null;
    }
  }

  function validateSameOriginExportPath(value) {
    try {
      const parsed = new URL(String(value || ""), window.location.origin);
      if (parsed.origin !== window.location.origin) return null;
      if (!parsed.pathname.startsWith("/api/exports/")) return null;
      return `${parsed.pathname}${parsed.search}`;
    } catch (_) {
      return null;
    }
  }

  async function postWebKitMessage(method, payload = {}) {
    if (!hasWebKitHost()) {
      return {ok: false, status: "unavailable", error: {code: "host_unavailable", message: "Native desktop host is unavailable."}};
    }
    const response = await window.webkit.messageHandlers.pmtHost.postMessage({
      protocol: PROTOCOL_VERSION,
      method,
      payload,
    });
    if (!response || typeof response !== "object") {
      return {ok: false, status: "failed", error: {code: "invalid_host_reply", message: "The desktop host returned an unexpected response."}};
    }
    return response;
  }

  function detectCapabilitiesSync() {
    if (hasWebKitHost()) {
      return {
        protocol: PROTOCOL_VERSION,
        hostKind: "macos-swift",
        nativeActions: true,
        dialogMode: "browser-modal",
        supportedOperations: [...ALL_CAPABILITIES],
      };
    }
    if (hasPywebviewHost()) {
      return {
        protocol: PROTOCOL_VERSION,
        hostKind: "legacy-pywebview",
        nativeActions: true,
        dialogMode: "managed-nonmodal",
        supportedOperations: [
          "setWindowAppearance",
          "setApplicationIcon",
          "saveExport",
          "openExternal",
          "installPreparedUpdate",
        ],
      };
    }
    return {
      protocol: PROTOCOL_VERSION,
      hostKind: "browser",
      nativeActions: false,
      dialogMode: "browser-modal",
      supportedOperations: [],
    };
  }

  async function getCapabilities({refresh = false} = {}) {
    if (!refresh && cachedCapabilities && cachedCapabilities.hostKind !== "browser") {
      return {...cachedCapabilities};
    }
    if (hasWebKitHost()) {
      try {
        const reply = await postWebKitMessage("getCapabilities", {});
        if (reply.ok && reply.result && typeof reply.result === "object") {
          cachedCapabilities = {
            protocol: PROTOCOL_VERSION,
            hostKind: String(reply.result.hostKind || "macos-swift"),
            nativeActions: Boolean(reply.result.nativeActions),
            dialogMode: reply.result.dialogMode === "managed-nonmodal" ? "managed-nonmodal" : "browser-modal",
            supportedOperations: Array.isArray(reply.result.supportedOperations)
              ? reply.result.supportedOperations.map(String)
              : [...ALL_CAPABILITIES],
          };
          return {...cachedCapabilities};
        }
      } catch (_) {
        // Fall through to detected defaults if the reply failed transiently.
      }
    }
    cachedCapabilities = detectCapabilitiesSync();
    return {...cachedCapabilities};
  }

  function notifyReady() {
    if (notifiedReady) return;
    notifiedReady = true;
    cachedCapabilities = null;
    for (const listener of [...readyListeners]) {
      try {
        listener();
      } catch (_) {
        // Bridge observers must not break other subscribers.
      }
    }
  }

  function bindPywebviewReady() {
    if (pywebviewListenerBound) return;
    pywebviewListenerBound = true;
    window.addEventListener("pywebviewready", notifyReady, {once: true});
    window.addEventListener("pmtnativehostready", notifyReady, {once: true});
  }

  function whenReady(callback) {
    if (typeof callback !== "function") return () => {};
    bindPywebviewReady();
    if (hasWebKitHost() || hasPywebviewHost() || notifiedReady) {
      queueMicrotask(() => {
        try {
          callback();
        } catch (_) {
          // Ignore callback error.
        }
      });
      return () => {};
    }
    readyListeners.add(callback);
    return () => readyListeners.delete(callback);
  }

  async function setWindowAppearance(options = {}) {
    const backgroundColor = String(options.backgroundColor || "");
    if (!HEX_COLOR_PATTERN.test(backgroundColor)) {
      return {ok: false, status: "invalid", error: {code: "invalid_color", message: "Window background color must be six-digit hex."}};
    }
    const theme = ["system", "light", "dark"].includes(options.theme) ? options.theme : "system";
    const backgroundMode = options.backgroundMode === "full" ? "full" : "adaptive";
    const strength = Number(options.backgroundStrength);
    const backgroundStrength = Number.isFinite(strength) ? Math.min(100, Math.max(0, strength)) : 16;

    if (hasWebKitHost()) {
      return postWebKitMessage("setWindowAppearance", {
        theme,
        backgroundColor,
        backgroundMode,
        backgroundStrength,
      });
    }
    if (window.pywebview?.api?.set_window_background) {
      try {
        const applied = await window.pywebview.api.set_window_background(backgroundColor);
        return {ok: Boolean(applied), status: applied ? "applied" : "failed"};
      } catch (_) {
        return {ok: false, status: "failed"};
      }
    }
    return {ok: false, status: "unavailable"};
  }

  async function setApplicationIcon(options = {}) {
    const backgroundColor = String(options.backgroundColor || "");
    const textColor = String(options.textColor || "");
    if (!HEX_COLOR_PATTERN.test(backgroundColor) || !HEX_COLOR_PATTERN.test(textColor)) {
      return {ok: false, status: "invalid", error: {code: "invalid_color", message: "Icon colors must be six-digit hex."}};
    }
    if (hasWebKitHost()) {
      return postWebKitMessage("setApplicationIcon", {backgroundColor, textColor});
    }
    if (window.pywebview?.api?.set_application_icon) {
      try {
        const applied = await window.pywebview.api.set_application_icon(backgroundColor, textColor);
        return {ok: Boolean(applied), status: applied ? "applied" : "failed"};
      } catch (_) {
        return {ok: false, status: "failed"};
      }
    }
    return {ok: false, status: "unavailable"};
  }

  async function saveExport(url) {
    const exportPath = validateSameOriginExportPath(url);
    if (!exportPath) {
      return {ok: false, status: "invalid", error: {code: "invalid_export_url", message: "Export path must stay on the active PMT origin."}};
    }
    if (hasWebKitHost()) {
      return postWebKitMessage("saveExport", {path: exportPath});
    }
    if (window.pywebview?.api?.save_export) {
      try {
        const fullUrl = new URL(exportPath, window.location.origin).href;
        const saved = await window.pywebview.api.save_export(fullUrl);
        return saved ? {ok: true, status: "saved"} : {ok: false, status: "cancelled"};
      } catch (_) {
        return {ok: false, status: "failed"};
      }
    }
    return {ok: false, status: "unavailable"};
  }

  async function openExternal(url) {
    const safeUrl = validateExternalUrl(url);
    if (!safeUrl) {
      return {ok: false, status: "invalid", error: {code: "invalid_url", message: "Only HTTPS and mailto links can open externally."}};
    }
    if (hasWebKitHost()) {
      return postWebKitMessage("openExternal", {url: safeUrl});
    }
    if (window.pywebview?.api?.open_external) {
      try {
        const opened = await window.pywebview.api.open_external(safeUrl);
        return {ok: Boolean(opened), status: opened ? "opened" : "failed"};
      } catch (_) {
        return {ok: false, status: "failed"};
      }
    }
    return {ok: false, status: "unavailable"};
  }

  async function revealFolder(kind) {
    const normalized = String(kind || "");
    if (!ALLOWED_FOLDERS.has(normalized)) {
      return {ok: false, status: "invalid", error: {code: "invalid_folder", message: "Unsupported folder target."}};
    }
    if (hasWebKitHost()) {
      return postWebKitMessage("revealFolder", {kind: normalized});
    }
    return {ok: false, status: "unavailable"};
  }

  async function installPreparedUpdate(updateId = "staged") {
    if (hasWebKitHost()) {
      return postWebKitMessage("installPreparedUpdate", {updateId: String(updateId || "staged")});
    }
    if (window.pywebview?.api?.install_update) {
      try {
        const installed = await window.pywebview.api.install_update();
        return {ok: Boolean(installed), status: installed ? "installing" : "failed"};
      } catch (_) {
        return {ok: false, status: "failed"};
      }
    }
    return {ok: false, status: "unavailable"};
  }

  function onHostCommand(handler) {
    if (typeof handler !== "function") return () => {};
    commandHandlers.add(handler);
    return () => commandHandlers.delete(handler);
  }

  function dispatchHostCommand(command) {
    if (!command || typeof command !== "object") {
      return {ok: false, status: "invalid"};
    }
    const action = String(command.action || "");
    if (!ALLOWED_HOST_COMMANDS.has(action)) {
      return {ok: false, status: "rejected"};
    }
    const detail = {
      action,
      workspace: typeof command.workspace === "string" ? command.workspace : null,
    };
    for (const handler of [...commandHandlers]) {
      try {
        const outcome = handler(detail);
        if (outcome === false) return {ok: true, handled: false};
      } catch (_) {
        return {ok: false, status: "failed"};
      }
    }
    return {ok: true, handled: true};
  }

  async function dispatchHostCommandAsync(command) {
    if (!command || typeof command !== "object") {
      return false;
    }
    const action = String(command.action || "");
    if (!ALLOWED_HOST_COMMANDS.has(action)) {
      return false;
    }
    const detail = {
      action,
      workspace: typeof command.workspace === "string" ? command.workspace : null,
    };
    for (const handler of [...commandHandlers]) {
      try {
        const outcome = await handler(detail);
        if (outcome === false) return false;
      } catch (_) {
        return false;
      }
    }
    return true;
  }

  bindPywebviewReady();

  window.PMTNativeHost = {
    protocolVersion: PROTOCOL_VERSION,
    get authToken() {
      return currentNativeAuthToken();
    },
    isAvailable() {
      return hasWebKitHost() || hasPywebviewHost();
    },
    getCapabilitiesSync() {
      return {...detectCapabilitiesSync()};
    },
    getCapabilities,
    whenReady,
    setWindowAppearance,
    setApplicationIcon,
    saveExport,
    openExternal,
    revealFolder,
    installPreparedUpdate,
    onHostCommand,
    dispatchHostCommand,
    dispatchHostCommandAsync,
  };
})();
