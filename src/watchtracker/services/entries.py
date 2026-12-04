from __future__ import annotations

import math
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Text, and_, asc, cast, delete, desc, func, or_, select
from sqlalchemy.orm import Session, selectinload

from watchtracker.authorization import Principal, current_user_id
from watchtracker.catalog_visibility import (
    PUBLIC_METADATA_PROVIDERS,
    catalog_visible_to_user,
)
from watchtracker.models import (
    AuditEvent,
    CatalogItem,
    CatalogMetadataSource,
    EpisodeRecord,
    EpisodeViewing,
    ExternalIdentity,
    SeasonRecord,
    ViewingEvent,
    WatchEntry,
)
from watchtracker.schemas import (
    CatalogData,
    CatalogOut,
    EntryMutationResponse,
    EntryOptions,
    EntryOut,
    EntryPatch,
    MetadataReviewOut,
    PaginatedEntries,
    RatingReviewOut,
    ViewingOut,
)
from watchtracker.services.viewing_policy import ViewingReducer
from watchtracker.taxonomy import (
    INFERENCE_VERSION,
    classify_media_type,
    effective_values,
    infer_taxonomy,
    normalize_title,
)


class EntryNotFound(LookupError):
    pass


class EntryConflict(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _clean_list(values: list[str] | None) -> list[str]:
    return sorted(
        {value.strip() for value in values or [] if value and value.strip()}, key=str.casefold
    )


def _external_ids(data: CatalogData) -> dict[str, str]:
    values = {
        **(data.external_ids or {}),
        "tmdb_movie": data.tmdb_movie_id,
        "tmdb_tv": data.tmdb_tv_id,
        "anilist": data.anilist_id,
        "mal": data.mal_id,
    }
    if data.provider_source and data.provider_id:
        values[data.provider_source] = data.provider_id
    return {
        str(namespace).strip().lower(): str(value).strip()
        for namespace, value in values.items()
        if value not in {None, ""}
    }


def _apply_compatibility_ids(data: CatalogData) -> None:
    data.tmdb_movie_id = data.tmdb_movie_id or data.external_ids.get("tmdb_movie")
    data.tmdb_tv_id = data.tmdb_tv_id or data.external_ids.get("tmdb_tv")
    data.anilist_id = data.anilist_id or data.external_ids.get("anilist")
    data.mal_id = data.mal_id or data.external_ids.get("mal")


def _desired_and_managed_identities(
    *,
    provider_source: str | None,
    provider_id: str | None,
    tmdb_movie_id: Any,
    tmdb_tv_id: Any,
    anilist_id: Any,
    mal_id: Any,
    external_ids: dict[str, str] | None = None,
) -> tuple[dict[str, str], set[str]]:
    desired = {
        namespace: str(value)
        for namespace, value in {
            "tmdb_movie": tmdb_movie_id,
            "tmdb_tv": tmdb_tv_id,
            "anilist": anilist_id,
            "mal": mal_id,
        }.items()
        if value not in {None, ""}
    }
    if provider_source and provider_id:
        namespace = provider_source.strip().lower()
        if namespace.replace("-", "").replace("_", "").isalnum():
            desired[namespace] = str(provider_id)
    desired.update(
        {
            namespace.strip().lower(): str(value).strip()
            for namespace, value in (external_ids or {}).items()
            if namespace and value
        }
    )
    managed = {"tmdb_movie", "tmdb_tv", "anilist", "mal"}
    if provider_source:
        managed.add(provider_source.strip().lower())
    managed.update(desired)
    return desired, managed


def sync_external_identities(
    session: Session,
    catalog: CatalogItem,
    *,
    provenance: str = "catalog",
    external_ids: dict[str, str] | None = None,
    existing_by_namespace: dict[str, ExternalIdentity] | None = None,
) -> None:
    """Mirror compatibility ID columns into the provider-neutral identity ledger."""
    desired, managed = _desired_and_managed_identities(
        provider_source=catalog.provider_source,
        provider_id=catalog.provider_id,
        tmdb_movie_id=catalog.tmdb_movie_id,
        tmdb_tv_id=catalog.tmdb_tv_id,
        anilist_id=catalog.anilist_id,
        mal_id=catalog.mal_id,
        external_ids=external_ids,
    )
    existing = (
        existing_by_namespace
        if existing_by_namespace is not None
        else {
            identity.namespace: identity
            for identity in session.scalars(
                select(ExternalIdentity).where(ExternalIdentity.catalog_item_id == catalog.id)
            )
        }
    )
    for namespace in managed:
        identity = existing.get(namespace)
        value = desired.get(namespace)
        if identity and value is None:
            session.delete(identity)
        elif identity and identity.external_id != value:
            identity.external_id = value
            identity.provenance = provenance
            identity.verified_at = catalog.metadata_fetched_at
        elif not identity and value is not None:
            session.add(
                ExternalIdentity(
                    catalog_item_id=catalog.id,
                    namespace=namespace,
                    external_id=value,
                    provenance=provenance,
                    confidence=1.0,
                    verified_at=catalog.metadata_fetched_at,
                )
            )


def store_metadata_sources(session: Session, catalog: CatalogItem, data: CatalogData) -> None:
    snapshots = list(data.source_snapshots)
    if (
        data.provider_source
        and data.provider_id
        and not any(
            row.provider == data.provider_source and row.provider_id == data.provider_id
            for row in snapshots
        )
    ):
        fields = data.model_dump(
            mode="json",
            exclude={"raw_provider_payload", "source_snapshots", "field_sources"},
        )
        snapshots.append(
            {
                "provider": data.provider_source,
                "provider_id": data.provider_id,
                "fields": fields,
                "external_ids": _external_ids(data),
            }
        )
    for raw in snapshots:
        snapshot = raw if hasattr(raw, "provider") else None
        provider = snapshot.provider if snapshot else raw["provider"]
        provider_id = snapshot.provider_id if snapshot else raw["provider_id"]
        fields = snapshot.fields if snapshot else raw.get("fields", {})
        identities = snapshot.external_ids if snapshot else raw.get("external_ids", {})
        stored = session.scalar(
            select(CatalogMetadataSource).where(
                CatalogMetadataSource.catalog_item_id == catalog.id,
                CatalogMetadataSource.provider == provider,
                CatalogMetadataSource.provider_id == provider_id,
            )
        )
        if stored is None:
            stored = CatalogMetadataSource(
                catalog_item_id=catalog.id,
                provider=provider,
                provider_id=provider_id,
            )
            session.add(stored)
        stored.normalized_data = fields
        stored.external_ids = identities
        stored.fetched_at = _now()
        stored.updated_at = _now()


def _cached_episode_facts(catalog: CatalogItem) -> dict[str, int]:
    value = (catalog.metadata_provenance or {}).get("trackable_episode_count")
    return {"trackable_episode_count": value} if isinstance(value, int) and value >= 0 else {}


def replace_catalog_from_trusted_provider(
    session: Session, catalog: CatalogItem, data: CatalogData
) -> None:
    """Authoritatively replace shared fields using server-fetched provider detail."""

    _apply_compatibility_ids(data)
    was_verified = bool((catalog.metadata_provenance or {}).get("provider_identity_verified"))
    if not (data.provider_source and data.provider_id):
        raise ValueError("Trusted provider detail requires a stable provider identity")
    if not was_verified:
        # A manual/import payload may have pre-claimed this provider ID and stored
        # arbitrary crosswalks or snapshots. None survive the trust promotion.
        session.execute(
            delete(ExternalIdentity).where(ExternalIdentity.catalog_item_id == catalog.id)
        )
        session.execute(
            delete(CatalogMetadataSource).where(
                CatalogMetadataSource.catalog_item_id == catalog.id
            )
        )
        session.flush()
    media_type = classify_media_type(
        data.media_type,
        provider_source=data.provider_source,
        anilist_id=data.anilist_id,
        mal_id=data.mal_id,
        provider_genres=data.provider_genres,
        keywords=data.keywords,
        country=data.country,
        language=data.language,
        # An unverified/manual preclaim is not factual evidence.  In particular,
        # it must not preserve a caller-supplied anime label while trusted TMDb
        # detail identifies an ordinary movie or TV title.
        existing_media_type=catalog.media_type if was_verified else None,
    )
    taxonomy = infer_taxonomy(data.provider_genres, data.keywords, media_type=media_type)
    catalog.canonical_title = data.canonical_title.strip()
    catalog.original_title = data.original_title
    catalog.normalized_title = normalize_title(data.canonical_title)
    catalog.release_year = data.release_year
    catalog.release_date = data.release_date
    catalog.media_type = media_type
    catalog.provider_format = data.provider_format
    catalog.provider_source = data.provider_source
    catalog.provider_id = data.provider_id
    catalog.tmdb_movie_id = data.tmdb_movie_id
    catalog.tmdb_tv_id = data.tmdb_tv_id
    catalog.anilist_id = data.anilist_id
    catalog.mal_id = data.mal_id
    catalog.poster_url = data.poster_url
    catalog.overview = data.overview
    catalog.provider_genres = _clean_list(data.provider_genres)
    catalog.normalized_genres = taxonomy.genres
    catalog.inferred_subgenres = taxonomy.subgenres
    catalog.keywords = _clean_list(data.keywords)
    catalog.country = data.country
    catalog.language = data.language
    catalog.runtime_minutes = data.runtime_minutes
    catalog.episode_count = data.episode_count
    catalog.public_score = data.public_score
    catalog.taste_evidence = taxonomy.taste_evidence
    catalog.metadata_source = data.provider_source
    catalog.metadata_provenance = {
        **taxonomy.provenance,
        **_cached_episode_facts(catalog),
        "provider_identity_verified": True,
        "provider_identity_source": data.provider_source,
    }
    catalog.metadata_field_sources = dict(data.field_sources or {})
    catalog.inference_version = INFERENCE_VERSION
    catalog.metadata_fetched_at = _now()
    catalog.raw_provider_payload = data.raw_provider_payload
    catalog.updated_at = _now()
    sync_external_identities(
        session,
        catalog,
        provenance="provider_detail",
        external_ids=_external_ids(data),
    )
    store_metadata_sources(session, catalog, data)


def _snapshot(entry: WatchEntry) -> dict[str, Any]:
    return {
        "version": entry.version,
        "status": entry.status,
        "personal_rating": entry.personal_rating,
        "view_count": entry.view_count,
        "is_favorite": entry.is_favorite,
        "episode_progress_explicit": entry.episode_progress_explicit,
        "episode_progress_count": entry.episode_progress_count,
        "poster_override_url": entry.poster_override_url,
        "watched_date": entry.watched_date.isoformat() if entry.watched_date else None,
        "deleted": entry.deleted_at is not None,
    }


def _touch(entry: WatchEntry) -> None:
    entry.version = int(entry.version or 0) + 1
    entry.updated_at = _now()


def _audit(
    session: Session,
    entry: WatchEntry,
    action: str,
    source: str,
    before: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditEvent(
            user_id=entry.user_id,
            action=action,
            entity_id=entry.id,
            source=source,
            before_data=before,
            after_data=_snapshot(entry),
        )
    )


def cache_trackable_episode_total(
    session: Session, catalog: CatalogItem, *, today: date
) -> int:
    """Keep undated regular episodes trackable without declaring them released.

    Updated on schedule sync and explicit actions, never per library tile read.
    Also repairs old cached schedules the first time a user edits their progress.
    """
    session.flush()
    total = int(
        session.scalar(
            select(func.count(EpisodeRecord.id))
            .join(SeasonRecord)
            .where(
                SeasonRecord.catalog_item_id == catalog.id,
                SeasonRecord.season_number != 0,
                SeasonRecord.removed_at.is_(None),
                EpisodeRecord.removed_at.is_(None),
                or_(EpisodeRecord.air_date.is_(None), EpisodeRecord.air_date <= today),
            )
        )
        or 0
    )
    catalog.metadata_provenance = {
        **(catalog.metadata_provenance or {}),
        "trackable_episode_count": total,
    }
    return total


def serialize_entry(entry: WatchEntry, *, include_events: bool = True) -> EntryOut:
    catalog = entry.catalog_item
    genres = effective_values(
        catalog.normalized_genres or [], entry.genre_additions or [], entry.genre_removals or []
    )
    subgenres = effective_values(
        catalog.inferred_subgenres or [],
        entry.subgenre_additions or [],
        entry.subgenre_removals or [],
    )
    catalog_out = CatalogOut.model_validate(catalog).model_copy(
        update={
            "poster_override_url": entry.poster_override_url,
            "external_ids": {
                identity.namespace: identity.external_id
                for identity in getattr(catalog, "external_identities", [])
            },
        }
    )
    episode_progress = None
    episodic = catalog.media_type == "tv" or (
        catalog.media_type == "anime"
        and str(catalog.provider_format or "").casefold() not in {"movie", "film"}
    )
    trackable = (catalog.metadata_provenance or {}).get("trackable_episode_count", 0)
    trackable = trackable if isinstance(trackable, int) and trackable >= 0 else 0
    card_episode_total = (
        max(catalog.released_episode_count, trackable)
        if catalog.released_episode_count is not None
        else catalog.episode_count
    )
    if episodic and int(card_episode_total or 0) > 0:
        total = int(card_episode_total or 0)
        watched = entry.episode_progress_count
        if watched is None:
            watched = (
                total
                if entry.status == "watched" and not entry.episode_progress_explicit
                else 0
            )
        episode_progress = {"watched": min(max(int(watched), 0), total), "total": total}
    return EntryOut(
        id=entry.id,
        version=entry.version,
        catalog_item=catalog_out,
        status=entry.status,
        personal_rating=entry.personal_rating,
        notes=entry.notes,
        user_tags=entry.user_tags or [],
        started_date=entry.started_date,
        finished_date=entry.finished_date,
        watched_date=entry.watched_date,
        view_count=entry.view_count,
        is_favorite=entry.is_favorite,
        episode_progress_explicit=entry.episode_progress_explicit,
        episode_progress_count=entry.episode_progress_count,
        episode_progress=episode_progress,
        rewatch_count=entry.rewatch_count,
        effective_genres=genres,
        effective_subgenres=subgenres,
        genre_additions=entry.genre_additions or [],
        genre_removals=entry.genre_removals or [],
        subgenre_additions=entry.subgenre_additions or [],
        subgenre_removals=entry.subgenre_removals or [],
        import_context=entry.import_context or {},
        viewing_events=(
            [
                ViewingOut.model_validate(event)
                for event in entry.viewing_events
                if event.deleted_at is None
            ]
            if include_events
            else []
        ),
        created_at=entry.created_at,
        updated_at=entry.updated_at,
        deleted_at=entry.deleted_at,
    )


class EntryService:
    def __init__(
        self,
        session: Session,
        *,
        today: date,
        principal: Principal | None = None,
        trusted_user_id: str | None = None,
    ):
        self.session = session
        self.today = today
        self.user_id = trusted_user_id or current_user_id(session, principal)

    def _loaded_entry(self, entry_id: str, *, include_deleted: bool = True) -> WatchEntry:
        statement = (
            select(WatchEntry)
            .where(WatchEntry.id == entry_id, WatchEntry.user_id == self.user_id)
            .options(
                selectinload(WatchEntry.catalog_item), selectinload(WatchEntry.viewing_events)
            )
        )
        if not include_deleted:
            statement = statement.where(WatchEntry.deleted_at.is_(None))
        entry = self.session.scalar(statement)
        if not entry:
            raise EntryNotFound("Watch entry not found")
        return entry

    def _catalog_identity_matches(self, data: CatalogData) -> list[CatalogItem]:
        """Resolve global identity rows without implying tenant visibility."""

        _apply_compatibility_ids(data)
        checks: list[Any] = []
        if data.provider_source and data.provider_id:
            checks.append(
                and_(
                    CatalogItem.provider_source == data.provider_source,
                    CatalogItem.provider_id == data.provider_id,
                )
            )
        for column_name in ("tmdb_movie_id", "tmdb_tv_id", "anilist_id", "mal_id"):
            value = getattr(data, column_name)
            if value:
                checks.append(getattr(CatalogItem, column_name) == value)
        matches: dict[str, CatalogItem] = {}
        if checks:
            for found in self.session.scalars(select(CatalogItem).where(or_(*checks))):
                matches[found.id] = found
        external_checks = [
            and_(
                ExternalIdentity.namespace == namespace,
                ExternalIdentity.external_id == external_id,
            )
            for namespace, external_id in _external_ids(data).items()
        ]
        if external_checks:
            for identity in self.session.scalars(
                select(ExternalIdentity).where(or_(*external_checks))
            ):
                found = self.session.get(CatalogItem, identity.catalog_item_id)
                if found is not None:
                    matches[found.id] = found
        return list(matches.values())

    def find_catalog(
        self, data: CatalogData, *, trusted_metadata: bool = False
    ) -> CatalogItem | None:
        _apply_compatibility_ids(data)
        media_type = classify_media_type(
            data.media_type,
            provider_source=data.provider_source,
            anilist_id=data.anilist_id,
            mal_id=data.mal_id,
            provider_genres=data.provider_genres,
            keywords=data.keywords,
            country=data.country,
            language=data.language,
        )
        reusable_identity_matches = [
            found
            for found in self._catalog_identity_matches(data)
            if trusted_metadata
            or catalog_visible_to_user(self.session, user_id=self.user_id, catalog_item=found)
        ]
        if len(reusable_identity_matches) == 1:
            return reusable_identity_matches[0]
        if len(reusable_identity_matches) > 1:
            raise EntryConflict("Provider identities point to different titles")
        checks = bool(_external_ids(data))
        statement = select(CatalogItem).where(
            CatalogItem.normalized_title == normalize_title(data.canonical_title),
            CatalogItem.media_type == media_type,
        )
        if data.release_year is None:
            statement = statement.where(CatalogItem.release_year.is_(None))
        else:
            statement = statement.where(
                or_(
                    CatalogItem.release_year == data.release_year,
                    CatalogItem.release_year.is_(None),
                )
            )
        if checks:
            # Provider-backed incoming metadata may cautiously adopt one unresolved
            # local/imported title, but never another resolved provider record.
            statement = statement.where(
                CatalogItem.provider_source.is_(None),
                CatalogItem.provider_id.is_(None),
                CatalogItem.tmdb_movie_id.is_(None),
                CatalogItem.tmdb_tv_id.is_(None),
                CatalogItem.anilist_id.is_(None),
                CatalogItem.mal_id.is_(None),
            )
        candidates = [
            candidate
            for candidate in self.session.scalars(statement.limit(100))
            if catalog_visible_to_user(
                self.session, user_id=self.user_id, catalog_item=candidate
            )
        ]
        return candidates[0] if len(candidates) == 1 else None

    def _catalog_from_data(
        self, data: CatalogData, *, trusted_metadata: bool = False
    ) -> CatalogItem:
        _apply_compatibility_ids(data)
        if not trusted_metadata and self._catalog_identity_matches(data):
            # Never let an untrusted/manual identity claim attach a caller to an
            # invisible private catalog row. Keep their title as a distinct private
            # item while stripping globally unique identity and source artifacts.
            data = data.model_copy(
                deep=True,
                update={
                    "provider_source": None,
                    "provider_id": None,
                    "tmdb_movie_id": None,
                    "tmdb_tv_id": None,
                    "anilist_id": None,
                    "mal_id": None,
                    "external_ids": {},
                    "source_snapshots": [],
                    "field_sources": {},
                    "raw_provider_payload": None,
                },
            )
        media_type = classify_media_type(
            data.media_type,
            provider_source=data.provider_source,
            anilist_id=data.anilist_id,
            mal_id=data.mal_id,
            provider_genres=data.provider_genres,
            keywords=data.keywords,
            country=data.country,
            language=data.language,
        )
        taxonomy = infer_taxonomy(data.provider_genres, data.keywords, media_type=media_type)
        provenance = dict(taxonomy.provenance)
        if trusted_metadata and data.provider_source and data.provider_id:
            provenance.update(
                {
                    "provider_identity_verified": True,
                    "provider_identity_source": data.provider_source,
                }
            )
        catalog = CatalogItem(
            canonical_title=data.canonical_title.strip(),
            original_title=data.original_title,
            normalized_title=normalize_title(data.canonical_title),
            release_year=data.release_year,
            release_date=data.release_date,
            media_type=media_type,
            provider_format=data.provider_format,
            provider_source=data.provider_source,
            provider_id=data.provider_id,
            tmdb_movie_id=data.tmdb_movie_id,
            tmdb_tv_id=data.tmdb_tv_id,
            anilist_id=data.anilist_id,
            mal_id=data.mal_id,
            poster_url=data.poster_url,
            overview=data.overview,
            provider_genres=_clean_list(data.provider_genres),
            normalized_genres=taxonomy.genres,
            inferred_subgenres=taxonomy.subgenres,
            keywords=_clean_list(data.keywords),
            country=data.country,
            language=data.language,
            runtime_minutes=data.runtime_minutes,
            episode_count=data.episode_count,
            public_score=data.public_score,
            taste_evidence=taxonomy.taste_evidence,
            metadata_source=data.provider_source or "manual",
            metadata_provenance=provenance,
            metadata_field_sources=data.field_sources,
            inference_version=INFERENCE_VERSION,
            metadata_fetched_at=_now() if data.provider_source else None,
            raw_provider_payload=data.raw_provider_payload,
        )
        self.session.add(catalog)
        self.session.flush()
        sync_external_identities(
            self.session,
            catalog,
            provenance="provider_detail" if trusted_metadata else "catalog",
            external_ids=_external_ids(data),
        )
        store_metadata_sources(self.session, catalog, data)
        return catalog

    def _merge_catalog(
        self, catalog: CatalogItem, data: CatalogData, *, trusted_metadata: bool = False
    ) -> None:
        """Fill metadata gaps without erasing provider data or user overrides."""
        _apply_compatibility_ids(data)
        verified_shared = bool(
            (catalog.metadata_provenance or {}).get("provider_identity_verified")
        )
        trusted_identity = bool(trusted_metadata and data.provider_source and data.provider_id)
        # Imports and manual callers reach this helper directly in a few workflows.
        # They may attach a private WatchEntry to a verified shared identity, but
        # never change globally visible provider-owned fields.
        if trusted_identity:
            replace_catalog_from_trusted_provider(self.session, catalog, data)
            return
        if verified_shared:
            return
        for field in (
            "original_title",
            "release_year",
            "release_date",
            "provider_format",
            "provider_source",
            "provider_id",
            "tmdb_movie_id",
            "tmdb_tv_id",
            "anilist_id",
            "mal_id",
            "poster_url",
            "overview",
            "country",
            "language",
            "runtime_minutes",
            "episode_count",
            "public_score",
        ):
            if getattr(catalog, field) in (None, "") and getattr(data, field) not in (None, ""):
                setattr(catalog, field, getattr(data, field))
        catalog.media_type = classify_media_type(
            data.media_type,
            provider_source=data.provider_source or catalog.provider_source,
            anilist_id=data.anilist_id or catalog.anilist_id,
            mal_id=data.mal_id or catalog.mal_id,
            provider_genres=[*(catalog.provider_genres or []), *data.provider_genres],
            keywords=[*(catalog.keywords or []), *data.keywords],
            country=data.country or catalog.country,
            language=data.language or catalog.language,
            existing_media_type=catalog.media_type,
        )
        if data.provider_genres or data.keywords:
            catalog.provider_genres = _clean_list(
                [*(catalog.provider_genres or []), *data.provider_genres]
            )
            catalog.keywords = _clean_list([*(catalog.keywords or []), *data.keywords])
            taxonomy = infer_taxonomy(
                catalog.provider_genres, catalog.keywords, media_type=catalog.media_type
            )
            catalog.normalized_genres = taxonomy.genres
            catalog.inferred_subgenres = taxonomy.subgenres
            catalog.taste_evidence = taxonomy.taste_evidence
            provenance = {**taxonomy.provenance, **_cached_episode_facts(catalog)}
            if (catalog.metadata_provenance or {}).get("provider_identity_verified"):
                provenance.update(
                    {
                        "provider_identity_verified": True,
                        "provider_identity_source": (catalog.metadata_provenance or {}).get(
                            "provider_identity_source"
                        ),
                    }
                )
            catalog.metadata_provenance = provenance
            catalog.inference_version = INFERENCE_VERSION
        catalog.updated_at = _now()
        catalog.metadata_field_sources = {
            **(catalog.metadata_field_sources or {}),
            **(data.field_sources or {}),
        }
        if trusted_metadata and data.provider_source and data.provider_id:
            catalog.metadata_provenance = {
                **(catalog.metadata_provenance or {}),
                "provider_identity_verified": True,
                "provider_identity_source": data.provider_source,
            }
        sync_external_identities(
            self.session,
            catalog,
            provenance="provider_detail" if trusted_metadata else "catalog",
            external_ids=_external_ids(data),
        )
        store_metadata_sources(self.session, catalog, data)

    def apply_metadata(
        self,
        entry_id: str,
        data: CatalogData,
        *,
        source: str = "ui",
        trusted_metadata: bool = False,
        commit: bool = True,
    ) -> EntryOut:
        _apply_compatibility_ids(data)
        entry = self._loaded_entry(entry_id, include_deleted=False)
        catalog = entry.catalog_item
        matched = self.find_catalog(data, trusted_metadata=trusted_metadata)
        before = _snapshot(entry)
        if trusted_metadata and data.provider_source and data.provider_id:
            incoming_identities = _external_ids(data)
            existing_identities = {
                namespace: value
                for namespace, value in {
                    "tmdb_movie": catalog.tmdb_movie_id,
                    "tmdb_tv": catalog.tmdb_tv_id,
                    "anilist": catalog.anilist_id,
                    "mal": catalog.mal_id,
                    catalog.provider_source or "": catalog.provider_id,
                }.items()
                if namespace and value
            }
            existing_identities.update(
                {
                    row.namespace: row.external_id
                    for row in self.session.scalars(
                        select(ExternalIdentity).where(
                            ExternalIdentity.catalog_item_id == catalog.id
                        )
                    )
                }
            )
            same_identity = any(
                existing_identities.get(namespace) == value
                for namespace, value in incoming_identities.items()
            )
            if not same_identity:
                target = (
                    matched
                    if matched is not None and matched.id != catalog.id
                    else self._catalog_from_data(data, trusted_metadata=True)
                )
                if matched is not None and matched.id != catalog.id:
                    replace_catalog_from_trusted_provider(self.session, target, data)
                duplicate = self.session.scalar(
                    select(WatchEntry).where(
                        WatchEntry.user_id == self.user_id,
                        WatchEntry.catalog_item_id == target.id,
                        WatchEntry.id != entry.id,
                    )
                )
                if duplicate is not None:
                    raise EntryConflict(
                        "That provider title is already attached to another entry"
                    )
                entry.catalog_item = target
                _touch(entry)
                _audit(self.session, entry, "metadata_enrich", source, before)
                if commit:
                    self.session.commit()
                else:
                    self.session.flush()
                return serialize_entry(entry)
            replace_catalog_from_trusted_provider(self.session, catalog, data)
            _touch(entry)
            _audit(self.session, entry, "metadata_enrich", source, before)
            if commit:
                self.session.commit()
            else:
                self.session.flush()
            return serialize_entry(entry)
        if matched and matched.id != catalog.id:
            raise EntryConflict("That provider title is already attached to another entry")
        media_type = classify_media_type(
            data.media_type,
            provider_source=data.provider_source,
            anilist_id=data.anilist_id,
            mal_id=data.mal_id,
            provider_genres=data.provider_genres,
            keywords=data.keywords,
            country=data.country,
            language=data.language,
            existing_media_type=catalog.media_type,
        )
        taxonomy = infer_taxonomy(data.provider_genres, data.keywords, media_type=media_type)
        catalog.canonical_title = data.canonical_title.strip()
        catalog.original_title = data.original_title
        catalog.normalized_title = normalize_title(data.canonical_title)
        catalog.release_year = data.release_year
        catalog.release_date = data.release_date
        catalog.media_type = media_type
        catalog.provider_format = data.provider_format
        catalog.provider_source = data.provider_source
        catalog.provider_id = data.provider_id
        catalog.tmdb_movie_id = data.tmdb_movie_id
        catalog.tmdb_tv_id = data.tmdb_tv_id
        catalog.anilist_id = data.anilist_id
        catalog.mal_id = data.mal_id
        catalog.poster_url = data.poster_url
        catalog.overview = data.overview
        catalog.provider_genres = _clean_list(data.provider_genres)
        catalog.normalized_genres = taxonomy.genres
        catalog.inferred_subgenres = taxonomy.subgenres
        catalog.keywords = _clean_list(data.keywords)
        catalog.country = data.country
        catalog.language = data.language
        catalog.runtime_minutes = data.runtime_minutes
        catalog.episode_count = data.episode_count
        catalog.public_score = data.public_score
        catalog.taste_evidence = taxonomy.taste_evidence
        catalog.metadata_source = data.provider_source or "manual"
        catalog.metadata_provenance = {
            **taxonomy.provenance,
            **_cached_episode_facts(catalog),
            **(
                {
                    "provider_identity_verified": True,
                    "provider_identity_source": data.provider_source,
                }
                if trusted_metadata and data.provider_source and data.provider_id
                else {}
            ),
        }
        catalog.metadata_field_sources = data.field_sources
        catalog.inference_version = INFERENCE_VERSION
        catalog.metadata_fetched_at = _now()
        catalog.raw_provider_payload = data.raw_provider_payload
        catalog.updated_at = _now()
        _touch(entry)
        sync_external_identities(
            self.session,
            catalog,
            provenance="provider_detail" if trusted_metadata else source,
            external_ids=_external_ids(data),
        )
        store_metadata_sources(self.session, catalog, data)
        _audit(self.session, entry, "metadata_enrich", source, before)
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return serialize_entry(entry)

    def create_or_handle_duplicate(
        self,
        data: CatalogData,
        options: EntryOptions,
        *,
        source: str = "ui",
        if_existing: str = "return_existing",
        default_watched_date: bool = True,
        trusted_metadata: bool = False,
        commit: bool = True,
    ) -> EntryMutationResponse:
        catalog = self.find_catalog(data, trusted_metadata=trusted_metadata)
        if catalog:
            # Manual/import payloads may legitimately attach a personal entry to a
            # verified shared identity, but they must never mutate provider-owned
            # catalog fields. Provider detail resolution is the only writer allowed
            # to enrich an already verified public row.
            verified_shared = bool(
                (catalog.metadata_provenance or {}).get("provider_identity_verified")
            )
            if trusted_metadata or not verified_shared:
                self._merge_catalog(catalog, data, trusted_metadata=trusted_metadata)
            existing = self.session.scalar(
                select(WatchEntry)
                .where(
                    WatchEntry.catalog_item_id == catalog.id,
                    WatchEntry.user_id == self.user_id,
                )
                .options(
                    selectinload(WatchEntry.catalog_item),
                    selectinload(WatchEntry.viewing_events),
                )
            )
            if existing:
                if if_existing == "rewatch":
                    self._add_viewing(
                        existing, options.watched_date or self.today, source=source
                    )
                    action = "rewatched"
                elif if_existing == "mark_watched" and existing.view_count == 0:
                    self._add_viewing(
                        existing, options.watched_date or self.today, source=source
                    )
                    existing.status = "watched"
                    action = "marked_watched"
                else:
                    action = "existing"
                if existing.deleted_at and if_existing != "return_existing":
                    existing.deleted_at = None
                if commit:
                    self.session.commit()
                else:
                    self.session.flush()
                return EntryMutationResponse(
                    entry=serialize_entry(existing),
                    created=False,
                    duplicate=True,
                    action=action,
                )
        else:
            catalog = self._catalog_from_data(data, trusted_metadata=trusted_metadata)

        view_count = options.view_count
        if view_count is None:
            view_count = 1 if options.status == "watched" else 0
        watched_on = options.watched_date
        if (
            options.status == "watched"
            and view_count > 0
            and watched_on is None
            and default_watched_date
        ):
            watched_on = self.today
        requested_view_count = view_count
        entry = WatchEntry(
            user_id=self.user_id,
            catalog_item=catalog,
            status=options.status,
            personal_rating=options.personal_rating,
            notes=options.notes or None,
            user_tags=_clean_list(options.user_tags),
            started_date=options.started_date,
            finished_date=options.finished_date,
            watched_date=watched_on,
            view_count=0,
        )
        self.session.add(entry)
        self.session.flush()
        # A dated completion is durable evidence. A larger imported/manual aggregate is
        # retained as a claim instead of manufacturing additional viewing dates.
        if requested_view_count > 0 and watched_on:
            ViewingReducer(self.session, user_id=self.user_id).record_title_completion(
                entry,
                viewed_on=watched_on,
                source=source,
                occurred_at=datetime.combine(watched_on, datetime.min.time(), tzinfo=UTC),
            )
        entry.view_count = requested_view_count
        if requested_view_count > 1:
            ViewingReducer(self.session, user_id=self.user_id).record_progress_claim(
                entry,
                provider=source,
                source_key=f"entry-create:{entry.id}",
                claim={"view_count": requested_view_count},
                accepted_values={"view_count": requested_view_count},
            )
        _audit(self.session, entry, "create", source)
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return EntryMutationResponse(
            entry=serialize_entry(entry), created=True, action="created"
        )

    def add_existing_catalog(
        self,
        catalog_item_id: str,
        *,
        status: str = "plan_to_watch",
        options: EntryOptions | None = None,
        if_existing: str = "return_existing",
        source: str = "shared_list",
    ) -> EntryMutationResponse:
        """Track a shared catalog title without reading another user's WatchEntry."""
        catalog = self.session.get(CatalogItem, catalog_item_id)
        if catalog is None or not catalog_visible_to_user(
            self.session, user_id=self.user_id, catalog_item=catalog
        ):
            raise EntryNotFound("Catalog title not found")
        options = options or EntryOptions(status=status, view_count=0)
        existing = self.session.scalar(
            select(WatchEntry)
            .where(
                WatchEntry.user_id == self.user_id,
                WatchEntry.catalog_item_id == catalog_item_id,
            )
            .options(
                selectinload(WatchEntry.catalog_item).selectinload(
                    CatalogItem.external_identities
                ),
                selectinload(WatchEntry.viewing_events),
            )
        )
        if existing is not None:
            action = "existing"
            if if_existing == "rewatch":
                self._add_viewing(existing, options.watched_date or self.today, source=source)
                action = "rewatched"
            elif if_existing == "mark_watched" and existing.view_count == 0:
                self._add_viewing(existing, options.watched_date or self.today, source=source)
                existing.status = "watched"
                action = "marked_watched"
            if existing.deleted_at is not None:
                existing.deleted_at = None
                existing.status = options.status
                _touch(existing)
                _audit(self.session, existing, "restore", source)
                action = "restored"
            if action != "existing":
                self.session.commit()
            return EntryMutationResponse(
                entry=serialize_entry(existing),
                created=False,
                duplicate=True,
                action=action,
            )
        view_count = options.view_count
        if view_count is None:
            view_count = 1 if options.status == "watched" else 0
        watched_on = options.watched_date
        if options.status == "watched" and view_count > 0 and watched_on is None:
            watched_on = self.today
        entry = WatchEntry(
            user_id=self.user_id,
            catalog_item=catalog,
            status=options.status,
            personal_rating=options.personal_rating,
            notes=options.notes or None,
            user_tags=_clean_list(options.user_tags),
            started_date=options.started_date,
            finished_date=options.finished_date,
            watched_date=watched_on,
            view_count=0,
        )
        self.session.add(entry)
        self.session.flush()
        if view_count > 0 and watched_on:
            ViewingReducer(self.session, user_id=self.user_id).record_title_completion(
                entry,
                viewed_on=watched_on,
                source=source,
                occurred_at=datetime.combine(watched_on, datetime.min.time(), tzinfo=UTC),
            )
        entry.view_count = view_count
        if view_count > 1:
            ViewingReducer(self.session, user_id=self.user_id).record_progress_claim(
                entry,
                provider=source,
                source_key=f"catalog-add:{entry.id}",
                claim={"view_count": view_count},
                accepted_values={"view_count": view_count},
            )
        _audit(self.session, entry, "create", source)
        self.session.commit()
        return EntryMutationResponse(
            entry=serialize_entry(entry), created=True, action="created"
        )

    def get(self, entry_id: str) -> EntryOut:
        return serialize_entry(self._loaded_entry(entry_id))

    def metadata_review(self, *, after_entry_id: str | None = None) -> MetadataReviewOut:
        supported_identity = CatalogItem.external_identities.any(
            ExternalIdentity.namespace.in_(
                {
                    "tmdb_movie",
                    "tmdb_tv",
                    "tvmaze",
                    "anilist",
                    "mal",
                    "kitsu",
                    "wikidata",
                }
            )
        )
        missing_identity = ~supported_identity
        needs_provider_reverification = and_(
            CatalogItem.provider_source.in_(PUBLIC_METADATA_PROVIDERS),
            CatalogItem.provider_id.is_not(None),
            CatalogItem.metadata_provenance["provider_identity_verified"]
            .as_boolean()
            .is_not(True),
        )
        filters = (
            WatchEntry.user_id == self.user_id,
            WatchEntry.deleted_at.is_(None),
            or_(missing_identity, needs_provider_reverification),
        )
        total = (
            self.session.scalar(
                select(func.count()).select_from(WatchEntry).join(CatalogItem).where(*filters)
            )
            or 0
        )

        statement = select(WatchEntry).join(CatalogItem).where(*filters)
        if after_entry_id:
            current = self._loaded_entry(after_entry_id)
            cursor_title = current.catalog_item.normalized_title
            statement = statement.where(
                or_(
                    CatalogItem.normalized_title > cursor_title,
                    and_(
                        CatalogItem.normalized_title == cursor_title,
                        WatchEntry.id > current.id,
                    ),
                )
            )
        entry = self.session.scalar(
            statement.order_by(CatalogItem.normalized_title, WatchEntry.id)
            .limit(1)
            .options(selectinload(WatchEntry.catalog_item))
        )
        return MetadataReviewOut(
            total=total,
            entry=serialize_entry(entry, include_events=False) if entry else None,
        )

    def rating_review(
        self, *, after_entry_id: str | None = None, scope: str = "missing"
    ) -> RatingReviewOut:
        # Missing ratings are actionable work; already-rated titles are an optional
        # browse queue, not an ever-growing count of unfinished maintenance.
        filters = (
            WatchEntry.user_id == self.user_id,
            WatchEntry.deleted_at.is_(None),
            WatchEntry.personal_rating.is_not(None)
            if scope == "rated"
            else and_(
                WatchEntry.personal_rating.is_(None),
                or_(
                    WatchEntry.status.in_(("watched", "watching", "rewatching", "dropped")),
                    WatchEntry.view_count > 0,
                ),
            ),
        )
        total = (
            self.session.scalar(select(func.count()).select_from(WatchEntry).where(*filters))
            or 0
        )
        statement = select(WatchEntry).join(CatalogItem).where(*filters)
        if after_entry_id:
            current = self._loaded_entry(after_entry_id)
            cursor_title = current.catalog_item.normalized_title
            statement = statement.where(
                or_(
                    CatalogItem.normalized_title > cursor_title,
                    and_(
                        CatalogItem.normalized_title == cursor_title,
                        WatchEntry.id > current.id,
                    ),
                )
            )
        entry = self.session.scalar(
            statement.order_by(CatalogItem.normalized_title, WatchEntry.id)
            .limit(1)
            .options(selectinload(WatchEntry.catalog_item))
        )
        return RatingReviewOut(
            total=total,
            entry=serialize_entry(entry, include_events=False) if entry else None,
        )

    def list(
        self,
        *,
        page: int = 1,
        page_size: int = 24,
        sort: str = "recently_watched",
        direction: str = "desc",
        media_type: str | None = None,
        status: str | None = None,
        genre: str | None = None,
        year_min: int | None = None,
        year_max: int | None = None,
        rating_min: float | None = None,
        rating_max: float | None = None,
        rated: str = "all",
        q: str | None = None,
        include_deleted: bool = False,
    ) -> PaginatedEntries:
        filters = [WatchEntry.user_id == self.user_id]
        if not include_deleted:
            filters.append(WatchEntry.deleted_at.is_(None))
        if media_type:
            filters.append(CatalogItem.media_type == media_type)
        if status == "active":
            filters.append(WatchEntry.status.in_(("watching", "rewatching")))
        elif status:
            filters.append(WatchEntry.status == status)
        if year_min is not None:
            filters.append(CatalogItem.release_year >= year_min)
        if year_max is not None:
            filters.append(CatalogItem.release_year <= year_max)
        if rating_min is not None:
            filters.append(WatchEntry.personal_rating >= rating_min)
        if rating_max is not None:
            filters.append(WatchEntry.personal_rating <= rating_max)
        if rated == "rated":
            filters.append(WatchEntry.personal_rating.is_not(None))
        elif rated == "unrated":
            filters.append(WatchEntry.personal_rating.is_(None))
        if q:
            filters.append(func.lower(CatalogItem.canonical_title).contains(q.strip().lower()))
        if genre:
            needle = genre.strip().lower()
            derived_genres = func.lower(cast(CatalogItem.normalized_genres, Text)).contains(
                needle
            )
            derived_subgenres = func.lower(cast(CatalogItem.inferred_subgenres, Text)).contains(
                needle
            )
            removed_genres = func.lower(cast(WatchEntry.genre_removals, Text)).contains(needle)
            removed_subgenres = func.lower(cast(WatchEntry.subgenre_removals, Text)).contains(
                needle
            )
            filters.append(
                or_(
                    and_(derived_genres, ~removed_genres),
                    and_(derived_subgenres, ~removed_subgenres),
                    func.lower(cast(WatchEntry.genre_additions, Text)).contains(needle),
                    func.lower(cast(WatchEntry.subgenre_additions, Text)).contains(needle),
                )
            )

        base = select(WatchEntry).join(CatalogItem).where(*filters)
        total = self.session.scalar(select(func.count()).select_from(base.subquery())) or 0
        columns = {
            "recently_watched": func.coalesce(WatchEntry.watched_date, date(1, 1, 1)),
            "recently_added": WatchEntry.created_at,
            "personal_rating": func.coalesce(WatchEntry.personal_rating, -1),
            "title": func.lower(CatalogItem.canonical_title),
            "release_year": func.coalesce(CatalogItem.release_year, 0),
            "media_type": CatalogItem.media_type,
            "favorites": WatchEntry.is_favorite,
        }
        order_column = columns[sort]
        order = asc(order_column) if direction == "asc" else desc(order_column)
        statement = (
            base.order_by(order, asc(func.lower(CatalogItem.canonical_title)), WatchEntry.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
            .options(
                selectinload(WatchEntry.catalog_item), selectinload(WatchEntry.viewing_events)
            )
        )
        items = [
            serialize_entry(entry, include_events=False)
            for entry in self.session.scalars(statement)
        ]
        return PaginatedEntries(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=math.ceil(total / page_size) if total else 0,
        )

    def patch(
        self,
        entry_id: str,
        patch: EntryPatch,
        *,
        source: str = "ui",
        expected_version: int | None = None,
        commit: bool = True,
    ) -> EntryOut:
        entry = self._loaded_entry(entry_id, include_deleted=False)
        if expected_version is not None and entry.version != expected_version:
            raise EntryConflict(
                f"Entry changed on another device (expected version {expected_version}, current version {entry.version})."
            )
        before = _snapshot(entry)
        fields = patch.model_fields_set
        if {"started_date", "finished_date"} & fields:
            started = patch.started_date if "started_date" in fields else entry.started_date
            finished = patch.finished_date if "finished_date" in fields else entry.finished_date
            if started and finished and finished < started:
                raise EntryConflict("Finished date cannot be before started date.")
        if "status" in fields and patch.status:
            if (
                patch.status == "watched"
                and entry.view_count == 0
                and "view_count" not in fields
            ):
                self._add_viewing(
                    entry,
                    patch.watched_date or self.today,
                    source=source,
                    audit=False,
                    bump_version=False,
                )
            entry.status = patch.status
        if "view_count" in fields and patch.view_count is not None:
            active_events = [
                event for event in entry.viewing_events if event.deleted_at is None
            ]
            dated_events = sum(1 for event in active_events if event.viewed_on)
            if patch.view_count < len(active_events) or patch.view_count < dated_events:
                raise EntryConflict(
                    "view_count cannot be lower than the stored viewing history"
                )
            if entry.status == "watched" and patch.view_count == 0:
                raise EntryConflict("watched entries must have at least one completed viewing")
            entry.view_count = patch.view_count
        if "episode_progress_count" in fields:
            if patch.episode_progress_count is None:
                raise EntryConflict("episode progress must be a whole number")
            self._set_episode_progress(entry, patch.episode_progress_count)
        for field in (
            "personal_rating",
            "notes",
            "started_date",
            "finished_date",
            "watched_date",
            "is_favorite",
        ):
            if field in fields:
                setattr(entry, field, getattr(patch, field))
        for field in (
            "user_tags",
            "genre_additions",
            "genre_removals",
            "subgenre_additions",
            "subgenre_removals",
        ):
            if field in fields:
                setattr(entry, field, _clean_list(getattr(patch, field)))
        _touch(entry)
        _audit(self.session, entry, "edit", source, before)
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return serialize_entry(entry)

    def _set_episode_progress(self, entry: WatchEntry, watched: int) -> None:
        catalog = entry.catalog_item
        episodic = catalog.media_type == "tv" or (
            catalog.media_type == "anime"
            and str(catalog.provider_format or "").casefold() not in {"movie", "film"}
        )
        if not episodic:
            raise EntryConflict("episode progress is available only for episodic TV and anime")
        episode_statement = (
            select(EpisodeRecord)
            .join(SeasonRecord)
            .where(
                SeasonRecord.catalog_item_id == entry.catalog_item_id,
                SeasonRecord.removed_at.is_(None),
                EpisodeRecord.removed_at.is_(None),
            )
            .order_by(
                SeasonRecord.season_number,
                EpisodeRecord.episode_number,
                EpisodeRecord.id,
            )
        )
        if catalog.released_episode_count is not None:
            episode_statement = episode_statement.where(
                or_(EpisodeRecord.air_date.is_(None), EpisodeRecord.air_date <= self.today),
            )
        episodes = list(self.session.scalars(episode_statement))
        trackable = cache_trackable_episode_total(self.session, catalog, today=self.today)
        total = (
            max(int(catalog.released_episode_count), trackable)
            if catalog.released_episode_count is not None
            else max(int(catalog.episode_count or 0), len(episodes))
        )
        if total <= 0:
            raise EntryConflict("episode progress needs a known total episode count")
        if watched > total:
            raise EntryConflict(f"episode progress cannot exceed the known total of {total}")

        existing = {
            row.episode_id: row
            for row in self.session.scalars(
                select(EpisodeViewing).where(
                    EpisodeViewing.entry_id == entry.id,
                    EpisodeViewing.user_id == self.user_id,
                )
            )
        }
        desired_ids = {episode.id for episode in episodes[:watched]}
        assumed_date = entry.finished_date or entry.watched_date or self.today
        for episode_id, viewing in existing.items():
            if episode_id not in desired_ids:
                self.session.delete(viewing)
        for episode in episodes[:watched]:
            if episode.id not in existing:
                self.session.add(
                    EpisodeViewing(
                        user_id=self.user_id,
                        episode_id=episode.id,
                        entry_id=entry.id,
                        watched_on=assumed_date,
                        source="ui",
                    )
                )
        entry.episode_progress_explicit = True
        entry.episode_progress_count = watched

    def set_poster_override(
        self, entry_id: str, poster_url: str | None, *, source: str = "ui"
    ) -> EntryOut:
        entry = self._loaded_entry(entry_id, include_deleted=False)
        before = _snapshot(entry)
        entry.poster_override_url = poster_url
        _touch(entry)
        _audit(self.session, entry, "poster_override", source, before)
        self.session.commit()
        return serialize_entry(entry)

    def _add_viewing(
        self,
        entry: WatchEntry,
        viewed_on: date | None,
        *,
        source: str,
        source_key: str | None = None,
        audit: bool = True,
        bump_version: bool = True,
    ) -> ViewingEvent:
        before = _snapshot(entry)
        event, _outcome = ViewingReducer(
            self.session, user_id=self.user_id
        ).record_title_completion(
            entry,
            viewed_on=viewed_on,
            source=source,
            source_key=source_key,
            explicit_rewatch=entry.view_count > 0,
            occurred_at=(
                datetime.combine(viewed_on, datetime.min.time(), tzinfo=UTC)
                if viewed_on
                else None
            ),
        )
        if bump_version:
            _touch(entry)
        else:
            entry.updated_at = _now()
        if audit:
            _audit(
                self.session,
                entry,
                "rewatch" if entry.view_count > 1 else "first_watch",
                source,
                before,
            )
        self.session.flush()
        return event

    def add_viewing(
        self, entry_id: str, viewed_on: date | None, *, source: str = "ui"
    ) -> EntryOut:
        entry = self._loaded_entry(entry_id, include_deleted=False)
        self._add_viewing(
            entry, viewed_on if viewed_on is not None else self.today, source=source
        )
        if entry.status in {"plan_to_watch", "watching"}:
            entry.status = "watched"
        self.session.commit()
        return serialize_entry(entry)

    def delete_viewing(self, entry_id: str, event_id: str, *, source: str = "ui") -> EntryOut:
        entry = self._loaded_entry(entry_id, include_deleted=False)
        event = next((item for item in entry.viewing_events if item.id == event_id), None)
        if not event:
            raise EntryNotFound("Viewing event not found for this entry")
        if entry.view_count <= 0:
            raise EntryConflict("view_count is already zero")
        before = _snapshot(entry)
        ViewingReducer(self.session, user_id=self.user_id).tombstone_title_occurrence(
            entry, event
        )
        _audit(self.session, entry, "delete_viewing", source, before)
        self.session.commit()
        return serialize_entry(entry)

    def soft_delete(self, entry_id: str, *, source: str = "ui") -> None:
        entry = self._loaded_entry(entry_id, include_deleted=False)
        before = _snapshot(entry)
        entry.deleted_at = _now()
        _touch(entry)
        _audit(self.session, entry, "soft_delete", source, before)
        self.session.commit()

    def restore(self, entry_id: str, *, source: str = "ui") -> EntryOut:
        entry = self._loaded_entry(entry_id)
        if entry.deleted_at is None:
            raise EntryConflict("Entry is not deleted")
        before = _snapshot(entry)
        entry.deleted_at = None
        _touch(entry)
        _audit(self.session, entry, "restore", source, before)
        self.session.commit()
        return serialize_entry(entry)


def load_active_entries(
    session: Session, principal: Principal | None = None
) -> list[WatchEntry]:
    user_id = current_user_id(session, principal)
    return list(
        session.scalars(
            select(WatchEntry)
            .where(
                WatchEntry.user_id == user_id,
                WatchEntry.deleted_at.is_(None),
            )
            .options(
                selectinload(WatchEntry.catalog_item), selectinload(WatchEntry.viewing_events)
            )
        )
    )


def refresh_catalog_taxonomy(session: Session) -> int:
    """Refresh versioned taxonomy and strongly evidenced media classifications."""
    rows = session.execute(
        select(
            CatalogItem.id,
            CatalogItem.media_type,
            CatalogItem.provider_source,
            CatalogItem.provider_id,
            CatalogItem.tmdb_movie_id,
            CatalogItem.tmdb_tv_id,
            CatalogItem.anilist_id,
            CatalogItem.mal_id,
            CatalogItem.provider_genres,
            CatalogItem.keywords,
            CatalogItem.country,
            CatalogItem.language,
            CatalogItem.inference_version,
        )
    ).all()
    if not rows:
        return 0

    existing_identity_values: dict[str, dict[str, str]] = {}
    for catalog_item_id, namespace, external_id in session.execute(
        select(
            ExternalIdentity.catalog_item_id,
            ExternalIdentity.namespace,
            ExternalIdentity.external_id,
        )
    ):
        existing_identity_values.setdefault(catalog_item_id, {})[namespace] = external_id

    target_ids: list[str] = []
    for row in rows:
        classified = classify_media_type(
            row.media_type,
            provider_source=row.provider_source,
            anilist_id=row.anilist_id,
            mal_id=row.mal_id,
            provider_genres=row.provider_genres or [],
            keywords=row.keywords or [],
            country=row.country,
            language=row.language,
        )
        needs_taxonomy = (
            classified != row.media_type or row.inference_version != INFERENCE_VERSION
        )
        desired, managed = _desired_and_managed_identities(
            provider_source=row.provider_source,
            provider_id=row.provider_id,
            tmdb_movie_id=row.tmdb_movie_id,
            tmdb_tv_id=row.tmdb_tv_id,
            anilist_id=row.anilist_id,
            mal_id=row.mal_id,
        )
        stored_identities = existing_identity_values.get(row.id, {})
        needs_identity_sync = any(
            stored_identities.get(namespace) != desired.get(namespace) for namespace in managed
        )
        if needs_taxonomy or needs_identity_sync:
            target_ids.append(row.id)

    if not target_ids:
        return 0

    if len(target_ids) == len(rows):
        catalogs = list(session.scalars(select(CatalogItem)))
        identities = list(session.scalars(select(ExternalIdentity)))
    else:
        catalogs = []
        identities = []
        for start in range(0, len(target_ids), 450):
            chunk = target_ids[start : start + 450]
            catalogs.extend(
                session.scalars(select(CatalogItem).where(CatalogItem.id.in_(chunk)))
            )
            identities.extend(
                session.scalars(
                    select(ExternalIdentity).where(ExternalIdentity.catalog_item_id.in_(chunk))
                )
            )

    existing_map: dict[str, dict[str, ExternalIdentity]] = {}
    for identity in identities:
        existing_map.setdefault(identity.catalog_item_id, {})[identity.namespace] = identity

    changed = 0
    for catalog in catalogs:
        item_changed = False
        media_type = classify_media_type(
            catalog.media_type,
            provider_source=catalog.provider_source,
            anilist_id=catalog.anilist_id,
            mal_id=catalog.mal_id,
            provider_genres=catalog.provider_genres or [],
            keywords=catalog.keywords or [],
            country=catalog.country,
            language=catalog.language,
        )
        if media_type != catalog.media_type:
            catalog.media_type = media_type
            item_changed = True
        if catalog.inference_version != INFERENCE_VERSION:
            taxonomy = infer_taxonomy(
                catalog.provider_genres or [],
                catalog.keywords or [],
                media_type=media_type,
            )
            catalog.normalized_genres = taxonomy.genres
            catalog.inferred_subgenres = taxonomy.subgenres
            catalog.taste_evidence = taxonomy.taste_evidence
            catalog.metadata_provenance = {
                **(catalog.metadata_provenance or {}),
                **taxonomy.provenance,
            }
            catalog.inference_version = INFERENCE_VERSION
            catalog.normalized_title = normalize_title(catalog.canonical_title)
            item_changed = True
        if item_changed:
            changed += 1
        sync_external_identities(
            session,
            catalog,
            provenance="startup_refresh",
            existing_by_namespace=existing_map.get(catalog.id, {}),
        )
    if changed or session.new or session.dirty or session.deleted:
        session.commit()
    return changed
