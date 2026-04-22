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

# YouTube Data API v3. Free tier: 10,000 quota units/day; channels.list with
# part=snippet,statistics costs 1 unit and accepts up to 50 channel IDs per
# call. Leave the key unset to disable the `yt-stats` command cleanly.
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY") or os.environ.get(
    "CHURCH_DATA_YOUTUBE_API_KEY"
)
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"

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
    "sermons.logos.com",
    "sermonaudio.com",
    "subsplash.com",
    "podcasts.subsplash.com",
    "fluro.io",
    "feedburner.com",
    "feedblitz.com",
    "omny.fm",
    "omnycontent.com",
    "rss.com",
    "fireside.fm",
    "pinecast.com",
    "castos.com",
    "audioboom.com",
    "soundcloud.com",
    "megaphone.fm",
    "redcircle.com",
    "feeds.soundcloud.com",
    "feeds.simplecast.com",
    "feeds.transistor.fm",
    "feeds.buzzsprout.com",
    "feeds.megaphone.fm",
    "rss.libsyn.com",
    "rss.buzzsprout.com",
    "rss.art19.com",
    "anchor.fm/s",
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
