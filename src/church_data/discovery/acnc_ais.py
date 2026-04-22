"""Bulk-import Australian charity Annual Information Statement (AIS) data.

Complements :mod:`church_data.discovery.acnc` (the charity register).
The AIS is the richer annual return each registered charity must lodge
with the ACNC — it adds revenue, expenses, staff/volunteer counts,
operating states, and main activity per reporting year.

Source: data.gov.au under the ACNC organisation, one dataset per year
(e.g. ``acnc-2023-annual-information-statement-ais-data``). Licence is
CC-BY 3.0 AU — attribute "Australian Charities and Not-for-profits
Commission".

The CSV layout drifts year-on-year: column names have shifted between
"Total Gross Income" / "Gross income" / "Total_Gross_Income" and similar
variants. This loader normalises headers to snake_case and falls back
through an alias list per logical field.

Gotchas baked in:

* **Small charities** aren't required to report financials — expect
  revenue/expense columns to be null for ~half the rows.
* **Reporting period** can be a non-June financial year (substituted
  accounting period). Join downstream on ``(abn, ais_year)`` and use
  ``reporting_period_end`` for time-series.
* **ABN** is zero-padded to 11 chars and stored as TEXT. Integer coercion
  elsewhere in a pipeline will silently drop the leading zero.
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


# Column aliases. First hit wins.
_ABN_COLS = ("abn",)
_AIS_YEAR_COLS = ("ais_year", "reporting_year", "year", "ais_due_year")
_CHARITY_SIZE_COLS = ("charity_size", "size")
_PERIOD_START_COLS = ("reporting_period_start", "financial_year_start",
                      "reporting_start", "period_start")
_PERIOD_END_COLS = ("reporting_period_end", "financial_year_end",
                    "reporting_end", "period_end")
_GROSS_INCOME_COLS = ("total_gross_income", "gross_income")
_REVENUE_COLS = ("total_revenue", "revenue_total", "revenue")
_DONATIONS_COLS = ("donations_and_bequests", "donations_bequests",
                   "total_donations_and_bequests")
_GOVT_GRANTS_COLS = ("revenue_from_government_grants", "revenue_from_government",
                     "government_grants", "grants_from_government")
_EXPENSES_COLS = ("total_expenses", "expenses_total", "expenses")
_EMPLOYEE_EXP_COLS = ("employee_expenses", "total_employee_expenses")
_NET_ASSETS_COLS = ("net_assets_liabilities", "net_assets", "net_assets_or_liabilities")
_STAFF_FT_COLS = ("staff_full_time", "full_time_employees", "employees_full_time")
_STAFF_PT_COLS = ("staff_part_time", "part_time_employees", "employees_part_time")
_STAFF_CASUAL_COLS = ("staff_casual", "casual_employees", "employees_casual")
_VOLUNTEERS_COLS = ("staff_volunteers", "volunteers", "number_of_volunteers")
_MAIN_ACTIVITY_COLS = ("main_activity", "primary_activity")
_FIN_REPORT_TYPE_COLS = ("financial_report_type", "type_of_financial_statement",
                        "financial_statement_type")

_OPERATES_STATE_COLS = {
    "operates_act": ("operates_in_act", "conducted_activities_in_act"),
    "operates_nsw": ("operates_in_nsw", "conducted_activities_in_nsw"),
    "operates_nt":  ("operates_in_nt",  "conducted_activities_in_nt"),
    "operates_qld": ("operates_in_qld", "conducted_activities_in_qld"),
    "operates_sa":  ("operates_in_sa",  "conducted_activities_in_sa"),
    "operates_tas": ("operates_in_tas", "conducted_activities_in_tas"),
    "operates_vic": ("operates_in_vic", "conducted_activities_in_vic"),
    "operates_wa":  ("operates_in_wa",  "conducted_activities_in_wa"),
}

_TRUTHY = {"y", "yes", "true", "1", "t"}
_NULLISH = {"", "na", "n/a", "none", "null"}


@dataclass
class AisRow:
    abn: str
    ais_year: int
    charity_size: Optional[str] = None
    reporting_period_start: Optional[str] = None
    reporting_period_end: Optional[str] = None
    total_gross_income: Optional[float] = None
    total_revenue: Optional[float] = None
    donations_and_bequests: Optional[float] = None
    government_grants: Optional[float] = None
    total_expenses: Optional[float] = None
    employee_expenses: Optional[float] = None
    net_assets_liabilities: Optional[float] = None
    staff_full_time: Optional[int] = None
    staff_part_time: Optional[int] = None
    staff_casual: Optional[int] = None
    staff_volunteers: Optional[int] = None
    operates_act: Optional[int] = None
    operates_nsw: Optional[int] = None
    operates_nt: Optional[int] = None
    operates_qld: Optional[int] = None
    operates_sa: Optional[int] = None
    operates_tas: Optional[int] = None
    operates_vic: Optional[int] = None
    operates_wa: Optional[int] = None
    main_activity: Optional[str] = None
    financial_report_type: Optional[str] = None


@dataclass
class AisImportStats:
    rows_read: int = 0
    rows_parsed: int = 0
    inserted: int = 0
    updated: int = 0
    skipped_no_abn: int = 0
    skipped_no_year: int = 0


def _snake(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def _first(row: dict, keys: Iterable[str]) -> Optional[str]:
    for k in keys:
        val = row.get(k)
        if val is None:
            continue
        val = str(val).strip()
        if val and val.lower() not in _NULLISH:
            return val
    return None


def _normalise_abn(abn: Optional[str]) -> Optional[str]:
    if not abn:
        return None
    digits = re.sub(r"\D", "", abn)
    if not digits or len(digits) > 11:
        return None
    return digits.zfill(11)


def _as_float(val: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    s = re.sub(r"[,\s$]", "", str(val))
    if not s or s.lower() in _NULLISH:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _as_int(val: Optional[str]) -> Optional[int]:
    f = _as_float(val)
    return int(f) if f is not None else None


def _as_bool(val: Optional[str]) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip().lower()
    if s in _NULLISH:
        return None
    return 1 if s in _TRUTHY else 0


def iter_ais_rows(csv_path: Path, *, ais_year: Optional[int] = None) -> Iterator[AisRow]:
    """Stream an AIS CSV and yield one :class:`AisRow` per usable row.

    If ``ais_year`` is provided it overrides any year column in the file
    (useful when a yearly CSV lacks a year column — common in older dumps).
    """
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

            abn = _normalise_abn(_first(row, _ABN_COLS))
            if not abn:
                continue

            year_val = ais_year
            if year_val is None:
                year_str = _first(row, _AIS_YEAR_COLS)
                year_val = _as_int(year_str)
            if year_val is None:
                continue

            parsed = AisRow(
                abn=abn,
                ais_year=int(year_val),
                charity_size=_first(row, _CHARITY_SIZE_COLS),
                reporting_period_start=_first(row, _PERIOD_START_COLS),
                reporting_period_end=_first(row, _PERIOD_END_COLS),
                total_gross_income=_as_float(_first(row, _GROSS_INCOME_COLS)),
                total_revenue=_as_float(_first(row, _REVENUE_COLS)),
                donations_and_bequests=_as_float(_first(row, _DONATIONS_COLS)),
                government_grants=_as_float(_first(row, _GOVT_GRANTS_COLS)),
                total_expenses=_as_float(_first(row, _EXPENSES_COLS)),
                employee_expenses=_as_float(_first(row, _EMPLOYEE_EXP_COLS)),
                net_assets_liabilities=_as_float(_first(row, _NET_ASSETS_COLS)),
                staff_full_time=_as_int(_first(row, _STAFF_FT_COLS)),
                staff_part_time=_as_int(_first(row, _STAFF_PT_COLS)),
                staff_casual=_as_int(_first(row, _STAFF_CASUAL_COLS)),
                staff_volunteers=_as_int(_first(row, _VOLUNTEERS_COLS)),
                main_activity=_first(row, _MAIN_ACTIVITY_COLS),
                financial_report_type=_first(row, _FIN_REPORT_TYPE_COLS),
            )
            for attr, cols in _OPERATES_STATE_COLS.items():
                setattr(parsed, attr, _as_bool(_first(row, cols)))
            yield parsed


_INSERT_COLS = (
    "abn", "ais_year", "charity_size",
    "reporting_period_start", "reporting_period_end",
    "total_gross_income", "total_revenue", "donations_and_bequests",
    "government_grants", "total_expenses", "employee_expenses",
    "net_assets_liabilities",
    "staff_full_time", "staff_part_time", "staff_casual", "staff_volunteers",
    "operates_act", "operates_nsw", "operates_nt", "operates_qld",
    "operates_sa", "operates_tas", "operates_vic", "operates_wa",
    "main_activity", "financial_report_type",
)


def import_ais_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    ais_year: Optional[int] = None,
    only_abns: Optional[set[str]] = None,
    dry_run: bool = False,
) -> AisImportStats:
    """Stream-import an AIS CSV into the ``acnc_ais`` table.

    Upsert semantics on ``(abn, ais_year)`` — re-running the same file is
    idempotent. If ``only_abns`` is provided, rows whose ABN is not in the
    set are skipped; useful for restricting to religious charities already
    loaded via the register importer.
    """
    stats = AisImportStats()
    cur = conn.cursor()
    placeholders = ", ".join("?" * len(_INSERT_COLS))
    update_clauses = ", ".join(
        f"{c} = excluded.{c}" for c in _INSERT_COLS if c not in ("abn", "ais_year")
    )
    sql = (
        f"INSERT INTO acnc_ais ({', '.join(_INSERT_COLS)}) "
        f"VALUES ({placeholders}) "
        f"ON CONFLICT(abn, ais_year) DO UPDATE SET {update_clauses}, "
        f"loaded_at = datetime('now')"
    )

    for row in iter_ais_rows(csv_path, ais_year=ais_year):
        stats.rows_read += 1
        if only_abns is not None and row.abn not in only_abns:
            continue
        stats.rows_parsed += 1

        if dry_run:
            continue

        existing = cur.execute(
            "SELECT 1 FROM acnc_ais WHERE abn = ? AND ais_year = ?",
            (row.abn, row.ais_year),
        ).fetchone()

        values = tuple(getattr(row, c) for c in _INSERT_COLS)
        cur.execute(sql, values)
        if existing:
            stats.updated += 1
        else:
            stats.inserted += 1

    if not dry_run:
        conn.commit()
    return stats


def load_religious_abns(conn: sqlite3.Connection) -> set[str]:
    """Return the set of normalised ABNs already present on churches."""
    rows = conn.execute(
        "SELECT DISTINCT abn FROM churches WHERE abn IS NOT NULL"
    ).fetchall()
    return {r["abn"] for r in rows if r["abn"]}


# --- Programs companion CSV ------------------------------------------------

_PROGRAM_NAME_COLS = ("program_name",)
_PROGRAM_CLASSIFICATION_COLS = ("classification",)
_PROGRAM_COUNTRIES_COLS = ("overseas_countries", "countries")

# Columns in the programs CSV that are NOT beneficiary flags — everything
# else between `classification` and `operating_online` is a Y/N beneficiary
# flag we want to collapse into a single `beneficiaries` list.
_PROGRAM_NON_BENEFICIARY_COLS = {
    "abn", "charity_name", "registration_status", "program_name",
    "classification", "other_description", "operating_online",
    "operating_overseas", "overseas_countries", "charity_weblink",
}


@dataclass
class AisProgramsImportStats:
    rows_read: int = 0
    rows_parsed: int = 0
    inserted: int = 0
    updated: int = 0
    skipped_no_abn: int = 0
    skipped_no_name: int = 0


def _collect_beneficiaries(row: dict, headers: list[str], raw_headers: list[str]) -> Optional[str]:
    """Return a semicolon-joined list of beneficiary groups marked 'Y'."""
    hits: list[str] = []
    for snake, raw in zip(headers, raw_headers):
        if snake in _PROGRAM_NON_BENEFICIARY_COLS:
            continue
        if snake.startswith("operating_location"):
            continue
        val = (row.get(snake) or "").strip().lower()
        if val in _TRUTHY:
            hits.append(raw.strip())
    return "; ".join(hits) if hits else None


def import_ais_programs_csv(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    ais_year: int,
    only_abns: Optional[set[str]] = None,
    dry_run: bool = False,
) -> AisProgramsImportStats:
    """Stream-import an AIS *programs* CSV into ``acnc_ais_programs``.

    Upsert semantics on ``(abn, ais_year, program_name)``. Beneficiary
    flags (~28 Y/N columns) are collapsed into a semicolon-delimited
    ``beneficiaries`` string to keep the row shape stable across years
    as ACNC adds/removes beneficiary categories.
    """
    stats = AisProgramsImportStats()
    cur = conn.cursor()
    cols = ("abn", "ais_year", "program_name", "classification",
            "beneficiaries", "countries")
    placeholders = ", ".join("?" * len(cols))
    update_clauses = ", ".join(
        f"{c} = excluded.{c}" for c in cols
        if c not in ("abn", "ais_year", "program_name")
    )
    sql = (
        f"INSERT INTO acnc_ais_programs ({', '.join(cols)}) "
        f"VALUES ({placeholders}) "
        f"ON CONFLICT(abn, ais_year, program_name) DO UPDATE SET {update_clauses}"
    )

    with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.reader(fh)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return stats
        headers = [_snake(h) for h in raw_headers]

        for raw_row in reader:
            if not raw_row:
                continue
            stats.rows_read += 1
            row = dict(zip(headers, raw_row))

            abn = _normalise_abn(_first(row, _ABN_COLS))
            if not abn:
                stats.skipped_no_abn += 1
                continue
            if only_abns is not None and abn not in only_abns:
                continue

            program_name = _first(row, _PROGRAM_NAME_COLS)
            if not program_name:
                stats.skipped_no_name += 1
                continue

            classification = _first(row, _PROGRAM_CLASSIFICATION_COLS)
            countries = _first(row, _PROGRAM_COUNTRIES_COLS)
            beneficiaries = _collect_beneficiaries(row, headers, raw_headers)

            stats.rows_parsed += 1
            if dry_run:
                continue

            existing = cur.execute(
                "SELECT 1 FROM acnc_ais_programs "
                "WHERE abn = ? AND ais_year = ? AND program_name = ?",
                (abn, ais_year, program_name),
            ).fetchone()
            cur.execute(
                sql, (abn, ais_year, program_name, classification,
                      beneficiaries, countries),
            )
            if existing:
                stats.updated += 1
            else:
                stats.inserted += 1

    if not dry_run:
        conn.commit()
    return stats
