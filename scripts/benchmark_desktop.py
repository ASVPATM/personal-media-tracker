"""Stage 0 desktop baseline, synthetic upgrade fixtures, and interactive UI measurements."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_local  # noqa: E402

from watchtracker import __version__  # noqa: E402
from watchtracker.authorization import LOCAL_USER_ID  # noqa: E402
from watchtracker.config import Settings  # noqa: E402
from watchtracker.db import make_engine, make_session_factory, upgrade_database  # noqa: E402
from watchtracker.models import (  # noqa: E402
    BookRecord,
    CatalogItem,
    MediaList,
    MediaListItem,
    MusicAlbum,
    RatingAssessment,
    ViewingCycle,
    ViewingEvent,
    WatchEntry,
)
from watchtracker.services.preferences import PreferenceStore  # noqa: E402

SYNTHETIC_APPEARANCE = {
    "onboarding_complete": True,
    "theme": "dark",
    "accent": "custom",
    "accent_color": "#24cd09",
    "background_color": "#1c2824",
    "background_strength": 24,
    "interface_transparency": 64,
    "background_mode": "adaptive",
    "artwork_reveal": True,
    "show_tile_view_counts": False,
    "icon_background_color": "#111010",
    "icon_text_color": "#24cd09",
    "icon_follow_accent": True,
    "interface_language": "en",
}

MULTILINGUAL_FIXTURES = (
    ("The Synthetic Horizon", "movie", ["Drama", "Science Fiction"], "Synthetic English note."),
    ("L’Écran Synthétique", "tv", ["Mystery", "Drama"], "Note synthétique en français."),
    ("合成电影档案", "anime", ["Animation", "Fantasy"], "合成中文测试备注。"),
)


def percentile(values: list[float], fraction: float = 0.95) -> float:
    """Return a bounded percentile rounded to milliseconds."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(len(ordered) * fraction)))
    return round(ordered[index], 3)


def summarize_samples(samples: list[float]) -> dict[str, float | int]:
    """Compute summary statistics without hiding sample count or variance."""
    if not samples:
        return {"count": 0, "min_ms": 0.0, "median_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    return {
        "count": len(samples),
        "min_ms": round(min(samples), 3),
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": percentile(samples, 0.95),
        "max_ms": round(max(samples), 3),
    }


def _profile_settings(root: Path, *, legacy_layout: bool = False) -> Settings:
    data_dir = root / ("Personal Watch Tracker" if legacy_layout else "data")
    config_dir = data_dir / "config"
    return Settings(
        _env_file=None,
        access_mode="local",
        database_url_override=None,
        release_mode=True,
        data_dir=data_dir,
        config_dir=config_dir,
        log_dir=data_dir / "logs",
        backups_dir=data_dir / "backups",
        database_path=data_dir / "watchtracker.sqlite3",
        cache_dir=data_dir / "cache",
        env_path=config_dir / "server.env",
        timezone="UTC",
    )


def seed_profile(
    root: Path,
    entry_count: int,
    *,
    events_per_entry: int = 4,
    legacy_layout: bool = False,
) -> dict[str, Any]:
    """Populate a disposable profile directory for 0, 500, or 5,000-entry scenarios."""
    root.mkdir(parents=True, exist_ok=True)
    settings = _profile_settings(root, legacy_layout=legacy_layout)
    upgrade_database(settings)
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    try:
        if entry_count > 0:
            benchmark_local.seed(factory, entry_count, events_per_entry)
            benchmark_local.seed_collections(factory, entry_count)
            with factory() as session:
                for index, (title, media_type, genres, note) in enumerate(
                    MULTILINGUAL_FIXTURES
                ):
                    catalog = CatalogItem(
                        id=f"synthetic-multi-cat-{index}",
                        canonical_title=title,
                        normalized_title=title.casefold(),
                        release_year=2020 + index,
                        media_type=media_type,
                        provider_format="movie" if media_type == "movie" else "series",
                        normalized_genres=genres,
                        overview=("Long synthetic overview. " * 40).strip(),
                        metadata_source="synthetic_fixture",
                    )
                    entry = WatchEntry(
                        id=f"synthetic-multi-entry-{index}",
                        user_id=LOCAL_USER_ID,
                        catalog_item=catalog,
                        status="watched",
                        personal_rating=8.5,
                        notes=note,
                        watched_date=date(2026, 10, 1 + index),
                        view_count=1,
                    )
                    session.add(entry)
                session.commit()
        store = PreferenceStore(settings, session_factory=factory)
        store.replace(dict(SYNTHETIC_APPEARANCE))
    finally:
        engine.dispose()
    return {
        "root": str(root),
        "data_dir": str(settings.resolved_data_dir),
        "database_path": str(settings.resolved_database_path),
        "entry_count": entry_count,
        "legacy_layout": legacy_layout,
        "synthetic_only": True,
    }


