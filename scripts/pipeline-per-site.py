"""Stream per-site completions from a crawl log with the church name
attached. One output line per site finish; grep-friendly.

Run as: python3 scripts/pipeline-per-site.py /tmp/pipeline-100.log
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from pathlib import Path


SITE_RE = re.compile(
    r"^site=(?P<url>\S+)\s+status=(?P<status>\w+)\s+pages=(?P<pages>\d+)"
    r"(?:\s+feeds=(?P<feeds>\d+))?(?:\s+cats=(?P<cats>\[[^\]]*\]))?"
    r"(?:\s+secs=(?P<secs>[\d.]+))?(?:\s+err=(?P<err>.*))?$"
)


def host_of(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?([^/]+)", url)
    return (m.group(1).lower() if m else url).rstrip("/")


def load_church_map(db_path: Path) -> dict[str, str]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    m: dict[str, str] = {}
    for r in conn.execute("SELECT name, website FROM churches WHERE website IS NOT NULL"):
        h = host_of(r["website"])
        m.setdefault(h, r["name"])
    conn.close()
    return m


def tail(path: Path):
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        fh.seek(0, os.SEEK_END)
        while True:
            line = fh.readline()
            if not line:
                time.sleep(0.5)
                continue
            yield line.rstrip("\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("log", type=Path)
    ap.add_argument("--db", type=Path,
                    default=Path("data/church_data.db"))
    args = ap.parse_args()

    name_by_host = load_church_map(args.db)

    for line in tail(args.log):
        m = SITE_RE.match(line)
        if not m:
            continue
        d = m.groupdict()
        host = host_of(d["url"])
        name = name_by_host.get(host, "(unknown)")[:45]
        status = d["status"]
        pages = d["pages"]
        cats = d.get("cats") or ""
        secs = d.get("secs") or "?"
        err = d.get("err") or ""
        marker = {
            "success": "OK    ",
            "partial": "PART  ",
            "no_pages": "EMPTY ",
            "error": "ERROR ",
        }.get(status, status)
        suffix = f" | {cats}" if cats and cats != "[]" else ""
        if err:
            suffix += f" | err={err[:60]}"
        print(f"{marker} {name:<45s}  {host:<38s}  pages={pages:>3s}  secs={secs:>5s}s{suffix}",
              flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
