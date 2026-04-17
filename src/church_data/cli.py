"""Command-line entry points."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import config, db
from .ingest import pipeline


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _cmd_init_db(args: argparse.Namespace) -> int:
    path = db.init_db()
    print(f"Initialised database at {path}")
    return 0


def _cmd_seed(args: argparse.Namespace) -> int:
    feeds_path = Path(args.feeds) if args.feeds else config.SEEDS_DIR / "feeds.yml"
    if not feeds_path.exists():
        print(f"Seed file not found: {feeds_path}", file=sys.stderr)
        return 1
    db.init_db()
    with db.connect() as conn:
        count = pipeline.seed_from_file(conn, str(feeds_path))
    print(f"Seeded {count} churches from {feeds_path}")
    return 0


def _cmd_ingest(args: argparse.Namespace) -> int:
    db.init_db()
    with db.connect() as conn:
        stats = pipeline.run_ingest(conn)
        if args.geocode:
            updated = pipeline.geocode_churches(conn)
            print(f"Geocoded {updated} churches")
    print(
        f"feeds_processed={stats.feeds_processed} "
        f"sermons_added={stats.sermons_added} "
        f"bible_refs={stats.bible_refs_added} "
        f"themes={stats.themes_added} "
        f"errors={stats.errors}"
    )
    return 0 if stats.errors == 0 else 2


def _cmd_discover(args: argparse.Namespace) -> int:
    db.init_db()
    with db.connect() as conn:
        stats = pipeline.run_discover(conn, dry_run=args.dry_run)
    print(
        f"directory_hits={stats['directory_hits']} "
        f"candidate_feeds={stats['candidate_feeds']} "
        f"validated={stats['validated']} "
        f"errors={stats['errors']}"
    )
    return 0


def _cmd_dashboard(args: argparse.Namespace) -> int:
    """Exec `streamlit run` against the dashboard app."""
    import os
    import shutil

    app_path = Path(__file__).parent / "dashboard" / "app.py"
    streamlit = shutil.which("streamlit")
    if not streamlit:
        print("streamlit is not installed. Run `pip install streamlit`.", file=sys.stderr)
        return 1
    os.execvp(streamlit, [streamlit, "run", str(app_path)])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="church-data", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="Create the SQLite schema")
    p.set_defaults(func=_cmd_init_db)

    p = sub.add_parser("seed", help="Load churches from data/seeds/feeds.yml")
    p.add_argument("--feeds", help="Path to feeds YAML (defaults to data/seeds/feeds.yml)")
    p.set_defaults(func=_cmd_seed)

    p = sub.add_parser("ingest", help="Fetch all known feeds and extract metadata")
    p.add_argument("--geocode", action="store_true", help="Also geocode churches missing lat/lon")
    p.set_defaults(func=_cmd_ingest)

    p = sub.add_parser("discover", help="Scrape directories and validate new feeds")
    p.add_argument("--dry-run", action="store_true", help="Print candidates without writing")
    p.set_defaults(func=_cmd_discover)

    p = sub.add_parser("dashboard", help="Launch the Streamlit dashboard")
    p.set_defaults(func=_cmd_dashboard)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(getattr(args, "verbose", False))
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
