"""Fetch YouTube transcripts via yt-dlp (no video download).

Uses yt-dlp's subtitle-only mode (``skip_download=True`` with
``writesubtitles`` + ``writeautomaticsub``) to pull captions from the same
timedtext endpoint the YouTube web player uses. Prefers manually uploaded
subtitles over auto-generated, and English variants in AU/GB/US/generic
order.

No YouTube Data API quota is consumed; the only auth surface is the public
timedtext endpoint, so rate-limiting is the caller's responsibility (the
``fetch-transcripts`` CLI adds a configurable sleep between calls).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

# Preference order for language tags. AU first, then the other common English
# variants, then generic ``en``. yt-dlp expands ``en.*`` style wildcards so
# we also pass the bare prefixes to catch ``en-orig`` / ``en-auto`` forms.
DEFAULT_LANGS: tuple[str, ...] = ("en-AU", "en-GB", "en-US", "en", "en.*")

_YT_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "youtu.be",
}

_UNAVAILABLE_MARKERS = (
    "video unavailable",
    "this video is unavailable",
    "private video",
    "this video is private",
    "sign in to confirm your age",
    "has been removed",
    "has been terminated",
    "members-only",
    "members only",
    "premieres",
    "video not available",
)


@dataclass
class TranscriptSegment:
    start: float
    end: float
    text: str


@dataclass
class TranscriptResult:
    status: str  # success | no_captions | unavailable | error
    video_id: Optional[str] = None
    language: Optional[str] = None
    source: Optional[str] = None  # yt-dlp-manual | yt-dlp-auto
    text: Optional[str] = None
    segments: list[TranscriptSegment] = field(default_factory=list)
    error_detail: Optional[str] = None


# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------


_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{11}$")


def _is_valid_id(vid: Optional[str]) -> bool:
    return bool(vid) and bool(_ID_RE.match(vid))


def extract_video_id(url: Optional[str]) -> Optional[str]:
    """Pull the 11-char video id out of any common YouTube URL form.

    Accepts ``watch?v=``, ``youtu.be/``, ``/embed/``, ``/v/``, ``/shorts/``,
    and ``/live/`` paths across the main and nocookie hosts. Returns None
    for anything else (including non-YouTube URLs).
    """
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _YT_HOSTS and not host.endswith(".youtube.com"):
        return None
    if host == "youtu.be":
        vid = parsed.path.lstrip("/").split("/", 1)[0]
        return vid if _is_valid_id(vid) else None
    if parsed.path == "/watch":
        qs = parse_qs(parsed.query)
        vid = (qs.get("v") or [None])[0]
        return vid if _is_valid_id(vid) else None
    for prefix in ("/embed/", "/v/", "/shorts/", "/live/"):
        if parsed.path.startswith(prefix):
            vid = parsed.path[len(prefix):].split("/", 1)[0]
            return vid if _is_valid_id(vid) else None
    return None


# ---------------------------------------------------------------------------
# Caption parsers (SRT + VTT)
# ---------------------------------------------------------------------------


_TAG_RE = re.compile(r"<[^>]+>")


def _strip_tags(s: str) -> str:
    return _TAG_RE.sub("", s)


def _srt_ts_to_seconds(ts: str) -> float:
    h, m, rest = ts.split(":")
    s, ms = rest.split(",") if "," in rest else (rest, "0")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


_SRT_BLOCK_RE = re.compile(
    r"(?:\d+\s*\n)?"
    r"(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})[^\n]*\n"
    r"(.*?)(?=\n\s*\n|\Z)",
    re.DOTALL,
)


def parse_srt(raw: str) -> list[TranscriptSegment]:
    out: list[TranscriptSegment] = []
    for m in _SRT_BLOCK_RE.finditer(raw):
        start_ts = m.group(1).replace(".", ",")
        end_ts = m.group(2).replace(".", ",")
        try:
            start = _srt_ts_to_seconds(start_ts)
            end = _srt_ts_to_seconds(end_ts)
        except Exception:
            continue
        text = _strip_tags(m.group(3)).strip()
        if text:
            out.append(TranscriptSegment(start=start, end=end, text=text))
    return out


def _vtt_ts_to_seconds(ts: str) -> float:
    ts = ts.replace(",", ".").strip()
    parts = ts.split(":")
    nums = [float(p) for p in parts]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0]


def parse_vtt(raw: str) -> list[TranscriptSegment]:
    """Minimal WebVTT parser. Skips header / STYLE / NOTE / REGION blocks."""
    out: list[TranscriptSegment] = []
    # Normalise line endings and strip BOM.
    raw = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", raw.strip())
    for block in blocks:
        lines = [l for l in block.split("\n") if l.strip()]
        if not lines:
            continue
        head = lines[0].upper()
        if head.startswith(("WEBVTT", "STYLE", "NOTE", "REGION")):
            continue
        timing_idx = next(
            (i for i, l in enumerate(lines) if "-->" in l), None
        )
        if timing_idx is None:
            continue
        timing = lines[timing_idx]
        try:
            left, right = timing.split("-->", 1)
            start = _vtt_ts_to_seconds(left.strip().split()[0])
            end = _vtt_ts_to_seconds(right.strip().split()[0])
        except Exception:
            continue
        text = _strip_tags("\n".join(lines[timing_idx + 1:])).strip()
        if text:
            out.append(TranscriptSegment(start=start, end=end, text=text))
    return out


# ---------------------------------------------------------------------------
# yt-dlp integration
# ---------------------------------------------------------------------------


def _is_unavailable_error(msg: str) -> bool:
    low = msg.lower()
    return any(marker in low for marker in _UNAVAILABLE_MARKERS)


def _lang_from_filename(path: Path, video_id: str) -> str:
    """yt-dlp writes files as ``{video_id}.{lang}.{ext}``.

    Returns the language tag (``en-AU``, ``en``, ``en-orig``, ...) or ''.
    """
    stem = path.stem  # drops final extension
    prefix = f"{video_id}."
    if stem.startswith(prefix):
        return stem[len(prefix):]
    return ""


def _pick_subtitle_file(
    work_dir: Path,
    video_id: str,
    info: dict,
    preferred: Iterable[str],
) -> tuple[Optional[Path], Optional[str], Optional[str]]:
    """Pick the best subtitle file yt-dlp wrote for this video.

    Preference order:
      1. Manual subs in the requested language list, in preference order.
      2. Manual subs in any other language.
      3. Auto-generated subs in the requested language list.
      4. Any remaining auto file.

    Returns ``(path, language, source)`` where source is
    ``yt-dlp-manual`` | ``yt-dlp-auto``, or ``(None, None, None)`` if no
    file was produced.
    """
    files = sorted(work_dir.glob(f"{video_id}.*.srt")) + sorted(
        work_dir.glob(f"{video_id}.*.vtt")
    )
    if not files:
        return None, None, None

    manual_langs = set((info or {}).get("subtitles") or {})
    auto_langs = set((info or {}).get("automatic_captions") or {})
    preferred_list = list(preferred)

    def _rank(lang: str) -> int:
        # Lower is better; -1 = not in preferred list.
        for i, p in enumerate(preferred_list):
            if lang == p or (p.endswith(".*") and lang.startswith(p[:-2])):
                return i
        return len(preferred_list)

    indexed = [(_lang_from_filename(f, video_id), f) for f in files]
    # Drop files we can't identify.
    indexed = [(lang, f) for lang, f in indexed if lang]

    # Bucket by manual / auto using info dict hints.
    manual = [(lang, f) for lang, f in indexed if lang in manual_langs]
    auto = [(lang, f) for lang, f in indexed if lang in auto_langs
            and lang not in manual_langs]
    other = [(lang, f) for lang, f in indexed
             if lang not in manual_langs and lang not in auto_langs]

    if manual:
        manual.sort(key=lambda p: _rank(p[0]))
        lang, path = manual[0]
        return path, lang, "yt-dlp-manual"
    if auto:
        auto.sort(key=lambda p: _rank(p[0]))
        lang, path = auto[0]
        return path, lang, "yt-dlp-auto"
    if other:
        # Unknown provenance — treat as auto since manual subs usually show
        # up in info["subtitles"].
        other.sort(key=lambda p: _rank(p[0]))
        lang, path = other[0]
        return path, lang, "yt-dlp-auto"
    return None, None, None


def fetch_transcript(
    video_url: str,
    *,
    languages: Iterable[str] = DEFAULT_LANGS,
    tmp_dir: Optional[Path] = None,
) -> TranscriptResult:
    """Fetch one YouTube video's captions via yt-dlp, no video download.

    ``tmp_dir`` lets the caller hand in a pre-made working directory; if
    None a throwaway dir is created and removed on return.
    """
    video_id = extract_video_id(video_url)
    if not video_id:
        return TranscriptResult(
            status="unavailable", error_detail="not a YouTube URL",
        )

    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError, ExtractorError
    except ImportError as exc:
        return TranscriptResult(
            status="error",
            video_id=video_id,
            error_detail=f"yt-dlp not installed: {exc}",
        )

    owns_tmp = tmp_dir is None
    work = Path(tmp_dir) if tmp_dir else Path(tempfile.mkdtemp(prefix="yt_subs_"))
    work.mkdir(parents=True, exist_ok=True)

    lang_list = list(languages)
    opts = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": lang_list,
        "subtitlesformat": "srt/vtt/best",
        "outtmpl": str(work / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": False,
    }

    info: dict = {}
    try:
        with YoutubeDL(opts) as ydl:
            extracted = ydl.extract_info(video_url, download=True)
            info = extracted if isinstance(extracted, dict) else {}
    except (DownloadError, ExtractorError) as exc:
        msg = str(exc)
        status = "unavailable" if _is_unavailable_error(msg) else "error"
        result = TranscriptResult(
            status=status, video_id=video_id, error_detail=msg[:500],
        )
        if owns_tmp:
            shutil.rmtree(work, ignore_errors=True)
        return result
    except Exception as exc:  # noqa: BLE001 — yt-dlp raises odd exceptions
        result = TranscriptResult(
            status="error",
            video_id=video_id,
            error_detail=f"{type(exc).__name__}: {exc}"[:500],
        )
        if owns_tmp:
            shutil.rmtree(work, ignore_errors=True)
        return result

    try:
        path, lang, source = _pick_subtitle_file(
            work, video_id, info, lang_list,
        )
        if path is None:
            return TranscriptResult(
                status="no_captions",
                video_id=video_id,
                error_detail="yt-dlp wrote no subtitle file",
            )
        raw = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix.lower() == ".vtt":
            segments = parse_vtt(raw)
        else:
            segments = parse_srt(raw)
        if not segments:
            return TranscriptResult(
                status="no_captions",
                video_id=video_id,
                language=lang,
                source=source,
                error_detail="subtitle file had no parseable cues",
            )
        text = "\n".join(seg.text for seg in segments)
        return TranscriptResult(
            status="success",
            video_id=video_id,
            language=lang,
            source=source,
            text=text,
            segments=segments,
        )
    finally:
        if owns_tmp:
            shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# DB row helper
# ---------------------------------------------------------------------------


def result_to_db_row(sermon_id: int, result: TranscriptResult) -> dict:
    """Flatten a TranscriptResult into the dict expected by
    ``db.upsert_sermon_transcript``.
    """
    segments_json: Optional[str] = None
    if result.segments:
        segments_json = json.dumps(
            [asdict(s) for s in result.segments], ensure_ascii=False,
        )
    return {
        "sermon_id": sermon_id,
        "video_id": result.video_id,
        "language": result.language,
        "source": result.source,
        "status": result.status,
        "text": result.text,
        "segments_json": segments_json,
        "error_detail": result.error_detail,
    }
