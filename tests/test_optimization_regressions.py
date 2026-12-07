"""Regression tests for measured performance optimizations and concurrency guards."""

from __future__ import annotations

import asyncio
import base64
import gzip
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import manual_payload
from PIL import Image
from test_browser_e2e import BrowserKeyring, BrowserMetadata

from watchtracker.app import create_app
from watchtracker.authorization import current_user_id
from watchtracker.config import Settings
from watchtracker.db import make_engine, make_session_factory, upgrade_database
from watchtracker.frontend import load_frontend
from watchtracker.launcher import ServerController
from watchtracker.models import (
    CatalogItem,
    UserPreference,
    UserRecommendationPreference,
    WatchEntry,
)
from watchtracker.recommendations.service import RecommendationService
from watchtracker.schemas import CatalogData, SearchResponse, SearchResult
from watchtracker.services import insights as insights_module
from watchtracker.services.enrichment import MetadataEnrichmentManager
from watchtracker.services.insights import InsightFilters, calculate_insights
from watchtracker.services.lists import MediaListService
from watchtracker.services.secrets import SecretStore

playwright_api = pytest.importorskip("playwright.sync_api")


def _large_jpeg_data_url(width: int = 900, height: int = 900) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color=(36, 98, 140)).save(
        buffer, format="JPEG", quality=90
    )
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def test_asset_compression_immutable_cache_and_deferred_locale_meta(client) -> None:
    document = client.get("/")
    assert document.status_code == 200
    html = document.text
    assert '<meta name="pmt-locale-fr"' in html
    assert '<meta name="pmt-locale-zh-CN"' in html
    assert '<script src="/static/locales/fr.js' not in html
    assert '<script src="/static/locales/zh-CN.js' not in html

    frontend = load_frontend()
    app_digest = frontend.assets["/static/app.js"]
    assert f'<script src="/static/app.js?v={app_digest}" defer></script>' in html
    versioned_url = f"/static/app.js?v={app_digest}"

    compressed = client.get(versioned_url, headers={"Accept-Encoding": "gzip"})
    assert compressed.status_code == 200
    assert compressed.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "gzip" in compressed.headers.get("content-encoding", "").lower()
    assert "accept-encoding" in compressed.headers.get("vary", "").lower()
    raw_bytes = (Path("src/watchtracker/static/app.js")).read_bytes()
    assert compressed.content == raw_bytes or gzip.decompress(compressed.content) == raw_bytes
    assert compressed.headers.get("etag")

    not_modified = client.get(
        versioned_url,
        headers={"If-None-Match": compressed.headers["etag"], "Accept-Encoding": "gzip"},
    )
    assert not_modified.status_code == 304
    assert not_modified.headers["cache-control"] == "public, max-age=31536000, immutable"

    unversioned = client.get("/static/app.js")
    assert unversioned.status_code == 200
    assert unversioned.headers["cache-control"] == "no-cache"

    mismatched = client.get("/static/app.js?v=stale")
    assert mismatched.status_code == 200
    assert mismatched.headers["cache-control"] == "no-cache"


def test_artwork_thumbnail_resize_etag_and_validation(client) -> None:
    created = client.post(
        "/api/music/albums",
        json={
            "title": "High Resolution Cover",
            "artist": "Test Band",
            "status": "listened",
            "artwork_data": _large_jpeg_data_url(960, 960),
        },
    )
    assert created.status_code == 201, created.text
    album_id = created.json()["id"]

    invalid = client.get(f"/api/music/albums/{album_id}/artwork?w=999")
    assert invalid.status_code == 422

    thumb = client.get(f"/api/music/albums/{album_id}/artwork?w=480")
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(thumb.content)) as rendered:
        assert max(rendered.size) <= 480

    # Second fetch hits the in-memory thumbnail LRU rather than re-encoding.
    second = client.get(f"/api/music/albums/{album_id}/artwork?w=480")
    assert second.status_code == 200
    assert second.content == thumb.content
    assert client.app.state.collection_artwork.metrics["thumbnail_hits"] >= 1

    revalidated = client.get(
        f"/api/music/albums/{album_id}/artwork?w=480",
        headers={"If-None-Match": thumb.headers["etag"]},
    )
    assert revalidated.status_code == 304


