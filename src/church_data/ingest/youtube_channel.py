"""Enumerate videos on a YouTube channel via yt-dlp and map them to sermons.

We used to rely on YouTube's ``/feeds/videos.xml?channel_id=...`` Atom
endpoint, but it started returning 404 for all channels (confirmed against
major non-church channels too). This module replaces that path with a
yt-dlp ``extract_info`` call against the channel URL — yt-dlp reads the
channel's ``/videos`` tab and returns every video's metadata without
downloading any media.

Returns a list of ``ChannelVideo`` dicts with the fields needed to build a
``sermons`` row: ``video_id``, ``title``, ``webpage_url``, ``upload_date``
(YYYYMMDD), ``duration`` (seconds), ``description``, ``thumbnail``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional


logger = logging.getLogger(__name__)


@dataclass
class ChannelVideo:
    video_id: str
    title: str
    webpage_url: str
    upload_date: Optional[str] = None        # YYYY-MM-DD
    published_at: Optional[str] = None       # ISO datetime when known
    duration_seconds: Optional[int] = None
    description: Optional[str] = None
    thumbnail_url: Optional[str] = None


def _parse_upload_date(raw: Optional[str]) -> Optional[str]:
    """yt-dlp's ``upload_date`` is a compact ``YYYYMMDD`` string. Return
    an ISO ``YYYY-MM-DD`` or None if unparseable."""
    if not raw:
        return None
    try:
        return date(int(raw[:4]), int(raw[4:6]), int(raw[6:8])).isoformat()
    except Exception:
        return None


def enumerate_channel_videos(
    channel_url: str,
    *,
    max_items: int = 200,
    ydl_opts: Optional[dict] = None,
) -> list[ChannelVideo]:
    """Return up-to ``max_items`` videos for a YouTube channel URL.

    Accepts any yt-dlp-understood channel URL: ``/channel/UC...``,
    ``/@handle``, ``/c/name``, ``/user/name``. ``playlist_items`` limits
    the fetch so large channels don't blow the budget on a first run.
    ``extract_flat='in_playlist'`` gives us per-video metadata (including
    upload date) without opening each video page — the modern replacement
    for "give me the RSS feed".
    """
    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError
    except ImportError as exc:
        logger.error("yt-dlp not installed: %s", exc)
        return []

    opts: dict = {
        "skip_download": True,
        "extract_flat": "in_playlist",
        "playlist_items": f"1:{int(max_items)}",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": True,
    }
    if ydl_opts:
        opts.update(ydl_opts)

    # Append /videos to channel URLs so yt-dlp reads the channel's uploads
    # tab rather than the default Home tab (which mixes shorts / featured
    # content and skews the sermon set). Already /videos or /streams is OK.
    url = channel_url
    if "/videos" not in url and "/streams" not in url and "/playlist" not in url:
        url = url.rstrip("/") + "/videos"

    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        logger.warning("yt-dlp channel enumerate failed for %s: %s", url, exc)
        return []
    except Exception as exc:
        logger.warning("yt-dlp unexpected error for %s: %s", url, exc)
        return []

    if not info or "entries" not in info:
        return []

    videos: list[ChannelVideo] = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        vid = entry.get("id")
        title = entry.get("title")
        if not vid or not title:
            continue
        webpage = entry.get("url") or entry.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}"
        # yt-dlp's flat extractor sometimes returns a bare video ID as
        # ``url``. Normalise to a real watch URL so downstream code can
        # follow the link without ambiguity.
        if webpage and not webpage.startswith("http"):
            webpage = f"https://www.youtube.com/watch?v={webpage}"
        upload_iso = _parse_upload_date(entry.get("upload_date"))
        ts = entry.get("timestamp")
        published_iso: Optional[str] = None
        if isinstance(ts, (int, float)):
            try:
                published_iso = datetime.utcfromtimestamp(int(ts)).isoformat() + "Z"
            except Exception:
                published_iso = None
        dur = entry.get("duration")
        videos.append(ChannelVideo(
            video_id=vid,
            title=title,
            webpage_url=webpage,
            upload_date=upload_iso,
            published_at=published_iso,
            duration_seconds=int(dur) if isinstance(dur, (int, float)) else None,
            description=entry.get("description"),
            thumbnail_url=entry.get("thumbnail"),
        ))

    return videos


def fetch_video_metadata(video_url: str) -> Optional[ChannelVideo]:
    """Return per-video metadata (including ``upload_date``) via yt-dlp.

    Uses ``player_client=['android']`` — the only client that currently
    bypasses YouTube's "Sign in to confirm you're not a bot" block without
    cookie auth. The android endpoint returns the structured metadata but
    NOT the video description (which would require the web client), so we
    only rely on it for date / duration / title.

    Returns None on failure; callers should preserve the existing sermon
    row and retry later.
    """
    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError
    except ImportError as exc:
        logger.error("yt-dlp not installed: %s", exc)
        return None

    opts = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": False,
        "extractor_args": {"youtube": {"player_client": ["android"]}},
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
    except DownloadError as exc:
        logger.debug("android-client metadata failed for %s: %s", video_url, exc)
        return None
    except Exception as exc:
        logger.debug("metadata unexpected error %s: %s", video_url, exc)
        return None

    if not info:
        return None
    vid = info.get("id") or ""
    upload_iso = _parse_upload_date(info.get("upload_date"))
    ts = info.get("timestamp") or info.get("release_timestamp")
    published_iso: Optional[str] = None
    if isinstance(ts, (int, float)):
        try:
            published_iso = datetime.utcfromtimestamp(int(ts)).isoformat() + "Z"
        except Exception:
            published_iso = None
    dur = info.get("duration")
    return ChannelVideo(
        video_id=vid,
        title=info.get("title") or "",
        webpage_url=info.get("webpage_url") or video_url,
        upload_date=upload_iso,
        published_at=published_iso,
        duration_seconds=int(dur) if isinstance(dur, (int, float)) else None,
        description=info.get("description"),
        thumbnail_url=info.get("thumbnail"),
    )


def video_to_sermon_row(v: ChannelVideo, *, church_id: int) -> dict:
    """Map a ChannelVideo to the ``sermons`` table shape.

    GUID uses the ``yt:<video_id>`` prefix so it can never collide with a
    podcast GUID even if a feed happens to reuse the bare YouTube ID as
    its item GUID.
    """
    return {
        "church_id": church_id,
        "title": v.title,
        "author": None,
        "preacher": None,
        "summary": (v.description or "")[:2000] or None,
        "sermon_date": v.upload_date,
        "published_at": v.published_at or (
            v.upload_date + "T00:00:00Z" if v.upload_date else None
        ),
        "audio_url": None,
        "duration_seconds": v.duration_seconds,
        "guid": f"yt:{v.video_id}",
        "source_link": v.webpage_url,
        "series_name": None,
        "episode_number": None,
        "image_url": v.thumbnail_url,
        "keywords": None,
        "transcript_url": None,
    }
