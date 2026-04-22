"""Bulk-import Christian places of worship from OpenStreetMap via Overpass.

Workstream 3 of the expansion plan. Queries the Overpass API per state
(using ISO-3166-2 codes like ``AU-NSW``) and upserts the results into
``churches`` with ``feed_type='metadata_only'`` and
``import_source='osm'``.

The Overpass API is free but imposes soft rate limits. We query states
sequentially with a 30-second pause between queries (see
:data:`OSM_STATE_DELAY_SECONDS`) and retry with exponential backoff on
504/429.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from typing import Iterable, Optional

import httpx

from .. import config, db as db_mod

logger = logging.getLogger(__name__)

OVERPASS_ENDPOINT = "https://overpass-api.de/api/interpreter"
OSM_STATE_DELAY_SECONDS = 30.0
OSM_REQUEST_TIMEOUT = 180.0
OSM_MAX_RETRIES = 3

AU_STATES: tuple[str, ...] = ("NSW", "VIC", "QLD", "WA", "SA", "TAS", "NT", "ACT")


def _build_query(state: str) -> str:
    """Overpass QL query for Christian places of worship in one AU state."""
    iso_code = f"AU-{state.upper()}"
    return (
        f"[out:json][timeout:180];"
        f'area["ISO3166-2"="{iso_code}"]->.a;'
        f"("
        f'node["amenity"="place_of_worship"]["religion"="christian"](area.a);'
        f'way["amenity"="place_of_worship"]["religion"="christian"](area.a);'
        f'relation["amenity"="place_of_worship"]["religion"="christian"](area.a);'
        f");"
        f"out center tags;"
    )


def fetch_state(
    state: str,
    *,
    client: Optional[httpx.Client] = None,
    max_retries: int = OSM_MAX_RETRIES,
) -> list[dict]:
    """Fetch all Christian places-of-worship tagged within one AU state.

    Returns a list of Overpass element dicts. Retries with exponential
    backoff on 429/504; other failures raise.
    """
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=OSM_REQUEST_TIMEOUT,
    )
    query = _build_query(state)
    attempt = 0
    try:
        while True:
            attempt += 1
            try:
                resp = client.post(OVERPASS_ENDPOINT, data={"data": query})
            except httpx.HTTPError as exc:
                if attempt >= max_retries:
                    raise
                wait = 2 ** attempt
                logger.warning(
                    "overpass request failed for %s: %s — retrying in %ds",
                    state, exc, wait,
                )
                time.sleep(wait)
                continue

            if resp.status_code in (429, 504, 503):
                if attempt >= max_retries:
                    resp.raise_for_status()
                wait = 2 ** attempt
                logger.warning(
                    "overpass %d for %s — retrying in %ds (attempt %d/%d)",
                    resp.status_code, state, wait, attempt, max_retries,
                )
                time.sleep(wait)
                continue

            resp.raise_for_status()
            payload = resp.json()
            return list(payload.get("elements", []))
    finally:
        if owns_client:
            client.close()


def parse_elements(elements: Iterable[dict]) -> list[dict]:
    """Convert Overpass elements into church-record dicts.

    OSM tags of interest:
      - ``name`` (required — we skip elements without one)
      - ``addr:city``, ``addr:suburb``, ``addr:state``, ``addr:postcode``
      - ``website``, ``contact:website``
      - ``denomination`` (often populated for Christian churches)
      - ``religion`` (should be 'christian'; defensive check)
    """
    records: list[dict] = []
    for el in elements:
        tags = el.get("tags") or {}
        name = (tags.get("name") or "").strip()
        if not name:
            continue
        if tags.get("religion", "").lower() not in {"christian", ""}:
            # Defensive — query restricts to christian but be tolerant.
            continue

        website = tags.get("contact:website") or tags.get("website")
        if website:
            website = website.strip()
            if website and not website.startswith(("http://", "https://")):
                website = "https://" + website.lstrip("/")

        denomination = tags.get("denomination")
        if denomination:
            denomination = denomination.replace("_", " ").title()

        # OSM nodes carry lat/lon directly; ways/relations have a `center`.
        lat = el.get("lat")
        lon = el.get("lon")
        if lat is None and "center" in el:
            lat = el["center"].get("lat")
            lon = el["center"].get("lon")

        city = tags.get("addr:city") or tags.get("addr:suburb")
        state = tags.get("addr:state")
        if state:
            # OSM uses abbreviations already, but normalise case.
            state = state.strip().upper()
            if state not in {"NSW", "VIC", "QLD", "WA", "SA", "TAS", "NT", "ACT"}:
                state = None

        records.append({
            "name": name,
            "denomination": denomination,
            "website": website or None,
            "rss_feed_url": None,
            "city": city,
            "state": state,
            "country": "Australia",
            "lat": lat,
            "lon": lon,
            "osm_id": el.get("id"),
            "osm_type": el.get("type"),
        })
    return records


@dataclass
class OsmImportStats:
    states_queried: int = 0
    elements_seen: int = 0
    records_parsed: int = 0
    inserted: int = 0
    updated: int = 0
    errors: int = 0


def import_osm(
    conn: sqlite3.Connection,
    *,
    states: Optional[Iterable[str]] = None,
    limit: Optional[int] = None,
    dry_run: bool = False,
    client: Optional[httpx.Client] = None,
) -> OsmImportStats:
    """Query Overpass for each AU state and upsert results into churches.

    Defaults to all eight states/territories. Pauses
    :data:`OSM_STATE_DELAY_SECONDS` between state queries.
    """
    stats = OsmImportStats()
    target_states = list(states) if states else list(AU_STATES)
    cur = conn.cursor()

    for idx, state in enumerate(target_states):
        if idx > 0:
            time.sleep(OSM_STATE_DELAY_SECONDS)

        try:
            elements = fetch_state(state, client=client)
        except Exception as exc:
            logger.warning("overpass state %s failed: %s", state, exc)
            stats.errors += 1
            continue

        stats.states_queried += 1
        stats.elements_seen += len(elements)

        for record in parse_elements(elements):
            stats.records_parsed += 1

            # Ensure the state is at least filled from the query target when
            # addr:state is missing on the element.
            if not record.get("state"):
                record["state"] = state

            if dry_run:
                stats.inserted += 1
                continue

            existing = cur.execute(
                "SELECT id FROM churches WHERE name = ? AND IFNULL(city,'') = IFNULL(?, '')",
                (record["name"], record.get("city")),
            ).fetchone()
            church_id = db_mod.upsert_church(conn, record)
            if existing:
                stats.updated += 1
                cur.execute(
                    """UPDATE churches
                          SET import_source = COALESCE(import_source, 'osm'),
                              triage_notes = COALESCE(triage_notes,
                                  CASE WHEN ? IS NULL THEN 'osm:no-website' ELSE 'osm' END)
                        WHERE id = ?""",
                    (record.get("website"), church_id),
                )
            else:
                stats.inserted += 1
                cur.execute(
                    """UPDATE churches
                          SET feed_type = 'metadata_only',
                              import_source = 'osm',
                              triage_notes = CASE WHEN ? IS NULL THEN 'osm:no-website' ELSE 'osm' END
                        WHERE id = ?""",
                    (record.get("website"), church_id),
                )

            if limit and stats.inserted >= limit:
                break

        if limit and stats.inserted >= limit:
            break

    if not dry_run:
        conn.commit()
    return stats
