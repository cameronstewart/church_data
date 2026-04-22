"""Load ABS Census 2021 DataPack CSVs into SQLite.

Covers three artefacts in the ABS General Community Profile (GCP)
DataPack:

* **G14 — Religious Affiliation** (wide per-religion-per-sex columns
  → long ``abs_religion`` table, ``Persons`` totals only).
* **G13 — Language Used at Home** (wide → long ``abs_language``).
* **ASGS Ed.3 correspondence** POA_2021 ↔ SA2_2021 (kept as-is with the
  population-weighted ``RATIO`` so downstream joins can apportion
  postcodes that straddle SA2 boundaries).

Source & licence: data is published under CC-BY 4.0 by the Australian
Bureau of Statistics. Attribution: "Source: Australian Bureau of
Statistics". See ``data/abs/LICENCE.txt`` for the full statement.

Scope notes (deliberately out of this module):

* SEIFA indexes (IRSAD/IRSD/IER/IEO) — separate XLSX release, future slice.
* Point-in-polygon against the SA2 boundary file — future slice; for
  now, downstream joins should go via postcode using
  ``abs_poa_sa2.ratio`` when a POA straddles SA2s.
* Sex-split religion/language counts — only ``Persons`` totals loaded.

Confidentialisation gotcha: ABS applies random perturbation to small
cells (values under ~3 may be rounded to zero), so individual tiny
cells are noisy. Aggregate them — don't read single-cell truth.
"""

from __future__ import annotations

import csv
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

logger = logging.getLogger(__name__)


_GEOGRAPHY_KEYS: dict[str, tuple[str, ...]] = {
    # Candidate column names for each geography's code column.
    "POA": ("poa_code_2021", "poa_code", "poa_2021"),
    "SA2": ("sa2_code_2021", "sa2_code", "sa2_maincode_2021", "sa2_main_2021"),
    "SA1": ("sa1_code_2021", "sa1_code", "sa1_maincode_2021"),
    "LGA": ("lga_code_2021", "lga_code"),
    "SA3": ("sa3_code_2021", "sa3_code"),
    "SA4": ("sa4_code_2021", "sa4_code"),
    "STE": ("ste_code_2021", "ste_code"),
}

_SUPPORTED_GEOGRAPHIES = tuple(_GEOGRAPHY_KEYS.keys())

# Any "Persons"-suffixed column is a candidate total. We strip the suffix
# to get the dimension value (religion or language). Male/Female columns
# and totals/grand-totals are skipped. ABS ships DataPacks in two column-
# naming styles: "long-header" (``Christianity_Anglican_Persons``) and
# "short-header" (``Christianity_Anglican_P``). Both are accepted.
_PERSONS_SUFFIX = re.compile(r"(?:_persons|_p)$", re.IGNORECASE)
_SKIP_NAMES = {
    "total_persons",
    "tot_persons",
    "persons",  # when the whole column is literally just "Persons"
    # short-header grand totals and sub-totals we never want as dimensions
    "tot_p",
    "total_p",
    "christianity_tot_p",
    "other_religions_tot_p",
    "sb_osb_nra_tot_p",
    "religious_affiliation_ns_p",
}


@dataclass
class AbsImportStats:
    rows_read: int = 0
    cells_written: int = 0
    rows_skipped_no_code: int = 0