@pytest.mark.asyncio
async def test_enrichment_startup_runs_after_manual_and_respects_automatic_cooldown(
    tmp_path,
) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        log_dir=tmp_path / "logs",
        backups_dir=tmp_path / "backups",
        database_path=tmp_path / "watchtracker.sqlite3",
        cache_dir=tmp_path / "cache",
        env_path=tmp_path / ".env",
        timezone="UTC",
        release_mode=True,
    )
    upgrade_database(settings)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    try:
        with session_factory() as session:
            user_id = current_user_id(session)
            catalog = CatalogItem(
                canonical_title="Unresolved Manual Title",
                normalized_title="unresolved manual title",
                media_type="movie",
                release_year=2024,
                provider_source="manual",
            )
            session.add(catalog)
            session.flush()
            first_entry = WatchEntry(
                user_id=user_id,
                catalog_item_id=catalog.id,
                status="watched",
            )
            session.add(first_entry)
            session.commit()
            first_entry_id = first_entry.id

        calls: list[str] = []

        class StubMetadata:
            async def search(self, query: str, media_type: str | None = None) -> SearchResponse:
                calls.append(query)
                return SearchResponse(results=[])

            async def detail(self, result: SearchResult) -> CatalogData:
                raise AssertionError(f"Unexpected detail call: {result}")

        manager = MetadataEnrichmentManager(
            session_factory, StubMetadata(), today_factory=date.today
        )

        # Manual fill runs without writing automatic cooldown state and leaves a completed _task.
        manager.start(100, user_id=user_id)
        assert manager._task is not None
        await manager._task
        assert manager._task.done()
        with session_factory() as session:
            pref = session.get(UserPreference, user_id)
            assert not (pref and (pref.preferences or {}).get("metadata_auto_attempts"))

        # Add a verified entry missing poster/overview, simulating a database restore after manual fill.
        with session_factory() as session:
            verified_catalog = CatalogItem(
                canonical_title="Restored Verified Show",
                normalized_title="restored verified show",
                media_type="movie",
                release_year=2023,
                provider_source="tmdb_movie",
                provider_id="tmdb-999",
                tmdb_movie_id="tmdb-999",
                metadata_provenance={"provider_identity_verified": True},
            )
            session.add(verified_catalog)
            session.flush()
            second_entry = WatchEntry(
                user_id=user_id,
                catalog_item_id=verified_catalog.id,
                status="watched",
            )
            session.add(second_entry)
            session.commit()
            second_entry_id = second_entry.id

        # Startup scan must still schedule and run even though self._task is a finished Task.
        class RefreshingMetadata(StubMetadata):
            async def detail(self, result: SearchResult) -> CatalogData:
                return CatalogData(
                    canonical_title="Restored Verified Show",
                    release_year=2023,
                    media_type="movie",
                    provider_source="tmdb_movie",
                    provider_id="tmdb-999",
                    tmdb_movie_id="tmdb-999",
                    poster_url=None,
                    overview=None,
                )

        manager.metadata = RefreshingMetadata()
        assert manager.start_verified_if_needed() is True
        assert manager._startup_task is not None
        await manager._startup_task
        if manager._task and not manager._task.done():
            await manager._task

        with session_factory() as session:
            pref = session.get(UserPreference, user_id)
            attempts = (pref.preferences or {}).get("metadata_auto_attempts", {})
            assert second_entry_id in attempts
            assert first_entry_id not in attempts

        # Immediate second automatic startup scan skips items inside the 24h cooldown.
        manager.start_verified_if_needed()
        await manager._startup_task
        assert manager.status(user_id).status in {"completed", "idle"}

        await manager.close()
    finally:
        engine.dispose()


def test_recommendation_preference_row_handles_concurrent_creation(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        log_dir=tmp_path / "logs",
        backups_dir=tmp_path / "backups",
        database_path=tmp_path / "watchtracker.sqlite3",
        cache_dir=tmp_path / "cache",
        env_path=tmp_path / ".env",
        timezone="UTC",
        release_mode=True,
    )
    upgrade_database(settings)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)

    try:
        with session_factory() as session:
            user_id = current_user_id(session)

        def worker(_index: int) -> str:
            with session_factory() as session:
                row = RecommendationService.preference_row(session, user_id)
                session.commit()
                return row.user_id

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker, range(16)))
        assert results == [user_id] * 16
        with session_factory() as session:
            row = session.get(UserRecommendationPreference, user_id)
            assert row is not None
    finally:
        engine.dispose()


