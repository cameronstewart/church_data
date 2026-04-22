"""Bulk-import Australian religious charities from the ACNC register.

Workstream 3 of the expansion plan. The ACNC (Australian Charities and
Not-for-profits Commission) publishes the full register as CSV at
data.gov.au under the "ACNC Register" dataset. Filtering to religious
charities operating in Australia yields ~10k entities — most with a
legal name, postcode, state, and sometimes a website.

The CSV column layout has shifted a few times over the years, so this
module is defensive about column names: it normalises headers to
snake_case and looks for candidate columns across a small alias map.
"""

from __future__ import annotations

import csv
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional

from .. import db as db_mod

logger = logging.getLogger(__name__)

# Column aliases. The ACNC has used at least three different spellings.
# First match wins — order matters.
_NAME_COLS = ("charity_legal_name", "charity_name", "legal_name")
_WEBSITE_COLS = ("website", "charity_website", "web_site")
_STATE_COLS = ("state", "address_state", "town_state", "state_territory")
_CITY_COLS = ("town_city", "address_suburb", "suburb", "town", "address_line_1")
_POSTCODE_COLS = ("postcode", "address_postcode")
_COUNTRY_COLS = ("country", "address_country", "country_of_operation")
_ACTIVITY_COLS = (
    "main_activity",
    "primary_activity",
    "charity_activities_and_beneficiaries_primary_activity",
)
_SUBTYPE_COLS = (
    "charity_subtype_advancing_religion",
    "advancing_religion",
    "subtype_advancing_religion",
    "subtype_religion",
)
_ABN_COLS = ("abn",)

# Value fragments that qualify a row as religion-focused. We accept either
# a "Religious activities" primary activity OR any truthy value in the
# "subtype: advancing religion" boolean column (some vintages of the CSV
# use 'Y'/'N', others 'TRUE'/'FALSE', others '1'/'0').
_RELIGIOUS_ACTIVITY = re.compile(r"\breligi", re.IGNORECASE)
_TRUTHY = {"y", "yes", "true", "1", "t"}


@dataclass
class AcncRow:
    """A normalised ACNC register row that we plan to upsert as a church."""
    name: str
    website: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    postcode: Optional[str] = None
    country: str = "Australia"
    abn: Optional[str] = None
    source_row: dict = field(default_factory=dict)


def _snake(header: str) -> str:
    h = re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")
    return h


def _first(row: dict, keys: tuple[str, ...]) -> Optional[str]:
    for k in keys:
        val = row.get(k)
        if val is not None:
            val = str(val).strip()
            if val and val.lower() not in {"na", "n/a", "none", "null"}:
                return val
    return None


def _is_religious(row: dict) -> bool:
    subtype = _first(row, _SUBTYPE_COLS)
    if subtype and subtype.lower() in _TRUTHY:
        return True
    activity = _first(row, _ACTIVITY_COLS)
    if activity and _RELIGIOUS_ACTIVITY.search(activity):
        return True
    return False


def _is_australian(row: dict) -> bool:
    country = _first(row, _COUNTRY_COLS)
    if not country:
        # Registered-with-ACNC implies Australian by default.
        return True
    return "australia" in country.lower()