def _snake(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def _as_int(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip()
    # ABS uses ".." for "not applicable", blank for missing.
    if s in ("", "..", "np"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _find_geography_col(headers_snake: list[str], geography: str) -> Optional[str]:
    candidates = _GEOGRAPHY_KEYS[geography]
    for c in candidates:
        if c in headers_snake:
            return c
    # Fallback: first column starting with the geography prefix.
    prefix = geography.lower() + "_"
    for h in headers_snake:
        if h.startswith(prefix) and ("code" in h or "maincode" in h):
            return h
    return None


def _strip_geography_prefix(code: str, geography: str) -> str:
    """Strip the ABS geography prefix some files embed in codes.

    POA column values are sometimes ``POA2150``, sometimes just ``2150``.
    Normalise to the bare code so postcode joins on ``churches.postcode``
    line up without a dance."""
    prefix = geography.upper()
    if code.startswith(prefix):
        return code[len(prefix):]
    return code


def _iter_persons_cells(
    row: dict,
    headers_snake: list[str],
    geography_col: str,
    *,
    suffix_pattern: re.Pattern = _PERSONS_SUFFIX,
    skip_names: frozenset[str] | set[str] = frozenset(_SKIP_NAMES),
) -> Iterator[tuple[str, int]]:
    """Yield (dimension, persons) pairs for each value column.

    Skips male/female columns, the geography key, and whole-table totals.
    Column names are returned without the value suffix, preserving the
    ABS short code (e.g. ``Christianity_Anglican``, ``POL_Mandarin``) so
    downstream joins keep a stable, documented key.

    ``suffix_pattern`` / ``skip_names`` let callers reuse this iterator
    for other ABS DataPack tables whose persons totals use different
    column conventions (e.g. G13 language uses ``_Tot`` suffixes).
    """
    for h in headers_snake:
        if h == geography_col:
            continue
        if h in skip_names:
            continue
        m = suffix_pattern.search(h)
        if not m:
            continue
        dimension = h[: m.start()]
        if not dimension or dimension in skip_names:
            continue
        raw_val = row.get(h)
        persons = _as_int(raw_val)
        if persons is None:
            continue
        yield dimension, persons


def _load_wide_persons_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    geography: str,
    table: str,
    value_column: str,
    dry_run: bool = False,
    suffix_pattern: re.Pattern = _PERSONS_SUFFIX,
    skip_names: frozenset[str] | set[str] = frozenset(_SKIP_NAMES),
) -> AbsImportStats:
    if geography not in _GEOGRAPHY_KEYS:
        raise ValueError(
            f"Unsupported geography {geography!r}; expected one of {_SUPPORTED_GEOGRAPHIES}"
        )

    stats = AbsImportStats()
    cur = conn.cursor()

    with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return stats
        headers_snake = [_snake(h) for h in raw_headers]
        geography_col = _find_geography_col(headers_snake, geography)
        if geography_col is None:
            raise ValueError(
                f"No geography column for {geography} found in {csv_path.name}; "
                f"headers: {raw_headers[:8]}..."
            )

        sql = (
            f"INSERT INTO {table} (geography, geography_code, {value_column}, persons) "
            f"VALUES (?, ?, ?, ?) "
            f"ON CONFLICT(geography, geography_code, {value_column}) DO UPDATE SET "
            f"persons = excluded.persons, loaded_at = datetime('now')"
        )

        for raw_row in reader:
            if not raw_row:
                continue
            row = dict(zip(headers_snake, raw_row))
            stats.rows_read += 1

            code = (row.get(geography_col) or "").strip()
            if not code:
                stats.rows_skipped_no_code += 1
                continue
            code = _strip_geography_prefix(code, geography)

            for dimension, persons in _iter_persons_cells(
                row, headers_snake, geography_col,
                suffix_pattern=suffix_pattern, skip_names=skip_names,
            ):
                if dry_run:
                    stats.cells_written += 1
                    continue
                cur.execute(sql, (geography, code, dimension, persons))
                stats.cells_written += 1

    if not dry_run:
        conn.commit()
    return stats


def import_religion_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    geography: str,
    dry_run: bool = False,
) -> AbsImportStats:
    """Load an ABS G14 (Religious Affiliation) DataPack CSV."""
    return _load_wide_persons_csv(
        conn,
        csv_path,
        geography=geography,
        table="abs_religion",
        value_column="religion",
        dry_run=dry_run,
    )


def _sniff_short_header_g13(csv_path: Path) -> bool:
    """Return True if the CSV looks like a short-header G13 part.

    Short-header G13 parts have ``POL_`` / ``PSEO_`` / ``MOL_`` / ``FOL_``
    column prefixes and no ``_Persons`` columns. Long-header language
    CSVs have ``_Persons`` columns like the religion table.
    """
    with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        try:
            raw_headers = next(csv.reader(fh))
        except StopIteration:
            return False
    headers_snake = [_snake(h) for h in raw_headers]
    has_persons = any(h.endswith("_persons") for h in headers_snake)
    has_pol_prefix = any(
        h.startswith(("pol_", "pseo_", "mol_", "fol_")) for h in headers_snake
    )
    return has_pol_prefix and not has_persons


def import_language_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    geography: str,
    dry_run: bool = False,
) -> AbsImportStats:
    """Load an ABS G13 (Language Used at Home) DataPack CSV.

    Autodetects short-header (``POL_<lang>_Tot`` columns, one file per
    G13 part — call once per part A-E) vs long-header (``*_Persons``
    columns, one file covers all languages).
    """
    if _sniff_short_header_g13(csv_path):
        return import_language_short_header_csv(
            conn, csv_path, geography=geography, dry_run=dry_run,
        )
    return _load_wide_persons_csv(
        conn,
        csv_path,
        geography=geography,
        table="abs_language",
        value_column="language",
        dry_run=dry_run,
    )