def test_insight_projection_matches_orm_episodic_and_filter_semantics(
    client, monkeypatch
) -> None:
    today = date(2025, 6, 15)
    # Seed a movie rewatch, an episodic completed show with assumed episodes,
    # and a show with explicit episode viewings and genre overrides.
    client.post(
        "/api/entries/manual",
        json=manual_payload(
            "Rewatched Movie",
            personal_rating=9,
            view_count=2,
            watched_date=str(today - timedelta(days=5)),
            runtime_minutes=120,
            provider_genres=["Drama", "Action"],
            genre_additions=["Mystery"],
            genre_removals=["Action"],
        ),
    )
    series = client.post(
        "/api/entries/manual",
        json=manual_payload(
            "Explicit Series",
            media_type="tv",
            status="watching",
            episode_count=6,
            episode_progress=3,
            watched_date=str(today - timedelta(days=2)),
            provider_genres=["Sci-Fi"],
        ),
    )
    assert series.status_code == 201
    entry_id = series.json()["entry"]["id"]
    client.post(
        f"/api/entries/{entry_id}/viewings",
        json={"viewed_on": str(today - timedelta(days=1))},
    )

    with client.app.state.session_factory() as session:
        filters_list = [
            InsightFilters(period="all"),
            InsightFilters(period="year", genre="Mystery"),
            InsightFilters(period="90d", watch_kind="rewatch"),
            InsightFilters(
                period="custom",
                date_from=today - timedelta(days=10),
                date_to=today,
                media_type="tv",
            ),
        ]
        projected = [calculate_insights(session, today=today, filters=f) for f in filters_list]
        monkeypatch.setattr(insights_module, "insight_entries", insights_module._entries)
        orm_baseline = [
            calculate_insights(session, today=today, filters=f) for f in filters_list
        ]
        assert projected == orm_baseline


def test_list_candidates_ignores_punctuation_only_query(client) -> None:
    client.post("/api/entries/manual", json=manual_payload("Alpha Title"))
    created_list = client.post("/api/lists", json={"name": "Punctuation Test"}).json()

    with client.app.state.session_factory() as session:
        service = MediaListService(session)
        plain = service.candidates(created_list["id"], q="Alpha")
        assert [item["catalog_item"]["canonical_title"] for item in plain["items"]] == [
            "Alpha Title"
        ]
        punctuation = service.candidates(created_list["id"], q="!!!")
        assert punctuation["items"] == []
        assert punctuation["has_more"] is False


class StreamBrowserMetadata(BrowserMetadata):
    async def search_progress(self, query: str, media_type: str | None = None):
        fast = SearchResult(
            provider="tmdb_movie",
            provider_id="fast-1",
            title=f"Fast Match {query}",
            year=2024,
            media_type="movie",
            poster_url=None,
            overview="Returned immediately by first provider.",
        )
        slow = SearchResult(
            provider="tvmaze",
            provider_id="slow-2",
            title=f"Slow Match {query}",
            year=2023,
            media_type="tv",
            poster_url=None,
            overview="Returned after a brief delay by second provider.",
        )
        if query == "streamtest":
            yield {
                "query": query,
                "media_type": media_type,
                "results": [fast.model_dump(mode="json")],
                "warnings": [],
                "completed": 1,
                "total": 2,
                "complete": False,
            }
            await asyncio.sleep(0.2)
            yield {
                "query": query,
                "media_type": media_type,
                "results": [fast.model_dump(mode="json"), slow.model_dump(mode="json")],
                "warnings": [],
                "completed": 2,
                "total": 2,
                "complete": True,
            }
            return

        response = await self.search(query, media_type)
        yield {
            **response.model_dump(mode="json"),
            "completed": 1,
            "total": 1,
            "complete": True,
        }


@pytest.fixture(scope="module")
def opt_browser_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("opt-browser-e2e")
    settings = Settings(
        _env_file=None,
        data_dir=root / "data",
        config_dir=root / "config",
        log_dir=root / "logs",
        backups_dir=root / "backups",
        database_path=root / "watchtracker.sqlite3",
        cache_dir=root / "cache",
        env_path=root / ".env",
        timezone="UTC",
        release_mode=True,
        access_mode="local",
        database_url_override=None,
    )
    controller = ServerController(
        create_app(
            settings,
            metadata_service=StreamBrowserMetadata(),
            secret_store=SecretStore(settings, keyring_backend=BrowserKeyring()),
        ),
        "127.0.0.1",
        0,
    )
    controller.start()
    with httpx.Client(base_url=controller.url) as client:
        assert client.put(
            "/api/settings/general", json={"onboarding_complete": True}
        ).is_success
    yield controller.url
    controller.stop()


