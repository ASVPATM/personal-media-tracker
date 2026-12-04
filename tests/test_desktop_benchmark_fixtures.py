"""Stage 0 regression coverage for synthetic desktop benchmark and upgrade fixtures."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from sqlalchemy import func, select

from watchtracker.authorization import LOCAL_USER_ID
from watchtracker.config import Settings
from watchtracker.db import make_engine, make_session_factory, migration_head
from watchtracker.models import BookRecord, MusicAlbum, RatingAssessment, WatchEntry
from watchtracker.services.preferences import PreferenceStore

ROOT = Path(__file__).resolve().parents[1]


def _load_benchmark_desktop():
    spec = importlib.util.spec_from_file_location(
        "benchmark_desktop", ROOT / "scripts" / "benchmark_desktop.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage0_synthetic_profiles_and_upgrade_fixtures(tmp_path):
    desktop_bench = _load_benchmark_desktop()

    empty_info = desktop_bench.seed_profile(tmp_path / "empty", 0)
    dense_info = desktop_bench.seed_profile(tmp_path / "dense", 12, events_per_entry=2)
    legacy_info = desktop_bench.seed_profile(tmp_path / "legacy", 4, legacy_layout=True)
    upgrade_info = desktop_bench.build_v320_upgrade_fixture(tmp_path / "upgrade")

    assert Path(legacy_info["data_dir"]).name == "Personal Watch Tracker"
    assert Path(empty_info["database_path"]).is_file()

    for info, expected_min in ((empty_info, 0), (dense_info, 12), (upgrade_info, 1)):
        settings = Settings(
            _env_file=None,
            data_dir=Path(info["data_dir"]),
            config_dir=Path(info["data_dir"]) / "config",
            database_path=Path(info["database_path"]),
        )
        engine = make_engine(settings.database_url)
        try:
            factory = make_session_factory(engine)
            with factory() as session:
                entries = session.scalar(select(func.count(WatchEntry.id)))
                assert entries >= expected_min
                if info is upgrade_info:
                    entry = session.get(WatchEntry, "upgrade-v320-entry-1")
                    album = session.get(MusicAlbum, "upgrade-v320-album-1")
                    book = session.get(BookRecord, "upgrade-v320-book-1")
                    assessment = session.get(RatingAssessment, "upgrade-v320-rating-1")
                    assert entry and entry.notes == upgrade_info["sentinels"]["screen_note"]
                    assert album and album.notes == upgrade_info["sentinels"]["music_note"]
                    assert book and book.notes == upgrade_info["sentinels"]["book_note"]
                    assert (
                        assessment
                        and assessment.private_reflection
                        == upgrade_info["sentinels"]["reflection"]
                    )
            prefs = PreferenceStore(settings).load(LOCAL_USER_ID)
            assert prefs["onboarding_complete"] is True
            assert prefs["theme"] == "dark"
            assert prefs["artwork_reveal"] is True
            assert migration_head(settings) == "0026"
        finally:
            engine.dispose()