# G13 short-header: persons totals live in ``P_*_Tot`` / ``POL_*_Tot`` /
# ``PSEO_Tot`` columns. Everything else is a gender (M/F) cross-tab or a
# proficiency sub-breakdown (``_UOLSE_*``, ``_SEO_Tot``, ``_NS_Tot``) we
# don't want in the long table.
_G13_PERSONS_SUFFIX = re.compile(r"_tot$", re.IGNORECASE)

# Column-level skips for G13 short-header: family-level grand totals and
# proficiency sub-totals. Individual language totals (``pol_mandarin_tot``,
# ``pol_ial_hindi_tot``, etc.) and ``pseo_tot`` are retained. ``pol_tot_tot``
# and ``p_tot_tot`` are the grand totals we skip (downstream code should
# sum the loaded rows if it wants a denominator).
_G13_SKIP_NAMES = frozenset({
    "p_tot_tot",
    "pol_tot_tot",
    "pol_cl_tot_tot",
    "pol_ial_tot_tot",
    "pol_sal_tot_tot",
})

_G13_DIMENSION_SKIPS_SUFFIX = ("_uolse", "_seo", "_ns")


def _iter_g13_persons_cells(
    row: dict, headers_snake: list[str], geography_col: str,
) -> Iterator[tuple[str, int]]:
    """G13 short-header cells: only outermost ``P*_Tot`` columns per language.

    The cross-tab structure means naive ``_tot`` matching picks up
    proficiency sub-totals (``pol_mandarin_uolse_tot``). Those have an
    identifiable mid-column marker we filter out.
    """
    for h in headers_snake:
        if h == geography_col:
            continue
        if h in _G13_SKIP_NAMES:
            continue
        if not _G13_PERSONS_SUFFIX.search(h):
            continue
        # Require persons-level prefix, not gender-split M* / F*.
        top = h.split("_", 1)[0]
        if top not in ("p", "pol", "pseo"):
            continue
        dimension = h[: -len("_tot")]
        # Skip proficiency sub-totals like pol_mandarin_uolse_tot, which
        # would leave a dimension ending in ``_uolse`` after stripping.
        if any(dimension.endswith(s) for s in _G13_DIMENSION_SKIPS_SUFFIX):
            continue
        persons = _as_int(row.get(h))
        if persons is None:
            continue
        yield dimension, persons


