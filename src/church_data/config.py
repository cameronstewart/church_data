"""Runtime configuration and paths."""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent.parent  # package is at src/church_data/
DATA_DIR = Path(os.environ.get("CHURCH_DATA_DIR", PROJECT_ROOT / "data"))
SEEDS_DIR = DATA_DIR / "seeds"
TAXONOMY_DIR = DATA_DIR / "taxonomy"

DB_PATH = Path(os.environ.get("CHURCH_DATA_DB", DATA_DIR / "church_data.db"))
GEOCODE_CACHE_PATH = DATA_DIR / "geocode_cache.json"

USER_AGENT = "church-data/0.1 (+https://github.com/cameronstewart/church_data)"
HTTP_TIMEOUT = 15.0
PER_HOST_DELAY_SECONDS = 1.0

# Known podcast-host domains whose URLs on a church website are good candidates.
PODCAST_HOST_PATTERNS = (
    "podbean.com",
    "buzzsprout.com",
    "jellycast.com",
    "acast.com",
    "spreaker.com",
    "anchor.fm",
    "transistor.fm",
    "libsyn.com",
    "simplecast.com",
    "captivate.fm",
    "blubrry.com",
)

# URL path substrings that often lead to an RSS feed.
FEED_PATH_HINTS = (
    "/feed",
    "/rss",
    "/podcast",
    "/sermons",
    "/media",
    "itunes.rss",
    "podcast.xml",
)


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SEEDS_DIR.mkdir(parents=True, exist_ok=True)
    TAXONOMY_DIR.mkdir(parents=True, exist_ok=True)
