#!/usr/bin/env python3
"""Convert dns-crawl skill output (Markdown tables) to CSV.

Reads ``subdomains.md``, ``dns-records.md``, and ``http-check.md`` from the
raw side of the pipeline (``data/webs/raw/ping/{domain}_domains_{YYYY-MM-DD}/``)
and writes the corresponding CSVs to the processed side
(``data/webs/processed/ping/{same-folder}/``):

  - subdomains.csv   columns: subdomain, sources
  - dns-records.csv  columns: domain, record_type, value
  - http-check.csv   columns: domain, https_status, http_status, redirect, notes, alive

Usage:
    python scripts/dns_md_to_csv.py                              # process every raw folder
    python scripts/dns_md_to_csv.py data/webs/raw/ping/<dir>     # one folder
    python scripts/dns_md_to_csv.py --src data/webs/raw/ping --out data/webs/processed/ping
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path


_TABLE_ROW = re.compile(r"^\|(.+)\|$")


def _strip_md(s: str) -> str:
    s = s.strip()
    if s.startswith("`") and s.endswith("`"):
        s = s[1:-1]
    return s.strip("*").strip()


def _read_table(lines: list[str], start: int) -> tuple[list[str], list[list[str]], int]:
    """Read a markdown table starting at ``start``. Returns (headers, rows, next_idx)."""
    if start >= len(lines):
        return [], [], start
    m = _TABLE_ROW.match(lines[start].rstrip())
    if not m:
        return [], [], start
    headers = [_strip_md(c) for c in m.group(1).split("|")]
    # Separator line
    if start + 1 < len(lines) and re.match(r"^\|[\s\-:|]+\|$", lines[start + 1].rstrip()):
        i = start + 2
    else:
        i = start + 1
    rows: list[list[str]] = []
    while i < len(lines):
        row = lines[i].rstrip()
        m = _TABLE_ROW.match(row)
        if not m:
            break
        rows.append([_strip_md(c) for c in m.group(1).split("|")])
        i += 1
    return headers, rows, i


def parse_subdomains(md: str) -> list[dict]:
    """Extract the 'All Subdomains' table."""
    lines = md.splitlines()
    out: list[dict] = []
    for i, line in enumerate(lines):
        if line.strip().startswith("## All Subdomains"):
            headers, rows, _ = _read_table(lines, i + 2)
            for row in rows:
                if len(row) >= 2 and not row[0].startswith("**"):
                    out.append({"subdomain": row[0], "sources": row[1]})
            break
    return out


def parse_dns_records(md: str) -> list[dict]:
    """Walk every per-domain `### subdomain` heading and read its table."""
    lines = md.splitlines()
    out: list[dict] = []
    current_domain: str | None = None
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("### "):
            current_domain = line[4:].strip()
            i += 1
            continue
        if current_domain and _TABLE_ROW.match(line):
            headers, rows, next_i = _read_table(lines, i)
            for row in rows:
                if len(row) >= 2:
                    out.append(
                        {
                            "domain": current_domain,
                            "record_type": row[0],
                            "value": row[1],
                        }
                    )
            i = next_i
            continue
        i += 1
    return out


def parse_http_check(md: str) -> list[dict]:
    """Read the Summary table and the Alive/Unreachable lists."""
    lines = md.splitlines()
    summary: list[dict] = []
    alive: set[str] = set()
    unreachable: set[str] = set()

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("## Summary"):
            _headers, rows, next_i = _read_table(lines, i + 2)
            for row in rows:
                if len(row) >= 5:
                    summary.append(
                        {
                            "domain": row[0],
                            "https_status": row[1] if row[1] != "—" else "",
                            "http_status": row[2] if row[2] != "—" else "",
                            "redirect": row[3] if row[3] != "—" else "",
                            "notes": row[4],
                        }
                    )
            i = next_i
            continue
        if line.startswith("## Alive"):
            i += 1
            while i < len(lines) and not lines[i].startswith("##"):
                if lines[i].lstrip().startswith("- "):
                    alive.add(lines[i].lstrip()[2:].strip())
                i += 1
            continue
        if line.startswith("## Unreachable"):
            i += 1
            while i < len(lines) and not lines[i].startswith("##"):
                if lines[i].lstrip().startswith("- "):
                    unreachable.add(lines[i].lstrip()[2:].strip())
                i += 1
            continue
        i += 1

    for row in summary:
        if row["domain"] in alive:
            row["alive"] = "true"
        elif row["domain"] in unreachable:
            row["alive"] = "false"
        else:
            row["alive"] = ""
    return summary


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})


def convert_folder(src: Path, dest: Path) -> dict[str, int]:
    """Read DNS markdown from ``src`` and write matching CSVs to ``dest``."""
    dest.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    sub_md = src / "subdomains.md"
    if sub_md.exists():
        rows = parse_subdomains(sub_md.read_text(encoding="utf-8"))
        _write_csv(dest / "subdomains.csv", rows, ["subdomain", "sources"])
        counts["subdomains"] = len(rows)
    rec_md = src / "dns-records.md"
    if rec_md.exists():
        rows = parse_dns_records(rec_md.read_text(encoding="utf-8"))
        _write_csv(dest / "dns-records.csv", rows, ["domain", "record_type", "value"])
        counts["dns-records"] = len(rows)
    http_md = src / "http-check.md"
    if http_md.exists():
        rows = parse_http_check(http_md.read_text(encoding="utf-8"))
        _write_csv(
            dest / "http-check.csv",
            rows,
            ["domain", "https_status", "http_status", "redirect", "notes", "alive"],
        )
        counts["http-check"] = len(rows)
    return counts


def main(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("paths", nargs="*",
                   help="Specific {domain}_domains_{date} folders to process")
    p.add_argument("--src", default="data/webs/raw/ping",
                   help="Raw ping root when no paths given (default: data/webs/raw/ping)")
    p.add_argument("--out", default="data/webs/processed/ping",
                   help="Processed ping root (default: data/webs/processed/ping)")
    args = p.parse_args(argv)

    out_root = Path(args.out)
    targets: list[Path] = []
    if args.paths:
        for arg in args.paths:
            q = Path(arg)
            if not q.exists():
                print(f"missing: {q}", file=sys.stderr)
                continue
            if (q / "subdomains.md").exists() or (q / "dns-records.md").exists():
                targets.append(q)
            else:
                for child in sorted(q.iterdir()):
                    if child.is_dir() and (
                        (child / "subdomains.md").exists()
                        or (child / "dns-records.md").exists()
                    ):
                        targets.append(child)
    else:
        src = Path(args.src)
        if not src.exists():
            print(f"no raw ping root at {src}", file=sys.stderr)
            return 1
        for child in sorted(src.iterdir()):
            if child.is_dir() and (
                (child / "subdomains.md").exists()
                or (child / "dns-records.md").exists()
            ):
                targets.append(child)

    if not targets:
        print("no DNS markdown folders found", file=sys.stderr)
        return 1

    for folder in targets:
        dest = out_root / folder.name
        counts = convert_folder(folder, dest)
        summary = " ".join(f"{k}={v}" for k, v in counts.items())
        print(f"{folder.name}: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