def _normalise_state(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    raw = raw.strip().upper()
    # ACNC uses full names and abbreviations inconsistently.
    mapping = {
        "NEW SOUTH WALES": "NSW",
        "VICTORIA": "VIC",
        "QUEENSLAND": "QLD",
        "WESTERN AUSTRALIA": "WA",
        "SOUTH AUSTRALIA": "SA",
        "TASMANIA": "TAS",
        "NORTHERN TERRITORY": "NT",
        "AUSTRALIAN CAPITAL TERRITORY": "ACT",
    }
    return mapping.get(raw, raw if raw in {"NSW", "VIC", "QLD", "WA", "SA", "TAS", "NT", "ACT"} else None)


def iter_religious_rows(csv_path: Path) -> Iterator[AcncRow]:
    """Stream the ACNC CSV and yield rows that qualify as AU religious charities."""
    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return
        headers = [_snake(h) for h in raw_headers]

        for raw_row in reader:
            if not raw_row:
                continue
            row = dict(zip(headers, raw_row))
            if not _is_religious(row):
                continue
            if not _is_australian(row):
                continue
            name = _first(row, _NAME_COLS)
            if not name:
                continue
            yield AcncRow(
                name=name,
                website=_first(row, _WEBSITE_COLS),
                city=_first(row, _CITY_COLS),
                state=_normalise_state(_first(row, _STATE_COLS)),
                postcode=_first(row, _POSTCODE_COLS),
                country="Australia",
                abn=_first(row, _ABN_COLS),
                source_row={k: row.get(k) for k in (
                    _NAME_COLS + _WEBSITE_COLS + _STATE_COLS + _CITY_COLS
                ) if row.get(k)},
            )


@dataclass
class ImportStats:
    rows_read: int = 0
    rows_matched: int = 0
    inserted: int = 0
    updated: int = 0
    skipped_no_name: int = 0


def _normalise_abn(abn: Optional[str]) -> Optional[str]:
    """Strip spaces, keep digits only, return as 11-char zero-padded TEXT.

    ACNC stores ABNs as integer-ish strings; some exports drop the leading
    zero. Returns ``None`` for anything that can't be coerced to 11 digits.
    """
    if not abn:
        return None
    digits = re.sub(r"\D", "", abn)
    if not digits:
        return None
    if len(digits) > 11:
        return None
    return digits.zfill(11)


def _normalise_website(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    url = url.strip()
    if not url:
        return None
    if not url.startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")
    return url


def import_acnc_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    state: Optional[str] = None,
    limit: Optional[int] = None,
    dry_run: bool = False,
) -> ImportStats:
    """Stream-import an ACNC CSV into the churches table.

    Rows are upserted with ``feed_type='metadata_only'`` and
    ``import_source='acnc'``. Existing rows matched by name+city are
    augmented (COALESCE semantics), so manually-curated entries keep
    their richer metadata while picking up any new ACNC fields.
    """
    stats = ImportStats()
    cur = conn.cursor()

    for row in iter_religious_rows(csv_path):
        stats.rows_read += 1
        if state and (row.state or "").upper() != state.upper():
            continue
        stats.rows_matched += 1

        if not row.name:
            stats.skipped_no_name += 1
            continue

        website = _normalise_website(row.website)

        if dry_run:
            stats.inserted += 1
            continue

        # Track insert vs update for telemetry.
        # Prefer ABN match (unique) when available; fall back to name+city
        # (matches the existing display name OR the preserved legal_name).
        abn_norm = _normalise_abn(row.abn)
        existing = None
        if abn_norm:
            existing = cur.execute(
                "SELECT id FROM churches WHERE abn = ?", (abn_norm,)
            ).fetchone()
        if not existing:
            existing = cur.execute(
                """SELECT id FROM churches
                    WHERE (name = ? OR legal_name = ?)
                      AND IFNULL(city,'') = IFNULL(?, '')""",
                (row.name, row.name, row.city),
            ).fetchone()

        # On insert, both name and legal_name start as the ACNC charity name.
        # On update, preserve the curated display name (pass None so COALESCE
        # keeps the existing value); refresh legal_name from ACNC, which is
        # the authoritative source for the registered charity name.
        church_dict = {
            "name": None if existing else row.name,
            "legal_name": row.name,
            "website": website,
            "rss_feed_url": None,
            "city": row.city,
            "state": row.state,
            "country": "Australia",
            "postcode": row.postcode,
            "abn": abn_norm,
        }

        church_id = db_mod.upsert_church(conn, church_dict)

        # Set feed_type and import_source only if the row is fresh — never
        # regress an already-classified 'australian_church' row back to
        # 'metadata_only'.
        if existing:
            stats.updated += 1
            cur.execute(
                """UPDATE churches
                      SET import_source = COALESCE(import_source, 'acnc'),
                          triage_notes = COALESCE(triage_notes,
                              CASE WHEN ? IS NULL THEN 'acnc:no-website' ELSE 'acnc' END)
                    WHERE id = ?""",
                (website, church_id),
            )
        else:
            stats.inserted += 1
            cur.execute(
                """UPDATE churches
                      SET feed_type = 'metadata_only',
                          import_source = 'acnc',
                          triage_notes = CASE WHEN ? IS NULL THEN 'acnc:no-website' ELSE 'acnc' END
                    WHERE id = ?""",
                (website, church_id),
            )

        if limit and stats.rows_matched >= limit:
            break

    if not dry_run:
        conn.commit()
    return stats


def discover_feeds_for_imports(
    conn: sqlite3.Connection,
    *,
    import_source: str = "acnc",
    state: Optional[str] = None,
    limit: Optional[int] = None,
) -> dict[str, int]:
    """For import rows that have a website but no feed, attempt feed discovery.

    Reuses :func:`discovery.crawler.find_feeds_for_site` (which already
    handles RSS links, well-known paths, sitemaps, and YouTube). On the
    first validated feed the church is promoted to
    ``feed_type='australian_church'``.
    """
    from . import crawler, validators

    query = (
        "SELECT id, name, website FROM churches "
        "WHERE import_source = ? AND rss_feed_url IS NULL "
        "AND website IS NOT NULL"
    )
    params: list = [import_source]
    if state:
        query += " AND state = ?"
        params.append(state.upper())
    if limit:
        query += f" LIMIT {int(limit)}"

    rows = conn.execute(query, params).fetchall()
    stats = {"attempted": 0, "feeds_found": 0, "validated": 0, "errors": 0}

    for row in rows:
        stats["attempted"] += 1
        try:
            feeds = crawler.find_feeds_for_site(row["website"])
        except Exception as exc:
            logger.warning("find_feeds failed for %s: %s", row["website"], exc)
            stats["errors"] += 1
            continue
        if not feeds:
            continue
        stats["feeds_found"] += 1

        for feed_url in feeds:
            try:
                result = validators.validate_feed(feed_url)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("validate_feed failed for %s: %s", feed_url, exc)
                continue
            if result.is_valid:
                conn.execute(
                    """UPDATE churches
                          SET rss_feed_url = ?,
                              feed_type = 'australian_church',
                              updated_at = datetime('now')
                        WHERE id = ?""",
                    (feed_url, row["id"]),
                )
                stats["validated"] += 1
                break
    conn.commit()
    return stats
