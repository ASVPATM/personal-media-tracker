from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from conftest import manual_payload

from watchtracker.metadata.service import MetadataService
from watchtracker.schemas import SearchResult
from watchtracker.services.ratings import AdvancedRankingService


def test_list_summaries_and_bounded_candidates(client):
    group = client.post("/api/lists", json={"name": "Small list"}).json()
    entries = [
        client.post("/api/entries/manual", json=manual_payload(f"Candidate {i:02}")).json()[
            "entry"
        ]
        for i in range(23)
    ]
    client.post(f"/api/lists/{group['id']}/entries/{entries[0]['id']}")
    summaries = client.get("/api/list-summaries").json()
    assert summaries[0]["item_count"] == 1
    assert "items" not in summaries[0] and "members" not in summaries[0]
    first = client.get(f"/api/lists/{group['id']}/candidates").json()
    second = client.get(f"/api/lists/{group['id']}/candidates?page=2").json()
    assert len(first["items"]) == 20 and first["has_more"]
    assert len(second["items"]) == 2 and not second["has_more"]
    ids = [row["id"] for row in first["items"] + second["items"]]
    assert len(set(ids)) == 22 and entries[0]["id"] not in ids
    found = client.get(f"/api/lists/{group['id']}/candidates?q=Candidate%2022").json()
    assert [row["id"] for row in found["items"]] == [entries[22]["id"]]
    assert client.get("/api/lists/unknown/candidates").status_code == 404
    client.delete(f"/api/lists/{group['id']}")
    assert client.get(f"/api/lists/{group['id']}/candidates").status_code == 404


def test_personal_rankings_do_not_calculate_technical_and_keep_order(client, monkeypatch):
    def unexpected(*_):
        raise AssertionError("Personal rankings must not calculate technical evidence")

    monkeypatch.setattr(AdvancedRankingService, "calculate", unexpected)
    for title, rating in [("Zulu", 8), ("Alpha", 8), ("Highest", 10), ("Unrated", None)]:
        client.post("/api/entries/manual", json=manual_payload(title, personal_rating=rating))
    pages = [
        client.get(f"/api/rankings?mode=personal&page={i}&page_size=1").json()
        for i in [1, 2, 3, 99]
    ]
    assert [page["items"][0]["entry"]["catalog_item"]["canonical_title"] for page in pages] == [
        "Highest",
        "Alpha",
        "Zulu",
        "Zulu",
    ]
    assert [page["items"][0]["rank"] for page in pages] == [1, 2, 3, 3]
    assert all(
        page["total"] == 3 and page["items"][0]["technical_score"] is None for page in pages
    )
    assert client.get("/api/rankings?q=Al&mode=personal").json()["total"] == 1
    assert client.get("/api/rankings?genre=absent&mode=personal").json()["total"] == 0


@pytest.mark.asyncio
async def test_progressive_search_yields_fast_results_and_cancels_slow_work():
    started, cancelled = asyncio.Event(), asyncio.Event()

    class Provider:
        def __init__(self, slug):
            self.definition = SimpleNamespace(slug=slug)

        async def search(self, query, kind):
            if self.definition.slug == "tvmaze":
                return [
                    SearchResult(
                        provider="tvmaze", provider_id="1", title=query, media_type="tv"
                    )
                ]
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    service = MetadataService.__new__(MetadataService)
    service.tmdb = service.wikidata = None
    service._jikan_unavailable_until = 0
    service.registry = SimpleNamespace(
        searchers=lambda _: [Provider("tvmaze"), Provider("kitsu")]
    )
    stream = service.search_progress("Fast title", "tv", timeout=1)
    initial = await anext(stream)
    assert not initial["complete"] and initial["total"] == 2
    first = await asyncio.wait_for(anext(stream), 0.5)
    assert first["results"][0]["title"] == "Fast title" and first["completed"] == 1
    await started.wait()
    await stream.aclose()
    assert cancelled.is_set()


def test_stream_search_preserves_complete_custom_provider_contract(client):
    response = client.get("/api/search/stream?q=Test")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert "no-store" in response.headers["cache-control"]
    import json

    result = json.loads(response.text)
    assert (
        result["complete"]
        and result["results"] == client.get("/api/search?q=Test").json()["results"]
    )


@pytest.mark.parametrize("period", ["all", "year", "90d", "30d"])
def test_insight_projection_matches_orm_activity_semantics(client, monkeypatch, today, period):
    from watchtracker.services import insights

    client.post(
        "/api/entries/manual",
        json=manual_payload(
            "Repeated title",
            personal_rating=8,
            view_count=3,
            watched_date=str(today),
            provider_genres=["Drama"],
        ),
    )
    client.post(
        "/api/entries/manual",
        json=manual_payload("Undated title", view_count=2, watched_date=None),
    )
    actual = client.get(f"/api/insights?period={period}")
    assert actual.status_code == 200
    monkeypatch.setattr(insights, "insight_entries", insights._entries)
    assert actual.json() == client.get(f"/api/insights?period={period}").json()
