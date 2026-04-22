#!/usr/bin/env python3
"""Walk ``data/webs/raw/crawls/`` and produce structured extracts under
``data/webs/processed/crawls/`` using ``church_data.crawl.extract``.

For each ``{domain}_{date}/`` folder it writes:

  data/webs/processed/crawls/{domain}_{date}/
    ├── articles.csv           one row per page with front-matter fields
    ├── events.csv             deduped events with source_pages joined by ";"
    ├── authors.csv            name, url, article_count (descending)
    ├── links.csv              every classified link (scheme, target, label, is_external, source_page)
    ├── emails.csv             deduped mailto: targets with source_pages
    ├── phones.csv             deduped tel: targets with source_pages
    ├── external_domains.csv   unique external hosts with link_count
    ├── navigation.json        the hierarchical menu parsed from _navigation.md
    └── md_with_frontmatter/   per-page *.md copies prefixed with a YAML header

Usage:
    python scripts/extract_from_crawls.py
    python scripts/extract_from_crawls.py data/webs/raw/crawls/gracecommunity.org.au_2026-04-21
    python scripts/extract_from_crawls.py --src data/webs/raw/crawls --out data/webs/processed/crawls
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from church_data.crawl.extract import extract_site, write_with_front_matter


def _domain_from_dirname(name: str) -> str:
    """``gracecommunity.org.au_2026-04-21`` → ``gracecommunity.org.au``."""
    # Strip trailing `_YYYY-MM-DD` if present.
    if len(name) > 11 and name[-11] == "_" and name[-10:].count("-") == 2:
        return name[:-11]
    return name


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})
    return len(rows)


def process_site(site_dir: Path, out_root: Path) -> dict[str, int]:
    domain = _domain_from_dirname(site_dir.name)
    base_url = f"https://{domain}"
    data = extract_site(site_dir, base_url)

    target = out_root / site_dir.name
    target.mkdir(parents=True, exist_ok=True)

    counts: dict[str, int] = {}
    counts["articles"] = _write_csv(
        target / "articles.csv",
        data["articles"],
        [
            "url", "title", "subtitle", "published_date", "category",
            "author_name", "author_url", "hero_image", "body_chars",
        ],
    )

    events_rows = [
        {
            "name": e["name"],
            "url": e["url"],
            "when": e.get("when") or "",
            "source_pages_count": len(e.get("source_pages", [])),
            "source_pages": ";".join(e.get("source_pages", [])),
        }
        for e in data["events"]
    ]
    counts["events"] = _write_csv(
        target / "events.csv",
        events_rows,
        ["name", "url", "when", "source_pages_count", "source_pages"],
    )

    counts["authors"] = _write_csv(
        target / "authors.csv",
        data["authors"],
        ["name", "url", "article_count"],
    )

    counts["links"] = _write_csv(
        target / "links.csv",
        data["links"],
        ["scheme", "target", "label", "is_external", "source_page"],
    )
    counts["emails"] = _write_csv(
        target / "emails.csv",
        data["emails"],
        ["email", "source_pages_count", "source_pages"],
    )
    counts["phones"] = _write_csv(
        target / "phones.csv",
        data["phones"],
        ["phone", "source_pages_count", "source_pages"],
    )
    counts["external_domains"] = _write_csv(
        target / "external_domains.csv",
        data["external_domains"],
        ["domain", "link_count", "sample_url"],
    )

    (target / "navigation.json").write_text(
        json.dumps(data["navigation"], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    counts["navigation"] = len(data["navigation"])

    counts["md_with_frontmatter"] = write_with_front_matter(
        site_dir, target / "md_with_frontmatter", base_url
    )
    return counts


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("paths", nargs="*", help="Specific {domain}_{date} folders to process")
    p.add_argument("--src", default="data/webs/raw/crawls",
                   help="Crawls root when no paths given (default: data/webs/raw/crawls)")
    p.add_argument("--out", default="data/webs/processed/crawls",
                   help="Output root (default: data/webs/processed/crawls)")
    args = p.parse_args(argv)

    out_root = Path(args.out)
    targets: list[Path] = []
    if args.paths:
        targets = [Path(x) for x in args.paths]
    else:
        src = Path(args.src)
        if not src.exists():
            print(f"no crawls root at {src}", file=sys.stderr)
            return 1
        for child in sorted(src.iterdir()):
            if child.is_dir():
                targets.append(child)

    if not targets:
        print("no site folders to process", file=sys.stderr)
        return 1

    for site_dir in targets:
        if not site_dir.exists():
            print(f"skip missing: {site_dir}", file=sys.stderr)
            continue
        counts = process_site(site_dir, out_root)
        print(
            f"{site_dir.name}: "
            + " ".join(f"{k}={v}" for k, v in counts.items())
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