def import_language_short_header_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    geography: str,
    dry_run: bool = False,
) -> AbsImportStats:
    """Load one part (G13A-G13E) of the ABS short-header G13 DataPack.

    Each part holds different language columns for the same set of
    POA/SA2 rows. Call once per part; upsert semantics mean the five
    parts accumulate into one set of ``(geography, geography_code,
    language)`` rows without duplication.
    """
    if geography not in _GEOGRAPHY_KEYS:
        raise ValueError(
            f"Unsupported geography {geography!r}; expected one of {_SUPPORTED_GEOGRAPHIES}"
        )

    stats = AbsImportStats()
    cur = conn.cursor()

    with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return stats
        headers_snake = [_snake(h) for h in raw_headers]
        geography_col = _find_geography_col(headers_snake, geography)
        if geography_col is None:
            raise ValueError(
                f"No geography column for {geography} found in {csv_path.name}; "
                f"headers: {raw_headers[:8]}..."
            )

        sql = (
            "INSERT INTO abs_language (geography, geography_code, language, persons) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(geography, geography_code, language) DO UPDATE SET "
            "persons = excluded.persons, loaded_at = datetime('now')"
        )

        for raw_row in reader:
            if not raw_row:
                continue
            row = dict(zip(headers_snake, raw_row))
            stats.rows_read += 1

            code = (row.get(geography_col) or "").strip()
            if not code:
                stats.rows_skipped_no_code += 1
                continue
            code = _strip_geography_prefix(code, geography)

            for dimension, persons in _iter_g13_persons_cells(
                row, headers_snake, geography_col,
            ):
                if dry_run:
                    stats.cells_written += 1
                    continue
                cur.execute(sql, (geography, code, dimension, persons))
                stats.cells_written += 1

    if not dry_run:
        conn.commit()
    return stats


# --- Concordance -----------------------------------------------------------

_POA_COLS = ("poa_code_2021", "poa_code")
_SA2_CODE_COLS = ("sa2_code_2021", "sa2_maincode_2021", "sa2_code")
_SA2_NAME_COLS = ("sa2_name_2021", "sa2_name")
_RATIO_COLS = ("ratio", "ratio_from_to", "pct", "percentage")


def _first_header(headers_snake: list[str], candidates: Iterable[str]) -> Optional[str]:
    for c in candidates:
        if c in headers_snake:
            return c
    return None


def import_poa_sa2_concordance(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    dry_run: bool = False,
) -> AbsImportStats:
    """Load the ASGS POA_2021 → SA2_2021 correspondence CSV."""
    stats = AbsImportStats()
    cur = conn.cursor()

    with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return stats
        headers_snake = [_snake(h) for h in raw_headers]

        poa_col = _first_header(headers_snake, _POA_COLS)
        sa2_code_col = _first_header(headers_snake, _SA2_CODE_COLS)
        sa2_name_col = _first_header(headers_snake, _SA2_NAME_COLS)
        ratio_col = _first_header(headers_snake, _RATIO_COLS)
        if not (poa_col and sa2_code_col and ratio_col):
            raise ValueError(
                f"Concordance CSV missing required columns (POA, SA2 code, ratio); "
                f"headers: {raw_headers[:8]}..."
            )

        sql = (
            "INSERT INTO abs_poa_sa2 (poa_code, sa2_code, sa2_name, ratio) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(poa_code, sa2_code) DO UPDATE SET "
            "sa2_name = excluded.sa2_name, ratio = excluded.ratio"
        )

        for raw_row in reader:
            if not raw_row:
                continue
            row = dict(zip(headers_snake, raw_row))
            stats.rows_read += 1

            poa = (row.get(poa_col) or "").strip()
            sa2 = (row.get(sa2_code_col) or "").strip()
            if not poa or not sa2:
                stats.rows_skipped_no_code += 1
                continue
            poa = _strip_geography_prefix(poa, "POA")
            sa2 = _strip_geography_prefix(sa2, "SA2")
            sa2_name = (row.get(sa2_name_col) or "").strip() if sa2_name_col else None
            try:
                ratio = float((row.get(ratio_col) or "0").strip())
            except ValueError:
                stats.rows_skipped_no_code += 1
                continue

            if dry_run:
                stats.cells_written += 1
                continue
            cur.execute(sql, (poa, sa2, sa2_name or None, ratio))
            stats.cells_written += 1

    if not dry_run:
        conn.commit()
    return stats
