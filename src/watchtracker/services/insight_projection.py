"""Small, principal-scoped snapshots for aggregate Insights (no artwork or notes).

The detail/drilldown path still uses EntryOut. This projection preserves the same
activity attributes without constructing ORM graphs or loading provider payloads.
"""

from types import SimpleNamespace

from sqlalchemy import select

from watchtracker.authorization import current_user_id
from watchtracker.models import (
    CatalogItem,
    EpisodeRecord,
    EpisodeViewing,
    SeasonRecord,
    ViewingEvent,
    WatchEntry,
)


def insight_entries(session, principal=None):
    user_id = current_user_id(session, principal)
    entry_fields = (
        "id",
        "catalog_item_id",
        "status",
        "personal_rating",
        "view_count",
        "episode_progress_count",
        "episode_progress_explicit",
        "finished_date",
        "watched_date",
        "genre_additions",
        "genre_removals",
    )
    catalog_fields = (
        "media_type",
        "release_year",
        "released_episode_count",
        "episode_count",
        "runtime_minutes",
        "normalized_genres",
    )
    active = (WatchEntry.user_id == user_id, WatchEntry.deleted_at.is_(None))
    rows = session.execute(
        select(
            *(getattr(WatchEntry, key) for key in entry_fields),
            *(getattr(CatalogItem, key).label("catalog_" + key) for key in catalog_fields),
        )
        .join(CatalogItem)
        .where(*active)
    )
    entries, catalogs = {}, {}
    for row in rows:
        values = row._mapping
        catalog = catalogs.setdefault(
            row.catalog_item_id,
            SimpleNamespace(
                **{key: values["catalog_" + key] for key in catalog_fields}, seasons=[]
            ),
        )
        entries[row.id] = SimpleNamespace(
            **{key: values[key] for key in entry_fields},
            catalog_item=catalog,
            viewing_events=[],
        )
    if not entries:
        return []
    for row in session.execute(
        select(ViewingEvent.entry_id, ViewingEvent.viewed_on)
        .join(WatchEntry, WatchEntry.id == ViewingEvent.entry_id)
        .where(*active, ViewingEvent.deleted_at.is_(None))
    ):
        entries[row.entry_id].viewing_events.append(
            SimpleNamespace(viewed_on=row.viewed_on, deleted_at=None)
        )
    catalog_ids = select(WatchEntry.catalog_item_id).where(*active)
    seasons, episodes = {}, {}
    for row in session.execute(
        select(SeasonRecord.id, SeasonRecord.catalog_item_id, SeasonRecord.removed_at).where(
            SeasonRecord.catalog_item_id.in_(catalog_ids)
        )
    ):
        season = SimpleNamespace(removed_at=row.removed_at, episodes=[])
        seasons[row.id] = season
        catalogs[row.catalog_item_id].seasons.append(season)
    if seasons:
        season_ids = select(SeasonRecord.id).where(
            SeasonRecord.catalog_item_id.in_(catalog_ids)
        )
        for row in session.execute(
            select(
                EpisodeRecord.id,
                EpisodeRecord.season_id,
                EpisodeRecord.air_date,
                EpisodeRecord.runtime_minutes,
                EpisodeRecord.removed_at,
            ).where(EpisodeRecord.season_id.in_(season_ids))
        ):
            episode = SimpleNamespace(**row._mapping, viewings=[])
            episodes[row.id] = episode
            seasons[row.season_id].episodes.append(episode)
        for row in session.execute(
            select(
                EpisodeViewing.entry_id, EpisodeViewing.episode_id, EpisodeViewing.watched_on
            )
            .join(WatchEntry, WatchEntry.id == EpisodeViewing.entry_id)
            .where(*active, EpisodeViewing.deleted_at.is_(None))
        ):
            if row.episode_id in episodes:
                episodes[row.episode_id].viewings.append(
                    SimpleNamespace(**row._mapping, deleted_at=None)
                )
    return list(entries.values())