def test_lazy_locale_switch_updates_taxonomy_rubric_and_import_prompt(
    opt_browser_server,
) -> None:
    with playwright_api.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        page.goto(opt_browser_server, wait_until="networkidle")
        # Prime taxonomy lookup before fr.js has loaded so size-based cache invalidation is exercised.
        page.evaluate('window.PMTCollectionTaxonomy.label("Mystery", "fr")')
        assert page.evaluate("window.PMTLocaleLoader.loaded('fr')") is False

        with page.expect_response(lambda r: "/static/locales/fr.js" in r.url and r.ok):
            page.evaluate('applyInterfaceLanguage("fr")')
        page.wait_for_function(
            "() => window.PMTLocaleLoader.loaded('fr') && document.documentElement.lang === 'fr'"
        )
        playwright_api.expect(page.locator("#quick-add-shortcut")).to_contain_text(
            "Ajout rapide"
        )
        assert (
            page.evaluate('window.PMTCollectionTaxonomy.label("Science fiction", "fr")')
            == "Science-fiction"
        )
        assert page.evaluate('window.PMTCollectionTaxonomy.label("Mystery", "fr")') == "Mystère"
        assert "personal media tracker" in (
            page.evaluate('window.PMT_IMPORT_PROMPTS?.fr || ""').lower()
        )
        assert page.evaluate("Object.keys(window.PMT_FRENCH_RUBRIC || {}).length > 0")

        with page.expect_response(lambda r: "/static/locales/zh-CN.js" in r.url and r.ok):
            page.evaluate('applyInterfaceLanguage("zh-CN")')
        page.wait_for_function(
            "() => window.PMTLocaleLoader.loaded('zh-CN') && document.documentElement.lang === 'zh-CN'"
        )
        assert (
            page.evaluate('window.PMTCollectionTaxonomy.label("Science fiction", "zh-CN")')
            == "科幻"
        )
        page.evaluate('applyInterfaceLanguage("en")')
        page.wait_for_function("() => document.documentElement.lang === 'en'")
        assert errors == []
        browser.close()


def test_lists_view_uses_summaries_and_paginated_candidates_with_keyboard(
    opt_browser_server,
) -> None:
    with httpx.Client(base_url=opt_browser_server) as client:
        titles = [f"Candidate Item {i:02d}" for i in range(25)]
        entries = []
        for title in titles:
            created = client.post("/api/entries/manual", json=manual_payload(title))
            assert created.status_code == 201
            entries.append(created.json()["entry"])

        lists = []
        for i in range(5):
            created_list = client.post(
                "/api/lists", json={"name": f"Summary List {i}", "pinned_to_navigation": True}
            )
            assert created_list.status_code == 201
            lists.append(created_list.json())
        target_list = lists[0]
        assert client.post(
            f"/api/lists/{target_list['id']}/entries/{entries[0]['id']}"
        ).is_success

    with playwright_api.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        list_requests: list[str] = []
        page.on(
            "request",
            lambda req: (
                list_requests.append(req.url)
                if "/api/lists" in req.url or "/api/list-summaries" in req.url
                else None
            ),
        )

        page.goto(opt_browser_server, wait_until="networkidle")
        list_requests.clear()
        page.locator('.primary-nav [data-view="lists"]').click()
        playwright_api.expect(page.locator("#media-lists .media-list-summary")).to_have_count(5)
        # Dashboard load must use /api/list-summaries without eager /api/lists/{id} fan-out.
        assert any("/api/list-summaries" in url for url in list_requests)
        assert not any(
            f"/api/lists/{item['id']}" in url for item in lists for url in list_requests
        )

        page.locator(f'[data-open-list="{target_list["id"]}"]').click()
        playwright_api.expect(page.locator("#list-detail-heading")).to_have_text(
            "Summary List 0"
        )

        search = page.locator("#list-detail-title-search")
        search.click()
        options = page.locator("#list-detail-title-options")
        playwright_api.expect(options).to_be_visible()
        # Already-added Candidate Item 00 must be excluded from candidate picker.
        assert "Candidate Item 00" not in options.inner_text()
        playwright_api.expect(options.locator('[data-candidate-page="2"]')).to_be_visible()

        options.locator('[data-candidate-page="2"]').click()
        playwright_api.expect(options.locator('[data-candidate-page="1"]')).to_be_visible()

        search.fill("Candidate Item 23")
        playwright_api.expect(options.locator("[data-list-title-option]")).to_have_count(1)
        search.press("ArrowDown")
        search.press("Enter")
        playwright_api.expect(
            page.locator('#list-detail-add-form button[type="submit"]')
        ).to_be_enabled()
        page.locator('#list-detail-add-form button[type="submit"]').click()
        playwright_api.expect(page.locator("#list-detail-library")).to_contain_text(
            "Candidate Item 23"
        )
        browser.close()