def build_v320_upgrade_fixture(root: Path) -> dict[str, Any]:
    """Create a synthetic v3.2.0-era profile covering Screen, Music, Books, and preferences."""
    info = seed_profile(root, 0, legacy_layout=False)
    settings = _profile_settings(root, legacy_layout=False)
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    try:
        with factory() as session, session.begin():
            catalog = CatalogItem(
                id="upgrade-v320-cat-1",
                canonical_title="Synthetic Upgrade Film",
                normalized_title="synthetic upgrade film",
                release_year=2024,
                media_type="movie",
                provider_format="movie",
                normalized_genres=["Drama", "Mystery"],
                metadata_source="synthetic_v320",
            )
            entry = WatchEntry(
                id="upgrade-v320-entry-1",
                user_id=LOCAL_USER_ID,
                catalog_item=catalog,
                status="watched",
                personal_rating=9.0,
                is_favorite=True,
                notes="SYNTHETIC-V320-UPGRADE-NOTE",
                user_tags=["synthetic-upgrade", "noir"],
                watched_date=date(2026, 10, 15),
                view_count=1,
            )
            cycle = ViewingCycle(
                id="upgrade-v320-cycle-1",
                user_id=LOCAL_USER_ID,
                entry=entry,
                kind="initial",
                state="completed",
                started_at=datetime(2026, 10, 15, tzinfo=UTC),
                ended_at=datetime(2026, 10, 15, tzinfo=UTC),
            )
            event = ViewingEvent(
                id="upgrade-v320-view-1",
                user_id=LOCAL_USER_ID,
                entry=entry,
                cycle_id="upgrade-v320-cycle-1",
                viewed_on=date(2026, 10, 15),
                source="manual",
            )
            assessment = RatingAssessment(
                id="upgrade-v320-rating-1",
                entry=entry,
                rubric_version="v2",
                answers={"impact": 5, "coherence": 4, "engagement": 5, "staying_power": 4},
                private_reflection="SYNTHETIC-V320-REFLECTION",
                state="completed",
            )
            media_list = MediaList(
                id="upgrade-v320-list-1",
                user_id=LOCAL_USER_ID,
                name="Synthetic Upgrade Favorites",
                pinned_to_navigation=True,
            )
            list_item = MediaListItem(
                id="upgrade-v320-list-item-1",
                added_by_user_id=LOCAL_USER_ID,
                media_list=media_list,
                catalog_item=catalog,
                position=0,
            )
            album = MusicAlbum(
                id="upgrade-v320-album-1",
                user_id=LOCAL_USER_ID,
                identity_key="synthetic-album-1",
                title="Synthetic Upgrade Album",
                artist="Synthetic Artist",
                year=2025,
                status="listened",
                rating=8.5,
                favorite=True,
                genres=["Electronic"],
                notes="SYNTHETIC-V320-MUSIC-NOTE",
            )
            book = BookRecord(
                id="upgrade-v320-book-1",
                user_id=LOCAL_USER_ID,
                identity_key="synthetic-book-1",
                title="Synthetic Upgrade Book",
                author="Synthetic Author",
                year=2023,
                book_format="hardcover",
                status="read",
                rating=9.5,
                favorite=True,
                genres=["Science Fiction"],
                page_count=412,
                current_page=412,
                notes="SYNTHETIC-V320-BOOK-NOTE",
            )
            session.add_all(
                [catalog, entry, cycle, event, assessment, media_list, list_item, album, book]
            )
        legacy_check = factory()
        try:
            assert legacy_check.scalar(select(WatchEntry.id)) == "upgrade-v320-entry-1"
        finally:
            legacy_check.close()
    finally:
        engine.dispose()
    return {
        **info,
        "fixture_kind": "synthetic_v320_upgrade",
        "sentinels": {
            "screen_note": "SYNTHETIC-V320-UPGRADE-NOTE",
            "music_note": "SYNTHETIC-V320-MUSIC-NOTE",
            "book_note": "SYNTHETIC-V320-BOOK-NOTE",
            "reflection": "SYNTHETIC-V320-REFLECTION",
        },
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _directory_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if not item.is_symlink() and item.is_file():
            total += item.stat().st_size
    return total


def _resolve_bundle_executable(bundle_or_exe: Path) -> tuple[Path, Path | None]:
    if bundle_or_exe.is_file():
        app_dir = next((p for p in bundle_or_exe.parents if p.suffix == ".app"), None)
        return bundle_or_exe, app_dir
    if bundle_or_exe.suffix == ".app" and bundle_or_exe.is_dir():
        macos_dir = bundle_or_exe / "Contents" / "MacOS"
        candidates = sorted(
            p for p in macos_dir.iterdir() if p.is_file() and os.access(p, os.X_OK)
        )
        if not candidates:
            raise FileNotFoundError(f"No executable found inside {macos_dir}")
        preferred = macos_dir / "Personal Media Tracker"
        return (preferred if preferred.exists() else candidates[0]), bundle_or_exe
    candidate = bundle_or_exe / "Personal Media Tracker"
    if candidate.is_file():
        return candidate, None
    raise FileNotFoundError(f"Unsupported bundle/executable path: {bundle_or_exe}")


def inspect_artifact_footprint(target: Path) -> dict[str, Any]:
    """Measure compressed/uncompressed bundle size and top internal consumers."""
    result: dict[str, Any] = {"target": str(target)}
    if target.is_file():
        result["compressed_bytes"] = target.stat().st_size
        result["sha256"] = _sha256(target)
        return result
    result["uncompressed_bytes"] = _directory_bytes(target)
    internal = target / "Contents" / "Resources"
    if not (internal / "libpython3.12.dylib").exists() and (target / "_internal").is_dir():
        internal = target / "_internal"
    if (target / "Contents" / "Frameworks").is_dir():
        result["frameworks_bytes"] = _directory_bytes(target / "Contents" / "Frameworks")
    if (target / "Contents" / "MacOS").is_dir():
        result["macos_dir_bytes"] = _directory_bytes(target / "Contents" / "MacOS")
    if internal.is_dir():
        result["resources_or_internal_bytes"] = _directory_bytes(internal)
    return result


def measure_executable_startup(
    executable: Path,
    *,
    profile_dir: Path,
    repetitions: int,
) -> dict[str, Any]:
    """Measure `--smoke-test` startup wall time on disposable data directories."""
    fresh_ms: list[float] = []
    warm_ms: list[float] = []
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("WATCHTRACKER_")
    }
    with tempfile.TemporaryDirectory(prefix="pmt-smoke-bench-") as tmp:
        tmp_root = Path(tmp)
        for index in range(repetitions):
            data_dir = tmp_root / f"fresh-{index}"
            shutil.copytree(profile_dir, data_dir)
            started = time.perf_counter()
            proc = subprocess.run(
                [str(executable), "--smoke-test", "--data-dir", str(data_dir)],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            elapsed = (time.perf_counter() - started) * 1000
            if "healthy at http://127.0.0.1:" not in proc.stdout:
                raise RuntimeError(f"Unexpected smoke output: {proc.stdout!r}")
            fresh_ms.append(elapsed)

        warm_dir = tmp_root / "warm-shared"
        shutil.copytree(profile_dir, warm_dir)
        subprocess.run(
            [str(executable), "--smoke-test", "--data-dir", str(warm_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        for _ in range(repetitions):
            started = time.perf_counter()
            subprocess.run(
                [str(executable), "--smoke-test", "--data-dir", str(warm_dir)],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            warm_ms.append((time.perf_counter() - started) * 1000)

    return {
        "fresh_process_smoke_ms": summarize_samples(fresh_ms),
        "warm_process_smoke_ms": summarize_samples(warm_ms),
    }


def _tree_pids_and_rss_kib(root_pid: int) -> tuple[list[int], int]:
    """Return PIDs and total RSS in KiB for `root_pid` and all its descendants."""
    output = subprocess.check_output(["ps", "-eo", "pid=,ppid=,rss="], text=True)
    children_map: dict[int, list[int]] = {}
    rss_map: dict[int, int] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        pid, ppid, rss = int(parts[0]), int(parts[1]), int(parts[2])
        children_map.setdefault(ppid, []).append(pid)
        rss_map[pid] = rss
    seen: list[int] = []
    stack = [root_pid]
    total_kib = 0
    while stack:
        current = stack.pop()
        if current in seen or current not in rss_map:
            continue
        seen.append(current)
        total_kib += rss_map[current]
        stack.extend(children_map.get(current, []))
    return seen, total_kib


def measure_native_core_startup(
    core_executable: Path,
    *,
    profile_dir: Path,
    repetitions: int,
) -> dict[str, Any]:
    """Measure stdin/stdout JSON `hello` -> `ready` startup latency for `--native-core`."""
    fresh_ms: list[float] = []
    warm_ms: list[float] = []
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("WATCHTRACKER_")
    }
    env["WATCHTRACKER_PACKAGED"] = "1"
    hello_line = (
        json.dumps(
            {
                "protocol": 1,
                "kind": "hello",
                "runtime": "pmt-host",
                "version": __version__,
                "host_pid": os.getpid(),
                "host_kind": "benchmark",
            }
        )
        + "\n"
    )
    shutdown_line = (
        json.dumps({"protocol": 1, "kind": "request", "id": "bench-stop", "method": "shutdown"})
        + "\n"
    )

    def _run_once(data_dir: Path) -> float:
        started = time.perf_counter()
        proc = subprocess.Popen(
            [
                str(core_executable),
                "--native-core",
                "--packaged",
                "--expected-version",
                __version__,
                "--data-dir",
                str(data_dir),
            ],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(hello_line)
            proc.stdin.flush()
            while True:
                line = proc.stdout.readline()
                if not line:
                    err = proc.stderr.read() if proc.stderr else ""
                    raise RuntimeError(f"native-core exited before ready: {err}")
                frame = json.loads(line)
                if frame.get("kind") == "ready":
                    elapsed = (time.perf_counter() - started) * 1000
                    break
                if frame.get("kind") == "error":
                    raise RuntimeError(f"native-core startup error: {frame}")
            proc.stdin.write(shutdown_line)
            proc.stdin.flush()
            proc.wait(timeout=10)
            return elapsed
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    with tempfile.TemporaryDirectory(prefix="pmt-native-core-bench-") as tmp:
        tmp_root = Path(tmp)
        for index in range(repetitions):
            data_dir = tmp_root / f"fresh-{index}"
            shutil.copytree(profile_dir, data_dir)
            fresh_ms.append(_run_once(data_dir))
        warm_dir = tmp_root / "warm-shared"
        shutil.copytree(profile_dir, warm_dir)
        _run_once(warm_dir)
        for _ in range(repetitions):
            warm_ms.append(_run_once(warm_dir))

    return {
        "fresh_native_core_ready_ms": summarize_samples(fresh_ms),
        "warm_native_core_ready_ms": summarize_samples(warm_ms),
    }


def measure_process_rss_sample(executable: Path, *, profile_dir: Path) -> dict[str, Any]:
    """Launch `--no-open` briefly against a disposable copy and sample full-tree RSS bytes."""
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("WATCHTRACKER_")
    }
    with tempfile.TemporaryDirectory(prefix="pmt-rss-bench-") as tmp:
        data_dir = Path(tmp) / "profile"
        shutil.copytree(profile_dir, data_dir)
        state_file = data_dir / "watchtracker.instance.json"
        proc = subprocess.Popen(
            [str(executable), "--no-open", "--data-dir", str(data_dir)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        descendants: list[int] = []
        try:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if state_file.exists():
                    break
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"Process exited unexpectedly with code {proc.returncode}"
                    )
                time.sleep(0.05)
            else:
                raise TimeoutError("Timed out waiting for instance state file")
            time.sleep(0.3)
            descendants, total_kib = _tree_pids_and_rss_kib(proc.pid)
            rss_bytes = total_kib * 1024 if descendants else None
            return {
                "pid": proc.pid,
                "tree_pids": descendants,
                "rss_bytes": rss_bytes,
                "metric_note": "ps_tree_rss_kib_x1024",
            }
        finally:
            for pid in reversed(descendants):
                if pid != proc.pid:
                    with suppress(OSError):
                        os.kill(pid, 15)
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def measure_ui_interactions(
    *,
    entry_count: int,
    browser_name: str = "webkit",
) -> dict[str, Any]:
    """Measure end-to-end offline UI render, artwork decode, search, detail, and Settings."""
    from playwright.sync_api import sync_playwright

    from watchtracker.app import create_app
    from watchtracker.launcher import ServerController

    with tempfile.TemporaryDirectory(prefix=f"pmt-ui-bench-{entry_count}-") as tmp:
        root = Path(tmp)
        seed_profile(root, entry_count)
        settings = _profile_settings(root)
        app = create_app(settings)
        server = ServerController(app, "127.0.0.1", 0)
        server.start()
        try:
            with sync_playwright() as playwright:
                browser = getattr(playwright, browser_name).launch()
                page = browser.new_page(
                    viewport={"width": 1440, "height": 900},
                    reduced_motion="reduce",
                )
                errors: list[str] = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.route("https://**", lambda route: route.abort())
                base = f"http://127.0.0.1:{server.port}/?desktop=macos"

                nav_start = time.perf_counter()
                page.goto(base, wait_until="domcontentloaded")
                page.wait_for_selector("#library-view:not([hidden])")
                if entry_count > 0:
                    page.wait_for_selector("#library .entry-card:not(.skeleton-card)")
                else:
                    page.wait_for_function(
                        "() => document.querySelector('#library-count')?.textContent?.trim().length > 0"
                    )
                library_usable_ms = round((time.perf_counter() - nav_start) * 1000, 3)

                search_start = time.perf_counter()
                page.fill("#library-toolbar-search", "Synthetic")
                if entry_count > 0:
                    page.wait_for_selector("#library .entry-card:not(.skeleton-card)")
                search_ms = round((time.perf_counter() - search_start) * 1000, 3)
                page.fill("#library-toolbar-search", "")
                if entry_count > 0:
                    page.wait_for_selector("#library .entry-card:not(.skeleton-card)")

                detail_ms = None
                if entry_count > 0:
                    page.evaluate("window.scrollTo(0, 0)")
                    detail_start = time.perf_counter()
                    first_card = page.locator("#library .entry-card:not(.skeleton-card)").first
                    reveal_trigger = first_card.locator(".pmt-artwork-trigger")
                    if reveal_trigger.count() > 0:
                        reveal_trigger.hover(position={"x": 16, "y": 16})
                        if reveal_trigger.get_attribute("aria-expanded") != "true":
                            reveal_trigger.click()
                    first_card.locator("[data-details]").wait_for(state="visible")
                    first_card.locator("[data-details]").click()
                    page.wait_for_selector("#entry-dialog[open]")
                    page.click("#entry-dialog .dialog-close")
                    page.wait_for_function(
                        "() => !document.querySelector('#entry-dialog')?.open"
                    )
                    detail_ms = round((time.perf_counter() - detail_start) * 1000, 3)

                page_nav_ms = None
                next_button = page.locator('#pagination button[data-page="2"]').first
                if entry_count > 24 and next_button.count() > 0:
                    page_nav_start = time.perf_counter()
                    next_button.click()
                    page.wait_for_selector("#library .entry-card:not(.skeleton-card)")
                    page_nav_ms = round((time.perf_counter() - page_nav_start) * 1000, 3)

                settings_start = time.perf_counter()
                page.click("#open-settings")
                page.wait_for_selector("#settings-view:not([hidden])")
                settings_ms = round((time.perf_counter() - settings_start) * 1000, 3)

                music_nav_ms = None
                music_artwork_ms = None
                if entry_count > 0:
                    music_start = time.perf_counter()
                    page.click('#workspace-switch button[data-workspace="music"]')
                    page.wait_for_selector("#music-content .music-card")
                    music_nav_ms = round((time.perf_counter() - music_start) * 1000, 3)
                    art_start = time.perf_counter()
                    page.wait_for_function(
                        """() => [...document.querySelectorAll('#music-content .music-cover img')]
                          .filter(img => { const r = img.getBoundingClientRect(); return r.width > 0 && r.top < innerHeight && r.bottom > 0; })
                          .every(img => img.complete)"""
                    )
                    music_artwork_ms = round((time.perf_counter() - art_start) * 1000, 3)

                books_nav_ms = None
                if entry_count > 0:
                    books_start = time.perf_counter()
                    page.click('#workspace-switch button[data-workspace="books"]')
                    page.wait_for_selector("#music-content .music-card")
                    books_nav_ms = round((time.perf_counter() - books_start) * 1000, 3)

                browser.close()
                if errors:
                    raise RuntimeError(f"Browser benchmark errors: {errors}")
                return {
                    "entries_per_domain": entry_count,
                    "browser": browser_name,
                    "library_usable_ms": library_usable_ms,
                    "search_input_ms": search_ms,
                    "page_navigation_ms": page_nav_ms,
                    "detail_open_close_ms": detail_ms,
                    "settings_open_ms": settings_ms,
                    "music_workspace_ms": music_nav_ms,
                    "music_visible_artwork_decode_ms": music_artwork_ms,
                    "books_workspace_ms": books_nav_ms,
                }
        finally:
            server.stop()


def measure_comparator(
    artifact_path: Path,
    *,
    sizes: list[int],
    repetitions: int,
) -> dict[str, Any]:
    """Unpack a release ZIP if needed and benchmark `--smoke-test` startup."""
    cleanup_dir: tempfile.TemporaryDirectory[str] | None = None
    try:
        resolved = artifact_path.resolve()
        footprint: dict[str, Any] = inspect_artifact_footprint(resolved)
        bundle_path = resolved
        if resolved.is_file() and resolved.suffix == ".zip":
            cleanup_dir = tempfile.TemporaryDirectory(prefix="pmt-comparator-unzip-")
            extract_root = Path(cleanup_dir.name)
            subprocess.run(
                ["/usr/bin/ditto", "-x", "-k", str(resolved), str(extract_root)],
                check=True,
            )
            apps = sorted(extract_root.glob("*.app"))
            if not apps:
                raise FileNotFoundError(f"No .app bundle extracted from {resolved}")
            bundle_path = apps[0]
            footprint["extracted_bundle"] = inspect_artifact_footprint(bundle_path)
        elif resolved.is_file():
            with zipfile.ZipFile(resolved):
                pass
        executable, _ = _resolve_bundle_executable(bundle_path)
        startup_by_size: dict[str, Any] = {}
        with tempfile.TemporaryDirectory(prefix="pmt-comparator-profiles-") as prof_tmp:
            for size in sizes:
                profile = Path(prof_tmp) / f"profile-{size}"
                info = seed_profile(profile, size)
                entry = measure_executable_startup(
                    executable,
                    profile_dir=Path(info["data_dir"]),
                    repetitions=repetitions,
                )
                core_candidate = (
                    bundle_path / "Contents" / "Resources" / "pmt-core" / "pmt-core"
                    if bundle_path
                    else None
                )
                if core_candidate and core_candidate.is_file():
                    entry.update(
                        measure_native_core_startup(
                            core_candidate,
                            profile_dir=Path(info["data_dir"]),
                            repetitions=repetitions,
                        )
                    )
                entry["idle_rss_sample"] = measure_process_rss_sample(
                    executable, profile_dir=Path(info["data_dir"])
                )
                startup_by_size[str(size)] = entry
        return {
            "artifact": footprint,
            "executable": str(executable),
            "startup_by_entries": startup_by_size,
        }
    finally:
        if cleanup_dir is not None:
            cleanup_dir.cleanup()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Desktop optimization benchmark & fixture helper"
    )
    parser.add_argument(
        "--prepare-fixtures", type=Path, help="Write synthetic fixtures into DIR"
    )
    parser.add_argument(
        "--comparator", type=Path, help="Baseline packaged .app, .zip, or executable"
    )
    parser.add_argument(
        "--candidate", type=Path, help="Optimized candidate .app, .zip, or executable"
    )
    parser.add_argument("--sizes", type=int, nargs="+", default=[0, 500, 5000])
    parser.add_argument("--repetitions", type=int, default=10)
    parser.add_argument("--measure-ui", action="store_true")
    parser.add_argument("--browser", choices=["webkit", "chromium"], default="webkit")
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args(argv)

    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "app_version": __version__,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "synthetic_only": True,
    }

    if arguments.prepare_fixtures:
        fixture_root = arguments.prepare_fixtures.resolve()
        prepared: dict[str, Any] = {}
        for size in arguments.sizes:
            prepared[f"profile_{size}"] = seed_profile(fixture_root / f"profile-{size}", size)
        prepared["v320_upgrade"] = build_v320_upgrade_fixture(fixture_root / "v320-upgrade")
        prepared["legacy_pwt"] = seed_profile(
            fixture_root / "legacy-pwt", 10, legacy_layout=True
        )
        report["prepared_fixtures"] = prepared

    if arguments.comparator:
        report["comparator"] = measure_comparator(
            arguments.comparator,
            sizes=arguments.sizes,
            repetitions=arguments.repetitions,
        )

    if arguments.candidate:
        report["candidate"] = measure_comparator(
            arguments.candidate,
            sizes=arguments.sizes,
            repetitions=arguments.repetitions,
        )

    if arguments.measure_ui:
        report["ui"] = [
            measure_ui_interactions(entry_count=size, browser_name=arguments.browser)
            for size in arguments.sizes
        ]

    payload = json.dumps(report, indent=2)
    if arguments.output:
        arguments.output.write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
