"""Entry point for the headless desktop core helper (or forwarded maintenance CLI)."""

from __future__ import annotations

import os
import sys

if __name__ == "__main__":
    # When invoked by the native macOS/Windows/Linux host with --native-core,
    # stay strictly on the headless supervised protocol without importing GUI toolkits.
    if len(sys.argv) > 1 and sys.argv[1] == "--native-core":
        from watchtracker.desktop_runtime import native_core_main

        raise SystemExit(native_core_main(sys.argv[2:]))
    if os.environ.get("WATCHTRACKER_NATIVE_CORE") == "1":
        from watchtracker.desktop_runtime import native_core_main

        raise SystemExit(native_core_main(sys.argv[1:]))
    from watchtracker.app import run

    run()