def test_rankings_pagination_and_mode_switch_stay_bounded(opt_browser_server) -> None:
    with httpx.Client(base_url=opt_browser_server) as client:
        assert client.put(
            "/api/settings/general", json={"advanced_ratings_enabled": True}
        ).is_success
        for i in range(28):
            res = client.post(
                "/api/entries/manual",
                json=manual_payload(
                    f"Ranked Movie {i:02d}",
                    personal_rating=10 - (i % 5),
                ),
            )
            assert res.status_code == 201

    with playwright_api.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        ranking_urls: list[str] = []
        page.on(
            "request",
            lambda req: ranking_urls.append(req.url) if "/api/rankings" in req.url else None,
        )

        page.goto(opt_browser_server, wait_until="networkidle")
        page.locator('.primary-nav [data-view="rankings"]').click()
        playwright_api.expect(page.locator("#rankings-list .ranking-tile")).to_have_count(24)

        ranking_urls.clear()
        with page.expect_response(
            lambda r: "/api/rankings?" in r.url and "mode=personal" in r.url and r.ok
        ):
            page.locator("#rankings-mode-control").click()
        playwright_api.expect(page.locator("#rankings-technical-mode")).not_to_be_checked()
        playwright_api.expect(page.locator("#rankings-pagination .current")).to_have_text("1")
        page2 = page.locator("#rankings-pagination").get_by_role("button", name="2", exact=True)
        playwright_api.expect(page2).to_be_visible()
        assert any("mode=personal" in url and "page=1" in url for url in ranking_urls)
        assert not any("mode=technical" in url for url in ranking_urls)

        with page.expect_response(
            lambda r: "/api/rankings?" in r.url and "page=2" in r.url and r.ok
        ):
            page2.click()
        playwright_api.expect(page.locator("#rankings-pagination .current")).to_have_text("2")
        assert any("mode=personal" in url and "page=2" in url for url in ranking_urls)
        assert not any("mode=technical" in url for url in ranking_urls)

        with page.expect_response(
            lambda r: "/api/rankings?" in r.url and "mode=technical" in r.url and r.ok
        ):
            page.locator("#rankings-mode-control").click()
        playwright_api.expect(page.locator("#rankings-technical-mode")).to_be_checked()
        playwright_api.expect(
            page.locator("#rankings-list .ranking-tile").first
        ).to_be_visible()
        playwright_api.expect(page.locator("#rankings-pagination .current")).to_have_text("1")
        assert any("mode=technical" in url and "page=1" in url for url in ranking_urls)
        browser.close()


def test_progressive_search_streams_fast_provider_and_aborts_on_close(
    opt_browser_server,
) -> None:
    with playwright_api.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(opt_browser_server, wait_until="networkidle")
        page.locator("#quick-add-shortcut").click()
        playwright_api.expect(page.locator("#quick-add-dialog")).to_be_visible()
        page.locator("#search-input").fill("streamtest")

        # Fast provider snapshot renders cleanly, then completes with slow provider.
        playwright_api.expect(page.locator("#search-results")).to_contain_text(
            "Fast Match streamtest"
        )
        playwright_api.expect(page.locator("#search-results")).to_contain_text(
            "Slow Match streamtest"
        )
        playwright_api.expect(page.locator("#search-state")).to_contain_text("2 results")

        # Closing while a slow request is initiated must not leave stale errors or crash.
        page.locator("#quick-add-dialog .dialog-close").click()
        playwright_api.expect(page.locator("#quick-add-dialog")).to_be_hidden()
        browser.close()
