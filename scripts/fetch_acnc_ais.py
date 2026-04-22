"""Download per-year ACNC AIS datasets from data.gov.au into data/acnc/.

Prefers CSV resources where available; falls back to XLSX and converts to
CSV with openpyxl. Skips files already present unless ``--force`` is given.

Usage:
    uv run python scripts/fetch_acnc_ais.py               # all years
    uv run python scripts/fetch_acnc_ais.py --year 2019   # one year
    uv run python scripts/fetch_acnc_ais.py --force       # redownload all
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
from pathlib import Path

# Per-year resource URLs discovered via CKAN package_show on 2026-04-21.
# main = per-charity AIS return; programs = program-level companion (2020+).
AIS_RESOURCES = {
    2013: {"main_xlsx": "https://data.gov.au/data/dataset/cc9d8524-39d8-4374-84b9-20e9d1070e82/resource/ce8bf129-9525-4353-a747-d89d8d4b5cc6/download/datadotgov_ais13.xlsx"},
    2014: {"main_xlsx": "https://data.gov.au/data/dataset/d7992845-5d3b-4868-b012-71f672085412/resource/4d65259d-1ccf-4c78-a223-e2bd49dc5fb1/download/datadotgov_ais14.xlsx"},
    2015: {"main_xlsx": "https://data.gov.au/data/dataset/86cad799-2601-4f23-b02c-c4c0fc3b6aff/resource/569b8e48-a0ad-4008-9d95-7f91b6cfa2aa/download/datadotgov_ais15.xlsx"},
    2016: {"main_xlsx": "https://data.gov.au/data/dataset/7e073d71-4eef-4f0c-921b-9880fb59b206/resource/b4a08924-af4f-4def-96f7-bf32ada7ee2b/download/datadotgov_ais16.xlsx"},
    2017: {"main_xlsx": "https://data.gov.au/data/dataset/a1f8626c-fefb-4c4d-86ea-deaa04fb1f6e/resource/8d020b50-700f-4bc4-8c78-79f83d99be7a/download/datadotgov_ais17.xlsx"},
    2018: {"main_xlsx": "https://data.gov.au/data/dataset/cfc1a18e-f4e0-4ed8-9a19-36b59b7a3d5b/resource/9312452f-fced-476e-a6ec-2b2327796a34/download/datadotgov_ais18.xlsx"},
    2019: {"main_csv":  "https://data.gov.au/data/dataset/34b35c52-8af0-4cc1-aa0b-2278f6416d09/resource/76006467-18f2-4094-a1cb-50544fd9b7b2/download/datadotgov_ais19.csv"},
    2020: {
        "main_csv":     "https://data.gov.au/data/dataset/28a94374-d516-4200-a6f8-c09e76f58cc5/resource/62c7b3d3-4358-4d57-b810-a36732d36e2d/download/datadotgov_ais20.csv",
        "programs_csv": "https://data.gov.au/data/dataset/28a94374-d516-4200-a6f8-c09e76f58cc5/resource/f284bce5-80d3-4ca9-b72b-0f7126495fd1/download/datadotgov_ais20_programs.csv",
    },
    2021: {
        "main_csv":     "https://data.gov.au/data/dataset/db8def1b-b3ba-4536-98eb-60c99e5495e5/resource/bbb19fa5-2f63-49cb-96b2-523e25828f27/download/datadotgov_ais21.csv",
        "programs_csv": "https://data.gov.au/data/dataset/db8def1b-b3ba-4536-98eb-60c99e5495e5/resource/f48641ce-a4b1-4799-9c2c-3055ec956143/download/datadotgov_ais21_programs.csv",
    },
    2022: {
        "main_csv":     "https://data.gov.au/data/dataset/311c24f3-fc09-42e7-8362-f15a76334a75/resource/cfbcf6f1-7ce5-472f-bfd3-a478e67e0366/download/datadotgov_ais22.csv",
        "programs_csv": "https://data.gov.au/data/dataset/311c24f3-fc09-42e7-8362-f15a76334a75/resource/3843ebfa-2866-4d76-bc22-2b6cf250b7e0/download/datadotgov_ais22_programs.csv",
    },
    2023: {
        "main_csv":     "https://data.gov.au/data/dataset/ff6905d6-9d5d-4ef1-8478-72b833864fb7/resource/2b0fb746-57c5-4523-bb4c-74b7b78279d9/download/datadotgov_ais23.csv",
        "programs_csv": "https://data.gov.au/data/dataset/ff6905d6-9d5d-4ef1-8478-72b833864fb7/resource/1fc1ecea-b9ec-45e4-a4f8-090ba2912e14/download/datadotgov_ais23_programs.csv",
    },
}

OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "acnc"


def _download(url: str, dest: Path, *, force: bool) -> bool:
    """Use curl so we get connect retries + resume on data.gov.au flakiness."""
    if dest.exists() and not force:
        print(f"  skip (exists): {dest.name}")
        return False
    print(f"  GET {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    cmd = [
        "curl", "-fSL", "--retry", "5", "--retry-delay", "3",
        "--connect-timeout", "30", "--max-time", "600",
        "-o", str(tmp), url,
    ]
    subprocess.run(cmd, check=True)
    tmp.replace(dest)
    print(f"  wrote {dest.name} ({dest.stat().st_size:,} bytes)")
    return True


def _xlsx_to_csv(xlsx: Path, csv_out: Path) -> None:
    """Convert first worksheet to CSV. Uses read_only mode to keep memory flat."""
    from openpyxl import load_workbook

    print(f"  convert {xlsx.name} -> {csv_out.name}")
    wb = load_workbook(xlsx, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    with csv_out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        for row in ws.iter_rows(values_only=True):
            writer.writerow(["" if v is None else v for v in row])
    wb.close()


def fetch_year(year: int, *, force: bool = False) -> dict[str, Path]:
    """Download (and convert if needed) all resources for one year.

    Returns a dict mapping {"main": csv_path, "programs": csv_path | None}.
    """
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    resources = AIS_RESOURCES[year]
    out: dict[str, Path] = {}

    for key in ("main", "programs"):
        csv_url = resources.get(f"{key}_csv")
        xlsx_url = resources.get(f"{key}_xlsx")
        if not csv_url and not xlsx_url:
            continue

        if csv_url:
            csv_name = csv_url.rsplit("/", 1)[-1]
            csv_path = OUT_DIR / csv_name
            _download(csv_url, csv_path, force=force)
        else:
            xlsx_name = xlsx_url.rsplit("/", 1)[-1]
            xlsx_path = OUT_DIR / xlsx_name
            _download(xlsx_url, xlsx_path, force=force)
            csv_path = xlsx_path.with_suffix(".csv")
            if not csv_path.exists() or force:
                _xlsx_to_csv(xlsx_path, csv_path)

        out[key] = csv_path

    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--year", type=int, help="Fetch only this AIS year")
    ap.add_argument("--force", action="store_true",
                    help="Redownload even if destination exists")
    args = ap.parse_args(argv)

    years = [args.year] if args.year else sorted(AIS_RESOURCES)
    for yr in years:
        if yr not in AIS_RESOURCES:
            print(f"no known resources for {yr}", file=sys.stderr)
            return 1
        print(f"\n=== AIS {yr} ===")
        fetch_year(yr, force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
