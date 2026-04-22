"""Streamlit dashboard for church sermon metadata.

IBCS-styled visualisations: Bible testament heatmaps, geographic preaching
views, denomination small multiples, theme trends, and full-text search.

Run with: ``streamlit run src/church_data/dashboard/app.py``
"""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import pydeck as pdk
import streamlit as st

# Ensure the src directory is on sys.path so absolute imports work.
_src = str(Path(__file__).resolve().parent.parent.parent)
if _src not in sys.path:
    sys.path.insert(0, _src)

from church_data import config

# ---------------------------------------------------------------------------
# ABS Census short-code labels — keep the stored keys stable and render
# human-friendly labels at the edge. Missing keys fall through to a
# title-case of the short code.
# ---------------------------------------------------------------------------
ABS_RELIGION_LABELS = {
    "buddhism": "Buddhism",
    "christianity_anglican": "Anglican",
    "christianity_asyrin_apstlic": "Assyrian Apostolic",
    "christianity_baptist": "Baptist",
    "christianity_brethren": "Brethren",
    "christianity_catholic": "Catholic",
    "christianity_church_christ": "Churches of Christ",
    "christianity_eastrn_orthdox": "Eastern Orthodox",
    "christianity_lattr_day_snts": "Latter-day Saints",
    "christianity_lutheran": "Lutheran",
    "christianity_orintal_orthdx": "Oriental Orthodox",
    "christianity_othr_protestnt": "Other Protestant",
    "christianity_pentecostal": "Pentecostal",
    "christianity_salvation_army": "Salvation Army",
    "christianity_uniting_church": "Uniting Church",
    "christianity_christian_nfd": "Christian (nfd)",
    "christianity_othr_christian": "Other Christian",
    "christinty_jehvahs_witnses": "Jehovah's Witnesses",
    "christinty_prsbytrin_refrmd": "Presbyterian/Reformed",
    "christnty_sevnth_dy_advntst": "Seventh-day Adventist",
    "hinduism": "Hinduism",
    "islam": "Islam",
    "judaism": "Judaism",
    "othr_rel_aust_abor_trad_rel": "Aboriginal Traditional",
    "othr_rel_sikhism": "Sikhism",
    "othr_reln_other_reln_groups": "Other Religion",
    "sb_osb_nra_nr": "No Religion",
    "sb_osb_nra_sb": "Secular Belief",
    "sb_osb_nra_osb": "Other Spiritual Belief",
    "religious_affiliation_ns": "Not Stated",
}

ABS_LANGUAGE_LABELS = {
    "pseo": "English only",
    "pol_oth": "Other language",
    "pol_cl_mandarin": "Mandarin",
    "pol_cl_canton": "Cantonese",
    "pol_cl_oth": "Other Chinese",
    "pol_arabic": "Arabic",
    "pol_vietnamese": "Vietnamese",
    "pol_ial_punjabi": "Punjabi",
    "pol_ial_hindi": "Hindi",
    "pol_ial_nepali": "Nepali",
    "pol_ial_urdu": "Urdu",
    "pol_ial_guj": "Gujarati",
    "pol_ial_bengali": "Bengali",
    "pol_ial_sinhal": "Sinhalese",
    "pol_ial_oth": "Other Indo-Aryan",
    "pol_greek": "Greek",
    "pol_italian": "Italian",
    "pol_spanish": "Spanish",
    "pol_sal_tagalog": "Tagalog",
    "pol_sal_filipin": "Filipino",
    "pol_sal_indon": "Indonesian",
    "pol_sal_oth": "Other SE Asian",
    "pol_korean": "Korean",
    "pol_japan": "Japanese",
    "pol_tamil": "Tamil",
    "pol_thai": "Thai",
    "pol_turkish": "Turkish",
    "pol_malayalam": "Malayalam",
    "pol_persian_ed": "Persian (Dari/Farsi)",
    "pol_russian": "Russian",
    "pol_polish": "Polish",
    "pol_french": "French",
    "pol_german": "German",
    "pol_portuguese": "Portuguese",
    "pol_samoan": "Samoan",
    "pol_khmer": "Khmer",
    "pol_serbian": "Serbian",
    "pol_croatian": "Croatian",
    "pol_macedon": "Macedonian",
    "pol_afrikaans": "Afrikaans",
    "pol_aindlng": "Australian Indigenous",
}


def _religion_label(code: str) -> str:
    return ABS_RELIGION_LABELS.get(code, code.replace("_", " ").title())


def _language_label(code: str) -> str:
    return ABS_LANGUAGE_LABELS.get(code, code.replace("_", " ").title())


# ---------------------------------------------------------------------------
# Canonical Bible book order
# ---------------------------------------------------------------------------
CANONICAL_OT = [
    "Genesis", "Exodus", "Leviticus", "Numbers", "Deuteronomy",
    "Joshua", "Judges", "Ruth", "1 Samuel", "2 Samuel",
    "1 Kings", "2 Kings", "1 Chronicles", "2 Chronicles",
    "Ezra", "Nehemiah", "Esther", "Job", "Psalms", "Proverbs",
    "Ecclesiastes", "Song of Solomon", "Isaiah", "Jeremiah",
    "Lamentations", "Ezekiel", "Daniel", "Hosea", "Joel",
    "Amos", "Obadiah", "Jonah", "Micah", "Nahum",
    "Habakkuk", "Zephaniah", "Haggai", "Zechariah", "Malachi",
]

CANONICAL_NT = [
    "Matthew", "Mark", "Luke", "John", "Acts",
    "Romans", "1 Corinthians", "2 Corinthians", "Galatians", "Ephesians",
    "Philippians", "Colossians", "1 Thessalonians", "2 Thessalonians",
    "1 Timothy", "2 Timothy", "Titus", "Philemon",
    "Hebrews", "James", "1 Peter", "2 Peter",
    "1 John", "2 John", "3 John", "Jude", "Revelation",
]

ALL_BOOKS = CANONICAL_OT + CANONICAL_NT

# ---------------------------------------------------------------------------
# IBCS colour palette
# ---------------------------------------------------------------------------
GREY_DARK = "#404040"
GREY_MID = "#808080"
GREY_LIGHT = "#b0b0b0"
GREY_BG = "#e8e8e8"
HIGHLIGHT = "#3070b0"

# GitHub contribution green scale (light to dark)
GH_GREENS = ["#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39"]


def _ibcs_layout() -> dict:
    """Return a base Plotly layout dict following IBCS conventions."""
    return dict(
        font=dict(family="Arial, Helvetica, sans-serif", size=12, color=GREY_DARK),
        plot_bgcolor="white",
        paper_bgcolor="white",
        margin=dict(l=10, r=10, t=36, b=10),
        xaxis=dict(
            showgrid=False, showline=True, linecolor=GREY_BG,
            ticks="outside", tickcolor=GREY_LIGHT,
        ),
        yaxis=dict(
            showgrid=True, gridcolor=GREY_BG, showline=True, linecolor=GREY_BG,
            ticks="outside", tickcolor=GREY_LIGHT,
        ),
    )


def _apply_ibcs(fig: go.Figure, title: str = "") -> go.Figure:
    """Apply IBCS layout to a Plotly figure."""
    layout = _ibcs_layout()
    if title:
        layout["title"] = dict(text=title, x=0, font=dict(size=14, color=GREY_DARK))
    fig.update_layout(**layout)
    return fig


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def _new_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000;")
    for attempt in range(5):
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            break
        except sqlite3.OperationalError:
            time.sleep(2)
    return conn


def _safe_query(sql: str, parse_dates=None, retries: int = 5) -> pd.DataFrame:
    for attempt in range(retries):
        try:
            conn = _new_conn()
            df = pd.read_sql_query(sql, conn, parse_dates=parse_dates)
            conn.close()
            return df
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            if attempt == retries - 1:
                return pd.DataFrame()
            time.sleep(3)
    return pd.DataFrame()


# ---------------------------------------------------------------------------
# Data loaders — filtered to Australian churches only
# ---------------------------------------------------------------------------

@st.cache_data(ttl=60)
def load_churches() -> pd.DataFrame:
    return _safe_query(
        """SELECT c.*, COUNT(s.id) AS sermon_count
             FROM churches c
             LEFT JOIN sermons s ON s.church_id = c.id
            WHERE c.feed_type = 'australian_church'
         GROUP BY c.id"""
    )


@st.cache_data(ttl=60)
def load_sermons() -> pd.DataFrame:
    return _safe_query(
        """SELECT s.*, c.name AS church_name, c.denomination,
                  c.city, c.state, c.lat, c.lon
             FROM sermons s
             JOIN churches c ON c.id = s.church_id
            WHERE c.feed_type = 'australian_church'""",
        parse_dates=["sermon_date", "published_at"],
    )


@st.cache_data(ttl=60)
def load_bible_refs() -> pd.DataFrame:
    return _safe_query(
        """SELECT b.*, s.sermon_date, s.church_id,
                  c.name AS church_name, c.denomination,
                  c.city, c.state, c.lat, c.lon
             FROM bible_references b
             JOIN sermons s ON s.id = b.sermon_id
             JOIN churches c ON c.id = s.church_id
            WHERE c.feed_type = 'australian_church'""",
        parse_dates=["sermon_date"],
    )


@st.cache_data(ttl=60)
def load_bible_refs_with_sermons() -> pd.DataFrame:
    """Bible references joined to sermon details for drill-through."""
    return _safe_query(
        """SELECT b.id AS ref_id, b.book, b.chapter, b.verse_start, b.verse_end,
                  b.reference_text, b.confidence,
                  s.id AS sermon_id, s.title, s.author, s.preacher,
                  s.series_name, s.episode_number, s.sermon_date,
                  s.audio_url, s.source_link,
                  c.name AS church_name, c.denomination, c.state
             FROM bible_references b
             JOIN sermons s ON s.id = b.sermon_id
             JOIN churches c ON c.id = s.church_id
            WHERE c.feed_type = 'australian_church'""",
        parse_dates=["sermon_date"],
    )


@st.cache_data(ttl=300)
def load_postcode_religion(postcode: str) -> pd.DataFrame:
    if not postcode:
        return pd.DataFrame()
    return _run_param_query(
        "SELECT religion, persons FROM abs_religion "
        "WHERE geography='POA' AND geography_code = ? ORDER BY persons DESC",
        (postcode,),
    )


@st.cache_data(ttl=300)
def load_postcode_language(postcode: str) -> pd.DataFrame:
    if not postcode:
        return pd.DataFrame()
    return _run_param_query(
        "SELECT language, persons FROM abs_language "
        "WHERE geography='POA' AND geography_code = ? ORDER BY persons DESC",
        (postcode,),
    )


@st.cache_data(ttl=300)
def load_church_denominations() -> pd.DataFrame:
    return _safe_query(
        "SELECT church_id, denomination, religion_code, inference_source "
        "FROM v_church_denomination"
    )


@st.cache_data(ttl=300)
def load_church_alignment() -> pd.DataFrame:
    return _safe_query(
        "SELECT church_id, denomination, persons_matching, "
        "persons_with_stated_religion, alignment_pct "
        "FROM v_church_denom_alignment"
    )


def _run_param_query(sql: str, params: tuple) -> pd.DataFrame:
    # One-off parameterised query. Not cached by st.cache_data because
    # the tuple of params already scopes each call; reuse via the calling
    # loader's own cache decorator.
    conn = _new_conn()
    try:
        return pd.read_sql_query(sql, conn, params=params)
    finally:
        conn.close()


@st.cache_data(ttl=300)
def _tier1_tables_present() -> dict[str, bool]:
    """Feature-flag the Tier 1 tables so panels render gracefully when
    the user hasn't loaded them yet (e.g. RCL requires a manual download).
    """
    conn = _new_conn()
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
            "AND name IN ('bible_cross_refs','isbe_entries','isbe_entry_refs',"
            "'rcl_readings')"
        ).fetchall()
        names = {r[0] for r in rows}
        counts: dict[str, bool] = {}
        for t in ("bible_cross_refs", "isbe_entries", "rcl_readings"):
            if t in names:
                c = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                counts[t] = c > 0
            else:
                counts[t] = False
        return counts
    finally:
        conn.close()


@st.cache_data(ttl=300)
def load_cross_refs_for_chapter(book: str, chapter: int, limit: int = 25) -> pd.DataFrame:
    """Top cross-references FROM any verse in (book, chapter), highest-voted
    first. Returns one row per target passage.
    """
    if not book:
        return pd.DataFrame()
    return _run_param_query(
        """SELECT from_verse, to_book, to_chapter, to_verse_start, to_verse_end, votes
             FROM bible_cross_refs
            WHERE from_book = ? AND from_chapter = ?
         ORDER BY votes DESC, to_book, to_chapter, to_verse_start
            LIMIT ?""",
        (book, int(chapter), int(limit)),
    )


@st.cache_data(ttl=300)
def load_cross_refs_for_verse(
    book: str, chapter: int, verse: int, limit: int = 15
) -> pd.DataFrame:
    """Top cross-references for a single verse, highest-voted first."""
    if not book:
        return pd.DataFrame()
    return _run_param_query(
        """SELECT to_book, to_chapter, to_verse_start, to_verse_end, votes
             FROM bible_cross_refs
            WHERE from_book = ? AND from_chapter = ? AND from_verse = ?
         ORDER BY votes DESC
            LIMIT ?""",
        (book, int(chapter), int(verse), int(limit)),
    )


@st.cache_data(ttl=300)
def load_corpus_chapter_counts() -> pd.DataFrame:
    """Per-(book, chapter) preaching counts across the AU corpus. Used to
    annotate a cross-ref target with 'preached here N times'.
    """
    return _safe_query(
        """SELECT b.book, b.chapter, COUNT(DISTINCT b.sermon_id) AS sermon_count
             FROM bible_references b
             JOIN sermons s ON s.id = b.sermon_id
             JOIN churches c ON c.id = s.church_id
            WHERE c.feed_type = 'australian_church'
         GROUP BY b.book, b.chapter"""
    )


@st.cache_data(ttl=300)
def load_isbe_articles_for_chapter(
    book: str, chapter: int, limit: int = 15
) -> pd.DataFrame:
    """ISBE articles that cite any verse in (book, chapter)."""
    if not book:
        return pd.DataFrame()
    return _run_param_query(
        """SELECT DISTINCT e.headword, e.slug,
                  COUNT(r.id) AS citations
             FROM isbe_entries e
             JOIN isbe_entry_refs r ON r.entry_id = e.id
            WHERE r.book = ? AND r.chapter = ?
         GROUP BY e.id, e.headword, e.slug
         ORDER BY citations DESC, e.headword
            LIMIT ?""",
        (book, int(chapter), int(limit)),
    )


@st.cache_data(ttl=300)
def load_isbe_entry(slug: str) -> pd.DataFrame:
    if not slug:
        return pd.DataFrame()
    return _run_param_query(
        "SELECT headword, body FROM isbe_entries WHERE slug = ?", (slug,),
    )


@st.cache_data(ttl=60)
def load_themes() -> pd.DataFrame:
    return _safe_query(
        """SELECT t.*, s.sermon_date, s.church_id, s.preacher,
                  c.name AS church_name, c.denomination,
                  c.city, c.state, c.lat, c.lon
             FROM themes t
             JOIN sermons s ON s.id = t.sermon_id
             JOIN churches c ON c.id = s.church_id
            WHERE c.feed_type = 'australian_church'""",
        parse_dates=["sermon_date"],
    )


@st.cache_data(ttl=300)
def load_ais_trends() -> pd.DataFrame:
    """One row per (ABN, ais_year) for religious charities, joined to the
    church record so callers can slice by denomination / state.

    Inner join on abn keeps the dataset to religious charities that are
    also present in the ``churches`` table — matches the ``--religious-only``
    filter used when the AIS CSVs were imported.

    The denomination column comes from ``v_church_denomination`` (which
    infers a specific denomination per ABN from the ACNC programs CSV)
    rather than ``churches.denomination`` — the churches column is mostly
    NULL for ACNC-sourced rows because we haven't backfilled from the
    programs classifications yet.
    """
    return _safe_query(
        """SELECT a.abn, a.ais_year, a.charity_size,
                  a.total_gross_income, a.total_revenue,
                  a.donations_and_bequests, a.government_grants,
                  a.total_expenses, a.employee_expenses,
                  a.staff_full_time, a.staff_part_time,
                  a.staff_casual, a.staff_volunteers,
                  COALESCE(v.denomination, c.denomination) AS denomination,
                  c.state
             FROM acnc_ais a
             JOIN churches c ON c.abn = a.abn
             LEFT JOIN v_church_denomination v ON v.church_id = c.id"""
    )


@st.cache_data(ttl=60)
def last_run() -> dict | None:
    for attempt in range(5):
        try:
            conn = _new_conn()
            row = conn.execute(
                "SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            result = dict(row) if row else None
            conn.close()
            return result
        except sqlite3.OperationalError:
            if attempt == 4:
                return None
            time.sleep(3)


# ---------------------------------------------------------------------------
# Tab: Overview
# ---------------------------------------------------------------------------

def _overview_tab() -> None:
    churches = load_churches()
    sermons = load_sermons()
    refs = load_bible_refs()
    themes = load_themes()
    run = last_run()

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Australian churches", len(churches))
    col2.metric("Sermons", f"{len(sermons):,}")
    col3.metric("Bible references", f"{len(refs):,}")
    col4.metric("Last ingest", run["finished_at"][:10] if run and run["finished_at"] else "---")

    st.divider()

    left, right = st.columns(2)

    with left:
        if not themes.empty:
            cutoff = pd.Timestamp.now().tz_localize(None) - pd.Timedelta(days=90)
            recent = themes[themes["sermon_date"] >= cutoff]
            if recent.empty:
                recent = themes
            top = (
                recent.groupby("theme")["confidence"]
                .sum()
                .sort_values(ascending=True)
                .tail(10)
            )
            fig = go.Figure(go.Bar(
                x=top.values,
                y=top.index,
                orientation="h",
                marker_color=GREY_DARK,
            ))
            _apply_ibcs(fig, "Top themes (last 90 days)")
            fig.update_layout(
                yaxis=dict(showgrid=False),
                xaxis=dict(title="Weighted count"),
                height=350,
            )
            st.plotly_chart(fig, use_container_width=True)

    with right:
        denoms = churches["denomination"].dropna()
        denoms = denoms[denoms != ""]
        if not denoms.empty:
            counts = denoms.value_counts().sort_values(ascending=True)
            fig = go.Figure(go.Bar(
                x=counts.values,
                y=counts.index,
                orientation="h",
                marker_color=GREY_DARK,
            ))
            _apply_ibcs(fig, "Churches by denomination")
            fig.update_layout(
                yaxis=dict(showgrid=False),
                xaxis=dict(title="Count"),
                height=350,
            )
            st.plotly_chart(fig, use_container_width=True)

    # Top preachers + top series (side by side)
    if not sermons.empty and ("preacher" in sermons.columns or "series_name" in sermons.columns):
        p_col, s_col = st.columns(2)
        with p_col:
            preachers = sermons["preacher"].dropna() if "preacher" in sermons.columns else pd.Series(dtype=str)
            preachers = preachers[preachers.str.strip() != ""]
            if not preachers.empty:
                top = preachers.value_counts().head(15).sort_values(ascending=True)
                fig = go.Figure(go.Bar(
                    x=top.values,
                    y=top.index,
                    orientation="h",
                    marker_color=GREY_DARK,
                ))
                _apply_ibcs(fig, "Top preachers")
                fig.update_layout(
                    yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                    xaxis=dict(title="Sermons"),
                    height=360,
                )
                st.plotly_chart(fig, use_container_width=True)
        with s_col:
            series = sermons["series_name"].dropna() if "series_name" in sermons.columns else pd.Series(dtype=str)
            series = series[series.str.strip() != ""]
            if not series.empty:
                top = series.value_counts().head(15).sort_values(ascending=True)
                fig = go.Figure(go.Bar(
                    x=top.values,
                    y=top.index,
                    orientation="h",
                    marker_color=HIGHLIGHT,
                ))
                _apply_ibcs(fig, "Top sermon series")
                fig.update_layout(
                    yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                    xaxis=dict(title="Sermons"),
                    height=360,
                )
                st.plotly_chart(fig, use_container_width=True)

    # Sermon volume over time
    if not sermons.empty:
        dated = sermons.dropna(subset=["sermon_date"])
        if not dated.empty:
            dated = dated[dated["sermon_date"] >= "2015-01-01"]
            monthly = (
                dated.set_index("sermon_date")
                .resample("MS")
                .size()
                .reset_index(name="count")
            )
            fig = go.Figure(go.Bar(
                x=monthly["sermon_date"],
                y=monthly["count"],
                marker_color=GREY_DARK,
            ))
            _apply_ibcs(fig, "Sermon volume per month (2015 onwards)")
            fig.update_layout(
                xaxis=dict(title=""),
                yaxis=dict(title="Sermons"),
                height=280,
            )
            st.plotly_chart(fig, use_container_width=True)


# ---------------------------------------------------------------------------
# Tab: Bible testament heatmaps (GitHub contribution style)
# ---------------------------------------------------------------------------

def _bible_heatmap(refs: pd.DataFrame, books: list[str], title: str) -> None:
    """Render a GitHub-contribution-style heatmap for a list of Bible books.

    X-axis is chapter number (1..max observed), Y-axis is book in canonical
    order (Genesis / Matthew at the top). A cell's intensity is the number
    of sermon references to that (book, chapter) across all years and
    denominations in the filter. Blank cells beyond a book's chapter count
    stay white (no data).
    """
    if refs.empty:
        st.info("No Bible references to display.")
        return

    filtered = refs[refs["book"].isin(books)].copy()
    if filtered.empty:
        st.info("No references found for these books.")
        return

    # Drop rows without a valid chapter so integer coercion is safe.
    filtered = filtered.dropna(subset=["chapter"])
    if filtered.empty:
        st.info("No chapter-level references.")
        return
    filtered["chapter"] = filtered["chapter"].astype(int)

    # Pivot: book on index (→ Y rows), chapter on columns (→ X).
    pivot = (
        filtered.groupby(["book", "chapter"])
        .size()
        .reset_index(name="count")
        .pivot(index="book", columns="chapter", values="count")
        .fillna(0)
    )

    # Canonical book order on the Y axis; include zero-count rows so the
    # whole canon is visible.
    present_books = [b for b in books if b in pivot.index]
    missing_books = [b for b in books if b not in pivot.index]
    pivot = pivot.reindex(present_books)
    if missing_books:
        for b in missing_books:
            pivot.loc[b] = 0
    pivot = pivot.reindex([b for b in books if b in pivot.index])

    # Contiguous chapter axis from 1..max for a regular grid.
    max_chapter = int(pivot.columns.max()) if len(pivot.columns) else 0
    if max_chapter == 0:
        st.info("No chapter-level references.")
        return
    all_chapters = list(range(1, max_chapter + 1))
    pivot = pivot.reindex(columns=all_chapters, fill_value=0)

    # Reverse row order so Genesis/Matthew lands at the top.
    pivot = pivot.iloc[::-1]

    fig = go.Figure(go.Heatmap(
        z=pivot.values,
        x=[str(c) for c in pivot.columns],
        y=pivot.index.tolist(),
        colorscale=[
            [0.0, GH_GREENS[0]],
            [0.01, GH_GREENS[0]],
            [0.01, GH_GREENS[1]],
            [0.25, GH_GREENS[1]],
            [0.25, GH_GREENS[2]],
            [0.50, GH_GREENS[2]],
            [0.50, GH_GREENS[3]],
            [0.75, GH_GREENS[3]],
            [0.75, GH_GREENS[4]],
            [1.0, GH_GREENS[4]],
        ],
        hovertemplate="%{y} %{x}: %{z} references<extra></extra>",
        showscale=True,
        colorbar=dict(title="Refs", thickness=12, len=0.5),
    ))

    # Chapter axis can reach 150 (Psalms); thin tick density when long.
    if max_chapter <= 30:
        xaxis_dtick = 1
    elif max_chapter <= 60:
        xaxis_dtick = 5
    else:
        xaxis_dtick = 10

    height = max(300, len(books) * 18 + 80)

    fig.update_layout(
        title=dict(text=title, x=0, font=dict(size=14, color=GREY_DARK)),
        font=dict(family="Arial, Helvetica, sans-serif", size=11, color=GREY_DARK),
        plot_bgcolor="white",
        paper_bgcolor="white",
        margin=dict(l=10, r=10, t=36, b=10),
        height=height,
        xaxis=dict(
            side="top",
            tickangle=0,
            dtick=xaxis_dtick,
            tickfont=dict(size=10),
            title=dict(text="Chapter", font=dict(size=11, color=GREY_DARK)),
        ),
        yaxis=dict(
            tickfont=dict(size=10),
            title=None,
        ),
    )
    st.plotly_chart(fig, use_container_width=True)


_PASSAGE_CATEGORIES: tuple[str, ...] = (
    "All",
    "Whole chapter",
    "Single verse",
    "Verse range",
)


def _classify_passage(verse_start, verse_end) -> str:
    """Bucket a Bible reference by its verse-level shape.

    - Whole chapter: no verse_start recorded (the extractor captured book+chapter only).
    - Single verse: start is set and either end is missing or equal to start.
    - Verse range: start and end both set and end > start (e.g. Matthew 18:18-25).
    """
    if verse_start is None or (isinstance(verse_start, float) and pd.isna(verse_start)):
        return "Whole chapter"
    vs = int(verse_start)
    if verse_end is None or (isinstance(verse_end, float) and pd.isna(verse_end)):
        return "Single verse"
    ve = int(verse_end)
    if ve <= vs:
        return "Single verse"
    return "Verse range"


def _annotate_passage_category(refs: pd.DataFrame) -> pd.DataFrame:
    out = refs.copy()
    out["passage_category"] = [
        _classify_passage(vs, ve)
        for vs, ve in zip(out.get("verse_start"), out.get("verse_end"))
    ]
    return out


def _bible_tab() -> None:
    refs = load_bible_refs()
    if refs.empty:
        st.info("No Bible references extracted yet.")
        return

    refs = refs.dropna(subset=["sermon_date"])
    refs = _annotate_passage_category(refs)

    # Filters
    col1, col2 = st.columns([3, 2])
    with col1:
        denoms = sorted(refs["denomination"].dropna().unique().tolist())
        selected = st.multiselect(
            "Filter by denomination", denoms, default=denoms, key="bible_denom"
        )
    with col2:
        category = st.radio(
            "Passage type",
            _PASSAGE_CATEGORIES,
            horizontal=True,
            key="bible_passage_category",
        )

    if selected:
        refs = refs[refs["denomination"].isin(selected)]
    if category != "All":
        refs = refs[refs["passage_category"] == category]

    if refs.empty:
        st.info("No references match these filters.")
        return

    # Summary strip — shows how the corpus splits across passage types so
    # the user can see whether "Whole chapter" dominates before slicing.
    cat_counts = (
        load_bible_refs()
        .pipe(_annotate_passage_category)
        .pipe(lambda df: df[df["denomination"].isin(selected)] if selected else df)
        .groupby("passage_category")
        .size()
        .reindex(_PASSAGE_CATEGORIES[1:], fill_value=0)
    )
    total = int(cat_counts.sum())
    if total:
        cols = st.columns(len(cat_counts))
        for col, (cat_name, count) in zip(cols, cat_counts.items()):
            pct = 100.0 * count / total
            col.metric(cat_name, f"{int(count):,}", f"{pct:.0f}% of corpus")

    suffix = f" ({category})" if category != "All" else ""
    st.markdown("### Old Testament")
    _bible_heatmap(refs, CANONICAL_OT, f"Old Testament references by chapter{suffix}")

    st.markdown("### New Testament")
    _bible_heatmap(refs, CANONICAL_NT, f"New Testament references by chapter{suffix}")

    # Top passages
    st.markdown("### Most-referenced passages")
    top = (
        refs.groupby("reference_text")
        .size()
        .sort_values(ascending=True)
        .tail(20)
        .reset_index(name="count")
    )
    fig = go.Figure(go.Bar(
        x=top["count"],
        y=top["reference_text"],
        orientation="h",
        marker_color=GREY_DARK,
    ))
    _apply_ibcs(fig)
    fig.update_layout(
        yaxis=dict(showgrid=False, tickfont=dict(size=10)),
        xaxis=dict(title="Count"),
        height=500,
    )
    st.plotly_chart(fig, use_container_width=True)

    # -----------------------------------------------------------------
    # Cross-references panel (OpenBible.info, CC-BY 4.0)
    # -----------------------------------------------------------------
    _bible_cross_refs_panel(refs)


def _bible_cross_refs_panel(refs: pd.DataFrame) -> None:
    """Show OpenBible cross-refs for a preached passage, annotated with
    how often the corpus *also* preaches each linked passage. Gated on
    the bible_cross_refs table being populated.
    """
    tier1 = _tier1_tables_present()
    if not tier1.get("bible_cross_refs"):
        return

    st.divider()
    st.markdown("### Cross-references for a preached passage")
    st.caption(
        "OpenBible.info verse-to-verse links for a passage preached in the "
        "corpus. The 'preached' column shows how often your churches also "
        "preach the linked passage, so dark gaps are candidates for "
        "under-preached but heavily referenced passages."
    )

    # Rank preached (book, chapter) pairs by how often they appear so the
    # selectbox front-loads the passages users are most likely to pick.
    top_passages = (
        refs.groupby(["book", "chapter"])
        .size()
        .sort_values(ascending=False)
        .head(40)
        .reset_index(name="corpus_count")
    )
    if top_passages.empty:
        return

    options = [
        f"{row['book']} {int(row['chapter'])} ({int(row['corpus_count'])} refs)"
        for _, row in top_passages.iterrows()
    ]
    lookup = {
        opt: (row["book"], int(row["chapter"]))
        for opt, (_, row) in zip(options, top_passages.iterrows())
    }
    choice = st.selectbox(
        "Passage", options, key="bible_xref_passage",
    )
    book, chapter = lookup[choice]

    xrefs = load_cross_refs_for_chapter(book, chapter, limit=20)
    if xrefs.empty:
        st.info(f"No cross-references found for {book} {chapter}.")
        return

    corpus_counts = load_corpus_chapter_counts()
    corpus_map: dict[tuple[str, int], int] = {}
    if not corpus_counts.empty:
        corpus_map = {
            (r["book"], int(r["chapter"])): int(r["sermon_count"])
            for _, r in corpus_counts.iterrows()
        }

    def _fmt_target(row):
        vs = int(row["to_verse_start"])
        ve = row["to_verse_end"]
        if pd.notna(ve) and int(ve) != vs:
            return f"{row['to_book']} {int(row['to_chapter'])}:{vs}-{int(ve)}"
        return f"{row['to_book']} {int(row['to_chapter'])}:{vs}"

    xrefs = xrefs.copy()
    xrefs["target"] = xrefs.apply(_fmt_target, axis=1)
    xrefs["preached"] = xrefs.apply(
        lambda r: corpus_map.get((r["to_book"], int(r["to_chapter"])), 0),
        axis=1,
    )

    # Two-column layout: bar chart on the left, tabular detail on the right.
    left, right = st.columns([3, 2])
    with left:
        show = xrefs.head(15).iloc[::-1]  # reverse for horizontal bar
        fig = go.Figure()
        fig.add_bar(
            x=show["votes"],
            y=show["target"],
            orientation="h",
            marker_color=GREY_DARK,
            name="votes",
            hovertemplate=(
                "<b>%{y}</b><br>votes: %{x}"
                "<extra></extra>"
            ),
        )
        _apply_ibcs(fig, f"Cross-refs from {book} {chapter} (top 15)")
        fig.update_layout(
            yaxis=dict(showgrid=False, tickfont=dict(size=10)),
            xaxis=dict(title="OpenBible votes"),
            height=max(300, len(show) * 28 + 80),
        )
        st.plotly_chart(fig, use_container_width=True)

    with right:
        st.markdown("**Cross-ref targets**")
        display = xrefs[["target", "votes", "preached"]].rename(
            columns={
                "target": "Linked passage",
                "votes": "OpenBible votes",
                "preached": "Sermons preaching it",
            }
        )
        st.dataframe(display, hide_index=True, use_container_width=True)

    # Call out passages that are heavily cross-referenced but barely
    # preached in the corpus -- these are candidates for exegesis gaps.
    gap = xrefs[xrefs["preached"] == 0].head(10)
    if not gap.empty:
        st.markdown("**Heavily-linked passages not preached in the corpus**")
        st.dataframe(
            gap[["target", "votes"]].rename(
                columns={"target": "Linked passage", "votes": "OpenBible votes"}
            ),
            hide_index=True, use_container_width=True,
        )


# ---------------------------------------------------------------------------
# Tab: Geographic view
# ---------------------------------------------------------------------------

def _geo_tab() -> None:
    churches = load_churches()
    refs = load_bible_refs()
    themes = load_themes()
    alignment = load_church_alignment()

    located = churches.dropna(subset=["lat", "lon"]).copy()
    if located.empty:
        st.warning("No churches have been geocoded yet.")
        return

    # Merge alignment scores so marker colour can reflect demographic fit.
    # Churches without a denomination mapping fall back to neutral grey.
    located = located.merge(
        alignment[["church_id", "alignment_pct"]],
        left_on="id", right_on="church_id", how="left",
    )

    colour_mode = st.radio(
        "Map colouring",
        ["Neutral", "Denominational alignment with postcode"],
        horizontal=True,
        index=0,
        help=(
            "'Denominational alignment' colours each church by the share of its "
            "postcode's stated-religion population that identifies with the "
            "church's denomination. Darker dots mean a more aligned area. "
            "Grey dots indicate no denomination could be inferred."
        ),
    )

    def _row_colour(pct: float | None) -> list[int]:
        if pct is None or pd.isna(pct):
            return [160, 160, 160, 140]
        # 0% white-ish, >=40% deep blue
        t = min(float(pct) / 0.4, 1.0)
        r = int(235 * (1 - t) + 32 * t)
        g = int(240 * (1 - t) + 96 * t)
        b = int(245 * (1 - t) + 160 * t)
        return [r, g, b, 200]

    if colour_mode.startswith("Denominational"):
        located["fill_colour"] = located["alignment_pct"].apply(_row_colour)
        located["alignment_label"] = located["alignment_pct"].apply(
            lambda p: "n/a" if pd.isna(p) else f"{float(p)*100:.1f}%"
        )
        get_fill = "fill_colour"
        tooltip_text = (
            "{name}\n{denomination}\n{city}, {state}\n"
            "Sermons: {sermon_count}\nPostcode alignment: {alignment_label}"
        )
    else:
        get_fill = [48, 112, 176, 180]
        tooltip_text = (
            "{name}\n{denomination}\n{city}, {state}\nSermons: {sermon_count}"
        )

    view = pdk.ViewState(
        latitude=float(located["lat"].mean()),
        longitude=float(located["lon"].mean()),
        zoom=4,
    )
    layer = pdk.Layer(
        "ScatterplotLayer",
        data=located,
        get_position="[lon, lat]",
        get_radius="500 + sermon_count * 100",
        get_fill_color=get_fill,
        pickable=True,
    )
    deck = pdk.Deck(
        initial_view_state=view,
        layers=[layer],
        tooltip={"text": tooltip_text},
    )
    st.pydeck_chart(deck)

    st.divider()

    # State-level small multiples: top Bible books per state
    states = sorted(located["state"].dropna().unique().tolist())
    states = [s for s in states if s]

    if not refs.empty and states:
        st.markdown("### What is preached by state")
        state_refs = refs[refs["state"].isin(states)].copy()

        # Find global max for consistent scale
        state_top = {}
        for s in states:
            sr = state_refs[state_refs["state"] == s]
            if not sr.empty:
                top = sr.groupby("book").size().sort_values(ascending=False).head(10)
                state_top[s] = top
        global_max = max(
            (t.max() for t in state_top.values() if not t.empty), default=1
        )

        cols = st.columns(min(len(states), 3))
        for i, s in enumerate(states):
            if s not in state_top:
                continue
            with cols[i % len(cols)]:
                top = state_top[s].sort_values(ascending=True)
                fig = go.Figure(go.Bar(
                    x=top.values,
                    y=top.index,
                    orientation="h",
                    marker_color=GREY_DARK,
                ))
                _apply_ibcs(fig, f"{s} -- top Bible books")
                fig.update_layout(
                    xaxis=dict(range=[0, global_max * 1.05], title=""),
                    yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                    height=320,
                )
                st.plotly_chart(fig, use_container_width=True)

    st.divider()

    # State-level theme comparison
    if not themes.empty and states:
        st.markdown("### Dominant themes by state")
        state_themes = themes[themes["state"].isin(states)].copy()

        theme_top = {}
        for s in states:
            st_data = state_themes[state_themes["state"] == s]
            if not st_data.empty:
                top = st_data.groupby("theme").size().sort_values(ascending=False).head(8)
                theme_top[s] = top
        theme_global_max = max(
            (t.max() for t in theme_top.values() if not t.empty), default=1
        )

        cols = st.columns(min(len(states), 3))
        for i, s in enumerate(states):
            if s not in theme_top:
                continue
            with cols[i % len(cols)]:
                top = theme_top[s].sort_values(ascending=True)
                fig = go.Figure(go.Bar(
                    x=top.values,
                    y=top.index,
                    orientation="h",
                    marker_color=HIGHLIGHT,
                ))
                _apply_ibcs(fig, f"{s} -- top themes")
                fig.update_layout(
                    xaxis=dict(range=[0, theme_global_max * 1.05], title=""),
                    yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                    height=300,
                )
                st.plotly_chart(fig, use_container_width=True)

    # Per-church detail table
    st.divider()
    st.markdown("### Church detail")
    st.dataframe(
        located[
            ["name", "denomination", "city", "state", "sermon_count"]
        ].sort_values("sermon_count", ascending=False),
        use_container_width=True,
        hide_index=True,
    )


# ---------------------------------------------------------------------------
# Tab: Demographics — ABS Census religion + language profile for each
# church's postcode, and denomination-vs-surrounding-population alignment.
# ---------------------------------------------------------------------------

def _demographics_tab() -> None:
    churches = load_churches()
    denom = load_church_denominations()
    alignment = load_church_alignment()

    # Restrict the church picker to those with a postcode loaded in abs_religion.
    located = churches.dropna(subset=["postcode"]).copy()
    located = located[located["postcode"].astype(str).str.strip() != ""]
    if located.empty:
        st.warning(
            "No churches have a postcode populated yet. "
            "Run `church-data import-registry --source acnc` to backfill."
        )
        return

    st.markdown(
        "Each church is joined to the ABS 2021 Census profile of its postcode. "
        "**Alignment** is the share of the postcode's *stated-religion* "
        "population whose affiliation matches the church's denomination — "
        "a rough proxy for whether the church is in a demographically aligned "
        "area. Non-Christian church types (mosques, temples, synagogues) are "
        "scored against their matching ABS religion."
    )

    col_pick, col_info = st.columns([2, 3])
    with col_pick:
        st.markdown("#### Pick a church")
        state_options = ["All"] + sorted(
            [s for s in located["state"].dropna().unique() if s]
        )
        state_pick = st.selectbox("State", state_options, key="demo_state")
        pool = located if state_pick == "All" else located[located["state"] == state_pick]

        denom_options = ["All"] + sorted(
            [d for d in pool["denomination"].dropna().unique() if d]
        )
        denom_pick = st.selectbox("Denomination", denom_options, key="demo_denom")
        if denom_pick != "All":
            pool = pool[pool["denomination"] == denom_pick]

        if pool.empty:
            st.info("No churches match these filters.")
            return

        church_options = (
            pool[["id", "name", "postcode", "state"]]
            .sort_values("name")
            .assign(
                label=lambda df: df["name"].astype(str) + "  (" +
                                 df["postcode"].astype(str) + " " +
                                 df["state"].fillna("").astype(str) + ")"
            )
        )
        picked_label = st.selectbox(
            "Church", church_options["label"].tolist(), key="demo_church",
        )
        picked_row = church_options[church_options["label"] == picked_label].iloc[0]
        picked_id = int(picked_row["id"])
        picked_postcode = str(picked_row["postcode"]).strip()

    with col_info:
        row = pool[pool["id"] == picked_id].iloc[0]
        # Fall back to inferred denomination from the view when the raw
        # column is null — otherwise the dashboard shows `nan` for the
        # majority of ACNC-imported churches.
        own_align = alignment[alignment["church_id"] == picked_id]
        own_denom = denom[denom["church_id"] == picked_id]
        display_denom = (
            row["denomination"] if pd.notna(row.get("denomination"))
            else (own_denom.iloc[0]["denomination"] if not own_denom.empty else None)
        )

        st.markdown(f"#### {row['name']}")
        meta = []
        if display_denom:
            meta.append(f"**{display_denom}**")
        if pd.notna(row.get("city")) and str(row.get("city")).strip():
            meta.append(str(row["city"]))
        if pd.notna(row.get("state")) and str(row.get("state")).strip():
            meta.append(str(row["state"]))
        meta.append(f"postcode {picked_postcode}")
        st.markdown(" — ".join(meta))
        if pd.notna(row.get("website")) and row.get("website"):
            st.markdown(f"[{row['website']}]({row['website']})")
        if not own_align.empty:
            a = own_align.iloc[0]
            d = own_denom.iloc[0] if not own_denom.empty else None
            pct = float(a["alignment_pct"] or 0) * 100
            matching = int(a["persons_matching"] or 0)
            stated = int(a["persons_with_stated_religion"] or 0)
            m1, m2 = st.columns(2)
            denom_name = str(a["denomination"])
            with m1:
                st.metric(f"{denom_name} share of postcode", f"{pct:.1f}%")
            with m2:
                st.metric(
                    f"{denom_name} adherents in postcode",
                    f"{matching:,} / {stated:,}",
                )
            if d is not None and d["inference_source"] != d["denomination"]:
                st.caption(
                    f"Denomination inferred from ACNC 2023 AIS "
                    f"classification: *{d['inference_source']}*."
                )

    st.divider()

    # --- Religion bar chart -------------------------------------------------
    pc_religion = load_postcode_religion(picked_postcode)
    pc_language = load_postcode_language(picked_postcode)

    # Secular / English-only share KPIs — "No Religion" and "English only"
    # dominate their respective bar charts, so we pull them out as single
    # numbers and let the bar charts focus on the affiliated / non-English
    # mix, where the interesting signal is.
    kpi_sec, kpi_eng = st.columns(2)

    def _skip_religion_total_rows(df: pd.DataFrame) -> pd.DataFrame:
        skip = {"christianity_tot", "other_religions_tot",
                "sb_osb_nra_tot", "tot", "religious_affiliation_ns"}
        return df[~df["religion"].isin(skip)]

    with kpi_sec:
        if not pc_religion.empty:
            no_rel = pc_religion.loc[
                pc_religion["religion"] == "sb_osb_nra_nr", "persons"
            ]
            all_rel = _skip_religion_total_rows(pc_religion)["persons"].sum()
            if not no_rel.empty and all_rel > 0:
                pct = float(no_rel.iloc[0]) / all_rel * 100
                st.metric(
                    "Secular share of postcode",
                    f"{pct:.1f}%",
                    help="Persons identifying as 'No religion' as a share of "
                         "all Census respondents in the postcode (including "
                         "those who didn't state).",
                )
    with kpi_eng:
        if not pc_language.empty:
            eng = pc_language.loc[
                pc_language["language"] == "pseo", "persons"
            ]
            all_lang = pc_language["persons"].sum()
            if not eng.empty and all_lang > 0:
                pct = float(eng.iloc[0]) / all_lang * 100
                st.metric(
                    "English-only share of postcode",
                    f"{pct:.1f}%",
                    help="Persons who speak only English at home, as a share "
                         "of all Census respondents in the postcode.",
                )

    r_col, l_col = st.columns(2)

    with r_col:
        st.markdown("#### Religious affiliations at this postcode")
        if pc_religion.empty:
            st.info("No ABS religion data for this postcode.")
        else:
            # Drop the dominant 'No religion' and grand totals so the bar
            # chart shows the actual mix of affiliated persons.
            skip = {"christianity_tot", "other_religions_tot",
                    "sb_osb_nra_tot", "tot", "sb_osb_nra_nr",
                    "sb_osb_nra_sb", "sb_osb_nra_osb",
                    "religious_affiliation_ns"}
            r = pc_religion[~pc_religion["religion"].isin(skip)].copy()
            r["label"] = r["religion"].map(_religion_label)
            own_religion_code = (
                own_denom.iloc[0]["religion_code"] if not own_denom.empty else None
            )
            r["colour"] = r["religion"].apply(
                lambda x: HIGHLIGHT if x == own_religion_code else GREY_DARK
            )
            top = r.nlargest(12, "persons").sort_values("persons", ascending=True)
            fig = go.Figure(go.Bar(
                x=top["persons"],
                y=top["label"],
                orientation="h",
                marker_color=top["colour"],
            ))
            _apply_ibcs(fig, f"Postcode {picked_postcode} — affiliated persons")
            fig.update_layout(
                height=480,
                xaxis=dict(title="persons"),
                yaxis=dict(showgrid=False),
            )
            st.plotly_chart(fig, use_container_width=True)

    with l_col:
        st.markdown("#### Non-English languages spoken at home")
        if pc_language.empty:
            st.info("No ABS language data for this postcode.")
        else:
            # Drop English-only and totals so the bar chart shows the
            # distribution of community languages.
            skip_lang = {"pol_tot", "p_tot", "pseo"}
            l = pc_language[~pc_language["language"].isin(skip_lang)].copy()
            l["label"] = l["language"].map(_language_label)
            top = l.nlargest(12, "persons").sort_values("persons", ascending=True)
            fig = go.Figure(go.Bar(
                x=top["persons"],
                y=top["label"],
                orientation="h",
                marker_color=GREY_DARK,
            ))
            _apply_ibcs(
                fig, f"Postcode {picked_postcode} — non-English languages",
            )
            fig.update_layout(
                height=480,
                xaxis=dict(title="persons"),
                yaxis=dict(showgrid=False),
            )
            st.plotly_chart(fig, use_container_width=True)

    # --- Aggregate: denominational footprint --------------------------------
    st.divider()
    st.markdown("### Denominational footprint across all feed-producing churches")
    st.caption(
        "Average alignment score and top-aligned postcode per denomination. "
        "Aggregates cover every Australian church with a postcode and a "
        "denomination that could be inferred from the AIS classification or "
        "the seed data."
    )
    all_aligned = alignment.merge(
        located[["id", "name", "postcode", "state"]],
        left_on="church_id", right_on="id", how="inner",
    )
    if all_aligned.empty:
        st.info("No aligned churches in the current dataset.")
    else:
        summary = (
            all_aligned.groupby("denomination")
            .agg(
                n_churches=("church_id", "count"),
                avg_alignment=("alignment_pct", "mean"),
                max_alignment=("alignment_pct", "max"),
            )
            .reset_index()
            .sort_values("n_churches", ascending=False)
        )
        summary["avg_alignment"] = (summary["avg_alignment"] * 100).round(1)
        summary["max_alignment"] = (summary["max_alignment"] * 100).round(1)
        summary = summary.rename(columns={
            "denomination": "Denomination",
            "n_churches": "Churches",
            "avg_alignment": "Avg alignment %",
            "max_alignment": "Max alignment %",
        })
        st.dataframe(summary, use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# Tab: Bible drill-through (book -> chapter -> verse)
# ---------------------------------------------------------------------------

def _drillthrough_tab() -> None:
    refs = load_bible_refs_with_sermons()
    if refs.empty:
        st.info("No Bible references extracted yet.")
        return

    refs = refs.dropna(subset=["sermon_date"])

    # --- Level 1: Book selection ---
    book_counts = refs.groupby("book").size().sort_values(ascending=False)
    book_options = [f"{b} ({c:,})" for b, c in book_counts.items()]
    book_lookup = dict(zip(book_options, book_counts.index))

    selected_label = st.selectbox("Select a book", book_options, key="drill_book")
    selected_book = book_lookup[selected_label]

    book_refs = refs[refs["book"] == selected_book].copy()
    total_refs = len(book_refs)
    n_churches = book_refs["church_name"].nunique()
    n_sermons = book_refs["sermon_id"].nunique()

    col1, col2, col3 = st.columns(3)
    col1.metric("References", f"{total_refs:,}")
    col2.metric("Sermons citing this book", f"{n_sermons:,}")
    col3.metric("Churches", f"{n_churches:,}")

    st.divider()

    # --- Chapter distribution ---
    chapter_counts = (
        book_refs.groupby("chapter").size().reset_index(name="count").sort_values("chapter")
    )

    left, right = st.columns([3, 2])

    with left:
        st.markdown(f"### {selected_book} -- references per chapter")
        fig = go.Figure(go.Bar(
            x=chapter_counts["chapter"],
            y=chapter_counts["count"],
            marker_color=GREY_DARK,
            hovertemplate="Chapter %{x}<br>%{y} references<extra></extra>",
        ))
        _apply_ibcs(fig)
        fig.update_layout(
            xaxis=dict(title="Chapter", dtick=1 if len(chapter_counts) <= 40 else 5),
            yaxis=dict(title="References"),
            height=350,
        )
        st.plotly_chart(fig, use_container_width=True)

    with right:
        st.markdown(f"### {selected_book} -- by denomination")
        denom_counts = (
            book_refs.groupby("denomination")
            .size()
            .sort_values(ascending=True)
        )
        fig = go.Figure(go.Bar(
            x=denom_counts.values,
            y=denom_counts.index,
            orientation="h",
            marker_color=GREY_DARK,
        ))
        _apply_ibcs(fig)
        fig.update_layout(
            yaxis=dict(showgrid=False),
            xaxis=dict(title="References"),
            height=350,
        )
        st.plotly_chart(fig, use_container_width=True)

    # Over-time trend for this book
    book_dated = book_refs[book_refs["sermon_date"] >= "2015-01-01"].copy()
    if not book_dated.empty:
        book_dated["year"] = book_dated["sermon_date"].dt.year
        yearly = book_dated.groupby("year").size().reset_index(name="count")
        fig = go.Figure(go.Bar(
            x=yearly["year"],
            y=yearly["count"],
            marker_color=GREY_LIGHT,
        ))
        _apply_ibcs(fig, f"{selected_book} references per year")
        fig.update_layout(
            xaxis=dict(title="", dtick=1),
            yaxis=dict(title="Count"),
            height=220,
        )
        st.plotly_chart(fig, use_container_width=True)

    st.divider()

    # --- Level 2: Chapter selection ---
    chapters_available = sorted(book_refs["chapter"].unique())
    selected_chapter = st.selectbox(
        f"Drill into a chapter of {selected_book}",
        chapters_available,
        key="drill_chapter",
    )

    chap_refs = book_refs[book_refs["chapter"] == selected_chapter].copy()
    st.markdown(f"### {selected_book} {selected_chapter}")

    chap_col1, chap_col2 = st.columns(2)
    chap_col1.metric("References in this chapter", f"{len(chap_refs):,}")
    chap_col2.metric("Distinct sermons", f"{chap_refs['sermon_id'].nunique():,}")

    # --- Verse-level breakdown ---
    def _verse_label(row):
        if pd.isna(row["verse_start"]) or row["verse_start"] is None:
            return "whole chapter"
        vs = int(row["verse_start"])
        ve = row["verse_end"]
        if pd.notna(ve) and int(ve) != vs:
            return f"v{vs}-{int(ve)}"
        return f"v{vs}"

    chap_refs["verse_label"] = chap_refs.apply(_verse_label, axis=1)

    verse_counts = (
        chap_refs.groupby("verse_label")
        .size()
        .sort_values(ascending=True)
    )

    if len(verse_counts) > 1:
        fig = go.Figure(go.Bar(
            x=verse_counts.values,
            y=verse_counts.index,
            orientation="h",
            marker_color=GREY_DARK,
        ))
        _apply_ibcs(fig, f"{selected_book} {selected_chapter} -- verse ranges referenced")
        fig.update_layout(
            yaxis=dict(showgrid=False, tickfont=dict(size=10)),
            xaxis=dict(title="References"),
            height=max(200, len(verse_counts) * 22 + 80),
        )
        st.plotly_chart(fig, use_container_width=True)

    # Denomination breakdown for this chapter
    chap_denoms = chap_refs.groupby("denomination").size().sort_values(ascending=True)
    if len(chap_denoms) > 1:
        fig = go.Figure(go.Bar(
            x=chap_denoms.values,
            y=chap_denoms.index,
            orientation="h",
            marker_color=HIGHLIGHT,
        ))
        _apply_ibcs(fig, f"{selected_book} {selected_chapter} -- by denomination")
        fig.update_layout(
            yaxis=dict(showgrid=False),
            xaxis=dict(title="References"),
            height=max(180, len(chap_denoms) * 30 + 60),
        )
        st.plotly_chart(fig, use_container_width=True)

    st.divider()

    # --- Level 3: Sermon list ---
    st.markdown(f"### Sermons referencing {selected_book} {selected_chapter}")

    sermon_list = (
        chap_refs[["sermon_date", "church_name", "denomination", "title",
                    "preacher", "series_name", "episode_number",
                    "author", "reference_text", "audio_url", "source_link"]]
        .drop_duplicates(subset=["title", "church_name", "sermon_date"])
        .sort_values("sermon_date", ascending=False)
    )
    st.caption(f"{len(sermon_list):,} sermons")
    st.dataframe(sermon_list, use_container_width=True, hide_index=True)

    # --- Level 4: Cross-references + ISBE context for the chapter ---
    _drillthrough_enrichment(selected_book, selected_chapter)


def _drillthrough_enrichment(book: str, chapter: int) -> None:
    """Two-column enrichment panel under the sermon list: top cross-refs
    from this chapter (OpenBible) and ISBE encyclopedia articles that
    cite this chapter. Both panels gate on their table being populated.
    """
    tier1 = _tier1_tables_present()
    have_xref = tier1.get("bible_cross_refs", False)
    have_isbe = tier1.get("isbe_entries", False)
    if not (have_xref or have_isbe):
        return

    st.divider()
    left, right = st.columns(2)

    with left:
        st.markdown(f"### Cross-referenced passages from {book} {chapter}")
        if not have_xref:
            st.info(
                "bible_cross_refs is empty. Run `church-data load-cross-refs` "
                "to populate."
            )
        else:
            corpus_counts = load_corpus_chapter_counts()
            corpus_map: dict[tuple[str, int], int] = (
                {
                    (r["book"], int(r["chapter"])): int(r["sermon_count"])
                    for _, r in corpus_counts.iterrows()
                }
                if not corpus_counts.empty else {}
            )
            xrefs = load_cross_refs_for_chapter(book, int(chapter), limit=15)
            if xrefs.empty:
                st.info(f"No OpenBible cross-references for {book} {chapter}.")
            else:
                def _fmt(row):
                    vs = int(row["to_verse_start"])
                    ve = row["to_verse_end"]
                    if pd.notna(ve) and int(ve) != vs:
                        return (
                            f"{row['to_book']} "
                            f"{int(row['to_chapter'])}:{vs}-{int(ve)}"
                        )
                    return f"{row['to_book']} {int(row['to_chapter'])}:{vs}"

                xrefs = xrefs.copy()
                xrefs["Linked passage"] = xrefs.apply(_fmt, axis=1)
                xrefs["Preached"] = xrefs.apply(
                    lambda r: corpus_map.get(
                        (r["to_book"], int(r["to_chapter"])), 0
                    ),
                    axis=1,
                )
                st.caption(
                    "OpenBible.info votes (CC-BY 4.0). 'Preached' counts sermons "
                    "in the corpus that cite the linked chapter."
                )
                st.dataframe(
                    xrefs[["Linked passage", "votes", "Preached"]].rename(
                        columns={"votes": "OpenBible votes"}
                    ),
                    hide_index=True, use_container_width=True,
                )

    with right:
        st.markdown(f"### ISBE articles citing {book} {chapter}")
        if not have_isbe:
            st.info(
                "isbe_entries is empty. Run `church-data load-isbe` "
                "to populate."
            )
        else:
            articles = load_isbe_articles_for_chapter(book, int(chapter), limit=12)
            if articles.empty:
                st.info(f"No ISBE articles cite {book} {chapter}.")
            else:
                st.caption(
                    "ISBE 1915 (public domain). 'Citations' counts how many "
                    "times the article references this chapter."
                )
                st.dataframe(
                    articles[["headword", "citations"]].rename(
                        columns={"headword": "Article", "citations": "Citations"}
                    ),
                    hide_index=True, use_container_width=True,
                )
                slug_choice = st.selectbox(
                    "Show full article",
                    [""] + articles["slug"].tolist(),
                    format_func=lambda s: (
                        "(select an article)" if not s
                        else articles.loc[articles["slug"] == s, "headword"].iloc[0]
                    ),
                    key=f"drill_isbe_article_{book}_{chapter}",
                )
                if slug_choice:
                    entry = load_isbe_entry(slug_choice)
                    if not entry.empty:
                        st.markdown(f"**{entry.iloc[0]['headword']}**")
                        body = entry.iloc[0]["body"] or ""
                        if len(body) > 3000:
                            body = body[:3000] + "..."
                        st.write(body)


# ---------------------------------------------------------------------------
# Tab: Denomination comparison (small multiples)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Tab: Trends — religious charity AIS data 2013-2023
# ---------------------------------------------------------------------------

_CHARITY_SIZE_ORDER = ["Small", "Medium", "Large", "Extra Large"]


def _normalise_charity_size(val: object) -> str | None:
    """AIS charity_size drifts across years: 'Small' vs 'SMALL', plus the
    new 'Extra Large' tier introduced from 2022. Collapse to a canonical
    title-case label so cross-year pivots line up.
    """
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip().lower()
    if not s:
        return None
    if "extra" in s and "large" in s:
        return "Extra Large"
    for tier in ("Small", "Medium", "Large"):
        if s == tier.lower():
            return tier
    return None


def _trends_tab() -> None:
    ais = load_ais_trends()
    if ais.empty:
        st.info(
            "No AIS data loaded. Run the fetch + import scripts in `data/acnc/` "
            "to populate `acnc_ais` (see `scripts/fetch_acnc_ais.py`)."
        )
        return

    # --- Slicers ---
    denoms = sorted(d for d in ais["denomination"].dropna().unique() if d)
    states = sorted(s for s in ais["state"].dropna().unique() if s)

    c1, c2 = st.columns([3, 2])
    with c1:
        sel_denoms = st.multiselect(
            "Denominations", denoms, default=[], key="trends_denoms",
            placeholder="All denominations",
        )
    with c2:
        sel_states = st.multiselect(
            "States", states, default=[], key="trends_states",
            placeholder="All states",
        )

    df = ais.copy()
    if sel_denoms:
        df = df[df["denomination"].isin(sel_denoms)]
    if sel_states:
        df = df[df["state"].isin(sel_states)]

    if df.empty:
        st.warning("No rows match the current slicer selection.")
        return

    st.caption(
        f"Source: ACNC Annual Information Statements 2013-2023 via data.gov.au "
        f"(CC-BY 3.0 AU). {df['abn'].nunique():,} religious charities, "
        f"{len(df):,} charity-year rows after filters."
    )

    # --- KPI band: latest year vs prior year ---
    latest = int(df["ais_year"].max())
    prev = latest - 1
    cur = df[df["ais_year"] == latest]
    pri = df[df["ais_year"] == prev]

    def _delta(now: float, before: float) -> str:
        if not before or pd.isna(before):
            return ""
        pct = (now - before) / before * 100
        return f"{pct:+.1f}%"

    k1, k2, k3, k4 = st.columns(4)
    k1.metric(f"Religious charities ({latest})", f"{cur['abn'].nunique():,}",
              _delta(cur["abn"].nunique(), pri["abn"].nunique()))
    k2.metric(
        f"Gross income ({latest})",
        f"${cur['total_gross_income'].sum() / 1e9:,.2f}B",
        _delta(cur["total_gross_income"].sum(), pri["total_gross_income"].sum()),
    )
    k3.metric(
        f"Volunteers ({latest})",
        f"{int(cur['staff_volunteers'].fillna(0).sum()):,}",
        _delta(cur["staff_volunteers"].fillna(0).sum(),
               pri["staff_volunteers"].fillna(0).sum()),
    )
    paid_now = (cur[["staff_full_time", "staff_part_time", "staff_casual"]]
                .fillna(0).sum().sum())
    paid_prv = (pri[["staff_full_time", "staff_part_time", "staff_casual"]]
                .fillna(0).sum().sum())
    k4.metric(f"Paid staff ({latest})", f"{int(paid_now):,}",
              _delta(paid_now, paid_prv))

    st.divider()

    # --- Chart 1: Registered religious charities per year ---
    by_year = (
        df.groupby("ais_year")["abn"].nunique().reset_index(name="charities")
    )
    fig = go.Figure(go.Scatter(
        x=by_year["ais_year"], y=by_year["charities"],
        mode="lines+markers", line=dict(color=GREY_DARK, width=2),
        marker=dict(size=7, color=GREY_DARK),
    ))
    _apply_ibcs(fig, "Religious charities lodging an AIS each year")
    fig.update_layout(
        xaxis=dict(dtick=1, title=""),
        yaxis=dict(title="Charities", rangemode="tozero"),
        height=320,
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption(
        "Each charity lodges one AIS per reporting year. Growth reflects "
        "new ACNC registrations by religious charities (offset by occasional "
        "revocations)."
    )

    # --- Chart 2: Total gross income (2014+; 2013 has no financials) ---
    fin = df[df["ais_year"] >= 2014].copy()
    inc_year = (
        fin.groupby("ais_year")["total_gross_income"].sum().reset_index()
    )
    inc_year["income_b"] = inc_year["total_gross_income"] / 1e9
    fig = go.Figure(go.Scatter(
        x=inc_year["ais_year"], y=inc_year["income_b"],
        mode="lines+markers", line=dict(color=HIGHLIGHT, width=2),
        marker=dict(size=7, color=HIGHLIGHT),
        hovertemplate="%{x}: $%{y:.2f}B<extra></extra>",
    ))
    _apply_ibcs(fig, "Total gross income of religious charities (AUD)")
    fig.update_layout(
        xaxis=dict(dtick=1, title=""),
        yaxis=dict(title="AUD billions", rangemode="tozero"),
        height=320,
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption(
        "2013 excluded — financial reporting was phased in by the ACNC from "
        "FY2014 onwards, so 2013 AIS rows carry no revenue/expense data."
    )

    # --- Chart 3: Income composition (stacked area) ---
    comp = (
        fin.groupby("ais_year")[[
            "donations_and_bequests", "government_grants", "total_gross_income",
        ]].sum().reset_index()
    )
    comp["other"] = (
        comp["total_gross_income"]
        - comp["donations_and_bequests"].fillna(0)
        - comp["government_grants"].fillna(0)
    ).clip(lower=0)
    fig = go.Figure()
    for label, col, color in [
        ("Donations & bequests", "donations_and_bequests", HIGHLIGHT),
        ("Government grants", "government_grants", GREY_DARK),
        ("Other revenue", "other", GREY_LIGHT),
    ]:
        fig.add_trace(go.Scatter(
            x=comp["ais_year"], y=comp[col] / 1e9,
            stackgroup="one", mode="lines",
            line=dict(width=0.5, color=color),
            fillcolor=color, name=label,
            hovertemplate=f"{label}<br>%{{x}}: $%{{y:.2f}}B<extra></extra>",
        ))
    _apply_ibcs(fig, "Income composition by source")
    fig.update_layout(
        xaxis=dict(dtick=1, title=""),
        yaxis=dict(title="AUD billions", rangemode="tozero"),
        height=360,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption(
        "Watch the government grants band for the COVID-era JobKeeper spike "
        "in 2021. Other revenue = total gross income - donations - grants."
    )

    # --- Chart 4: Charity size mix (100% stacked bar) ---
    sized = df.copy()
    sized["size_norm"] = sized["charity_size"].map(_normalise_charity_size)
    sized = sized.dropna(subset=["size_norm"])
    size_year = (
        sized.groupby(["ais_year", "size_norm"])["abn"]
        .nunique()
        .reset_index(name="charities")
    )
    pivot = (
        size_year.pivot(index="ais_year", columns="size_norm", values="charities")
        .fillna(0)
    )
    for col in _CHARITY_SIZE_ORDER:
        if col not in pivot.columns:
            pivot[col] = 0
    pivot = pivot[_CHARITY_SIZE_ORDER]
    totals = pivot.sum(axis=1)
    pct = pivot.div(totals, axis=0) * 100

    size_colours = {
        "Small": GREY_LIGHT,
        "Medium": GREY_MID,
        "Large": GREY_DARK,
        "Extra Large": HIGHLIGHT,
    }
    fig = go.Figure()
    for tier in _CHARITY_SIZE_ORDER:
        fig.add_trace(go.Bar(
            x=pct.index, y=pct[tier], name=tier,
            marker_color=size_colours[tier],
            hovertemplate=f"{tier}<br>%{{x}}: %{{y:.1f}}%<extra></extra>",
        ))
    _apply_ibcs(fig, "Charity size distribution (share of charities)")
    fig.update_layout(
        barmode="stack",
        xaxis=dict(dtick=1, title=""),
        yaxis=dict(title="% of charities", range=[0, 100]),
        height=340,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption(
        "Size bands follow the ACNC thresholds by annual revenue "
        "(Small <$500k, Medium $500k-$3m, Large $3m-$100m, Extra Large "
        "$100m+ from 2022). 'Extra Large' didn't exist before FY2022."
    )

    # --- Chart 5: Workforce over time ---
    wf = (
        df.groupby("ais_year")[[
            "staff_full_time", "staff_part_time",
            "staff_casual", "staff_volunteers",
        ]].sum().reset_index()
    )
    wf_left, wf_right = st.columns(2)
    with wf_left:
        fig = go.Figure()
        for label, col, color in [
            ("Full-time", "staff_full_time", GREY_DARK),
            ("Part-time", "staff_part_time", GREY_MID),
            ("Casual", "staff_casual", GREY_LIGHT),
        ]:
            fig.add_trace(go.Bar(
                x=wf["ais_year"], y=wf[col], name=label, marker_color=color,
            ))
        _apply_ibcs(fig, "Paid staff")
        fig.update_layout(
            barmode="stack",
            xaxis=dict(dtick=1, title=""),
            yaxis=dict(title="People", rangemode="tozero"),
            height=320,
            legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
        )
        st.plotly_chart(fig, use_container_width=True)
    with wf_right:
        fig = go.Figure(go.Bar(
            x=wf["ais_year"], y=wf["staff_volunteers"],
            marker_color=HIGHLIGHT,
            hovertemplate="%{x}: %{y:,.0f} volunteers<extra></extra>",
        ))
        _apply_ibcs(fig, "Volunteers")
        fig.update_layout(
            xaxis=dict(dtick=1, title=""),
            yaxis=dict(title="People", rangemode="tozero"),
            height=320,
        )
        st.plotly_chart(fig, use_container_width=True)
    st.caption(
        "Volunteers are plotted separately because they outnumber paid "
        "staff by ~5-10x; a combined chart would squash the paid-staff "
        "bands into invisibility."
    )

    # --- Chart 6: Top denominations — income trajectory small-multiples ---
    if not sel_denoms:
        top_denoms = (
            df[df["ais_year"] == latest]
            .groupby("denomination")["total_gross_income"].sum()
            .sort_values(ascending=False).head(6).index.tolist()
        )
    else:
        top_denoms = sel_denoms[:6]

    if top_denoms:
        st.divider()
        st.markdown("### Income trajectory by denomination")
        rows = [top_denoms[i:i + 3] for i in range(0, len(top_denoms), 3)]
        ylim = (
            df[(df["ais_year"] >= 2014) & (df["denomination"].isin(top_denoms))]
            .groupby(["ais_year", "denomination"])["total_gross_income"].sum()
            .max() / 1e9
        ) if top_denoms else 0
        for row in rows:
            cols = st.columns(len(row))
            for col, d in zip(cols, row):
                with col:
                    sub = (
                        df[(df["denomination"] == d) & (df["ais_year"] >= 2014)]
                        .groupby("ais_year")["total_gross_income"].sum()
                        / 1e9
                    )
                    fig = go.Figure(go.Scatter(
                        x=sub.index, y=sub.values,
                        mode="lines+markers",
                        line=dict(color=HIGHLIGHT, width=2),
                        marker=dict(size=5, color=HIGHLIGHT),
                    ))
                    _apply_ibcs(fig, d)
                    fig.update_layout(
                        xaxis=dict(dtick=2, title=""),
                        yaxis=dict(
                            title="AUD billions",
                            range=[0, ylim * 1.05] if ylim else None,
                            rangemode="tozero",
                        ),
                        height=220,
                    )
                    st.plotly_chart(fig, use_container_width=True)


# ---------------------------------------------------------------------------
# Tab: Denominations
# ---------------------------------------------------------------------------

def _denomination_tab() -> None:
    refs = load_bible_refs()
    themes = load_themes()
    churches = load_churches()

    if refs.empty:
        st.info("No Bible references extracted yet.")
        return

    denoms = sorted(
        churches["denomination"].dropna().unique().tolist()
    )
    denoms = [d for d in denoms if d]

    if not denoms:
        st.info("No denomination data available.")
        return

    # ----- Bible books by denomination (small multiples) -----
    st.markdown("### Bible book focus by denomination")

    denom_books = {}
    for d in denoms:
        dr = refs[refs["denomination"] == d]
        if not dr.empty:
            top = dr.groupby("book").size().sort_values(ascending=False).head(10)
            denom_books[d] = top

    if denom_books:
        global_max = max(t.max() for t in denom_books.values())

        # Layout in rows of 3
        denom_list = list(denom_books.keys())
        for row_start in range(0, len(denom_list), 3):
            row_denoms = denom_list[row_start:row_start + 3]
            cols = st.columns(len(row_denoms))
            for col, d in zip(cols, row_denoms):
                with col:
                    top = denom_books[d].sort_values(ascending=True)
                    # Count churches in this denomination
                    n_churches = len(churches[churches["denomination"] == d])
                    fig = go.Figure(go.Bar(
                        x=top.values,
                        y=top.index,
                        orientation="h",
                        marker_color=GREY_DARK,
                    ))
                    _apply_ibcs(fig, f"{d} ({n_churches} churches)")
                    fig.update_layout(
                        xaxis=dict(
                            range=[0, global_max * 1.05],
                            title="",
                        ),
                        yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                        height=340,
                    )
                    st.plotly_chart(fig, use_container_width=True)

    # ----- Themes by denomination (small multiples) -----
    if not themes.empty:
        st.divider()
        st.markdown("### Theme focus by denomination")

        denom_themes = {}
        for d in denoms:
            dt = themes[themes["denomination"] == d]
            if not dt.empty:
                top = dt.groupby("theme").size().sort_values(ascending=False).head(8)
                denom_themes[d] = top

        if denom_themes:
            theme_max = max(t.max() for t in denom_themes.values())
            denom_list = list(denom_themes.keys())

            for row_start in range(0, len(denom_list), 3):
                row_denoms = denom_list[row_start:row_start + 3]
                cols = st.columns(len(row_denoms))
                for col, d in zip(cols, row_denoms):
                    with col:
                        top = denom_themes[d].sort_values(ascending=True)
                        fig = go.Figure(go.Bar(
                            x=top.values,
                            y=top.index,
                            orientation="h",
                            marker_color=HIGHLIGHT,
                        ))
                        _apply_ibcs(fig, f"{d}")
                        fig.update_layout(
                            xaxis=dict(
                                range=[0, theme_max * 1.05],
                                title="",
                            ),
                            yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                            height=300,
                        )
                        st.plotly_chart(fig, use_container_width=True)

    # ----- Cross-denomination heatmap -----
    st.divider()
    st.markdown("### Bible book emphasis across denominations")

    top_books = (
        refs.groupby("book").size().sort_values(ascending=False).head(15).index.tolist()
    )
    cross = refs[refs["book"].isin(top_books)].copy()
    cross = cross[cross["denomination"].isin(denoms)]
    pivot = (
        cross.groupby(["denomination", "book"])
        .size()
        .reset_index(name="count")
        .pivot(index="denomination", columns="book", values="count")
        .fillna(0)
    )
    # Normalise per denomination (percentage of that denomination's total refs)
    row_sums = pivot.sum(axis=1)
    pivot_pct = pivot.div(row_sums, axis=0) * 100

    # Reorder columns by canonical order
    ordered_cols = [b for b in ALL_BOOKS if b in pivot_pct.columns]
    pivot_pct = pivot_pct[ordered_cols]

    fig = go.Figure(go.Heatmap(
        z=pivot_pct.values,
        x=pivot_pct.columns.tolist(),
        y=pivot_pct.index.tolist(),
        colorscale=[
            [0, "#f7f7f7"],
            [0.5, GREY_LIGHT],
            [1, GREY_DARK],
        ],
        hovertemplate="%{y}<br>%{x}: %{z:.1f}%<extra></extra>",
        showscale=True,
        colorbar=dict(title="%", thickness=12, len=0.6),
    ))
    fig.update_layout(
        font=dict(family="Arial, Helvetica, sans-serif", size=12, color=GREY_DARK),
        plot_bgcolor="white",
        paper_bgcolor="white",
        margin=dict(l=10, r=10, t=10, b=10),
        height=max(200, len(denoms) * 40 + 100),
        xaxis=dict(side="top", tickangle=-45, tickfont=dict(size=10)),
        yaxis=dict(tickfont=dict(size=11)),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption("Normalised: percentage of each denomination's total references to top-15 books.")


# ---------------------------------------------------------------------------
# Tab: Preachers
# ---------------------------------------------------------------------------

def _preachers_tab() -> None:
    sermons = load_sermons()
    refs = load_bible_refs_with_sermons()
    themes = load_themes()

    if sermons.empty or "preacher" not in sermons.columns:
        st.info("No preacher data available.")
        return

    with_preacher = sermons.dropna(subset=["preacher"]).copy()
    with_preacher = with_preacher[with_preacher["preacher"].str.strip() != ""]
    if with_preacher.empty:
        st.info("No sermons have a preacher attributed.")
        return

    col1, col2, col3 = st.columns(3)
    col1.metric("Identified preachers", f"{with_preacher['preacher'].nunique():,}")
    col2.metric("Attributed sermons", f"{len(with_preacher):,}")
    col3.metric(
        "Coverage",
        f"{len(with_preacher) * 100 / len(sermons):.1f}%",
    )

    st.divider()

    counts = with_preacher["preacher"].value_counts()
    top = counts.head(30).sort_values(ascending=True)

    st.markdown("### Top preachers by sermon count")
    fig = go.Figure(go.Bar(
        x=top.values,
        y=top.index,
        orientation="h",
        marker_color=GREY_DARK,
    ))
    _apply_ibcs(fig)
    fig.update_layout(
        yaxis=dict(showgrid=False, tickfont=dict(size=10)),
        xaxis=dict(title="Sermons"),
        height=max(360, len(top) * 18 + 80),
    )
    st.plotly_chart(fig, use_container_width=True)

    st.divider()

    # --- Preacher drill-down -------------------------------------------------
    options = counts.head(100)
    option_labels = [f"{name} ({n:,})" for name, n in options.items()]
    option_lookup = dict(zip(option_labels, options.index))
    selected_label = st.selectbox(
        "Drill into a preacher", option_labels, key="preacher_drill"
    )
    selected = option_lookup[selected_label]

    sel_sermons = with_preacher[with_preacher["preacher"] == selected].copy()

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Sermons", f"{len(sel_sermons):,}")
    m2.metric("Churches", f"{sel_sermons['church_name'].nunique():,}")
    dated_only = sel_sermons.dropna(subset=["sermon_date"])
    if not dated_only.empty:
        first = dated_only["sermon_date"].min()
        last = dated_only["sermon_date"].max()
        m3.metric("First sermon", first.strftime("%Y-%m-%d"))
        m4.metric("Latest sermon", last.strftime("%Y-%m-%d"))

    # Sermons per year
    if not dated_only.empty:
        yearly = (
            dated_only.assign(year=dated_only["sermon_date"].dt.year)
            .groupby("year")
            .size()
            .reset_index(name="count")
        )
        fig = go.Figure(go.Bar(
            x=yearly["year"],
            y=yearly["count"],
            marker_color=GREY_DARK,
        ))
        _apply_ibcs(fig, f"{selected} -- sermons per year")
        fig.update_layout(
            xaxis=dict(title="", dtick=1),
            yaxis=dict(title="Sermons"),
            height=260,
        )
        st.plotly_chart(fig, use_container_width=True)

    # Two-column: top Bible books + top themes for this preacher
    left, right = st.columns(2)

    with left:
        preacher_refs = refs[refs["preacher"] == selected] if not refs.empty else refs
        if not preacher_refs.empty:
            top_books = (
                preacher_refs.groupby("book").size().sort_values(ascending=True).tail(12)
            )
            fig = go.Figure(go.Bar(
                x=top_books.values,
                y=top_books.index,
                orientation="h",
                marker_color=GREY_DARK,
            ))
            _apply_ibcs(fig, f"{selected} -- most-preached books")
            fig.update_layout(
                yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                xaxis=dict(title="References"),
                height=360,
            )
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No Bible references extracted for this preacher.")

    with right:
        preacher_themes = (
            themes[themes["preacher"] == selected]
            if not themes.empty and "preacher" in themes.columns
            else pd.DataFrame()
        )
        if not preacher_themes.empty:
            top_themes = (
                preacher_themes.groupby("theme").size().sort_values(ascending=True).tail(12)
            )
            fig = go.Figure(go.Bar(
                x=top_themes.values,
                y=top_themes.index,
                orientation="h",
                marker_color=HIGHLIGHT,
            ))
            _apply_ibcs(fig, f"{selected} -- top themes")
            fig.update_layout(
                yaxis=dict(showgrid=False, tickfont=dict(size=10)),
                xaxis=dict(title="Count"),
                height=360,
            )
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No themes extracted for this preacher.")

    # Church affiliation + recent sermons
    st.divider()

    ch_col, recent_col = st.columns([1, 2])
    with ch_col:
        st.markdown("### Preaches at")
        church_counts = (
            sel_sermons.groupby("church_name").size().sort_values(ascending=False)
        )
        st.dataframe(
            church_counts.reset_index(name="sermons"),
            use_container_width=True,
            hide_index=True,
        )

    with recent_col:
        st.markdown("### Recent sermons")
        recent_cols = [
            c
            for c in (
                "sermon_date", "title", "series_name", "episode_number",
                "church_name", "audio_url", "source_link",
            )
            if c in sel_sermons.columns
        ]
        st.dataframe(
            sel_sermons[recent_cols]
            .sort_values("sermon_date", ascending=False)
            .head(100),
            use_container_width=True,
            hide_index=True,
        )


# ---------------------------------------------------------------------------
# Tab: Themes
# ---------------------------------------------------------------------------

def _themes_tab() -> None:
    themes = load_themes()
    if themes.empty:
        st.info("No themes extracted yet.")
        return

    dated = themes.dropna(subset=["sermon_date"])
    if dated.empty:
        st.info("No dated sermons to chart.")
        return

    # Monthly theme counts
    dated = dated[dated["sermon_date"] >= "2018-01-01"].copy()
    dated["month"] = dated["sermon_date"].dt.to_period("M").astype(str)

    # Top 8 themes for readability
    top_themes = (
        dated.groupby("theme").size().sort_values(ascending=False).head(8).index.tolist()
    )
    filtered = dated[dated["theme"].isin(top_themes)]
    by_theme = (
        filtered.groupby(["month", "theme"]).size().reset_index(name="count")
    )

    fig = go.Figure()
    for theme in top_themes:
        subset = by_theme[by_theme["theme"] == theme]
        fig.add_trace(go.Scatter(
            x=subset["month"],
            y=subset["count"],
            name=theme,
            mode="lines",
            line=dict(width=1.5),
            stackgroup="one",
        ))

    _apply_ibcs(fig, "Theme frequency over time (2018 onwards)")
    fig.update_layout(
        legend=dict(
            orientation="h", yanchor="top", y=-0.15,
            font=dict(size=10),
        ),
        xaxis=dict(title="", dtick="M6"),
        yaxis=dict(title="References per month"),
        height=400,
    )
    st.plotly_chart(fig, use_container_width=True)

    # Denomination x theme heatmap
    st.divider()
    st.markdown("### Theme emphasis by denomination")
    denoms = sorted(dated["denomination"].dropna().unique().tolist())
    denoms = [d for d in denoms if d]
    if denoms:
        cross = dated[dated["denomination"].isin(denoms)]
        pivot = (
            cross.groupby(["denomination", "theme"])
            .size()
            .reset_index(name="count")
            .pivot(index="denomination", columns="theme", values="count")
            .fillna(0)
        )
        row_sums = pivot.sum(axis=1)
        pivot_pct = pivot.div(row_sums, axis=0) * 100

        fig = go.Figure(go.Heatmap(
            z=pivot_pct.values,
            x=pivot_pct.columns.tolist(),
            y=pivot_pct.index.tolist(),
            colorscale=[[0, "#f7f7f7"], [0.5, GREY_LIGHT], [1, GREY_DARK]],
            hovertemplate="%{y}<br>%{x}: %{z:.1f}%<extra></extra>",
            showscale=True,
            colorbar=dict(title="%", thickness=12, len=0.6),
        ))
        fig.update_layout(
            font=dict(family="Arial, Helvetica, sans-serif", size=12, color=GREY_DARK),
            plot_bgcolor="white",
            paper_bgcolor="white",
            margin=dict(l=10, r=10, t=10, b=10),
            height=max(200, len(denoms) * 40 + 100),
            xaxis=dict(side="top", tickangle=-45, tickfont=dict(size=10)),
            yaxis=dict(tickfont=dict(size=11)),
        )
        st.plotly_chart(fig, use_container_width=True)
        st.caption("Normalised: percentage of each denomination's total theme tags.")


# ---------------------------------------------------------------------------
# Tab: Search
# ---------------------------------------------------------------------------

def _search_tab() -> None:
    sermons = load_sermons()
    if sermons.empty:
        st.info("No sermons yet. Seed and ingest first.")
        return

    query = st.text_input("Search title or summary")
    churches_opt = sorted(sermons["church_name"].unique().tolist())
    selected = st.multiselect(
        "Churches (leave empty to include all)", churches_opt,
    )

    preacher_opt: list[str] = []
    if "preacher" in sermons.columns:
        preacher_opt = sorted(
            p for p in sermons["preacher"].dropna().unique().tolist() if p.strip()
        )
    selected_preachers = st.multiselect(
        "Preachers (leave empty to include all)", preacher_opt
    )
    date_range = st.date_input(
        "Date range",
        value=(
            sermons["sermon_date"].min().date(),
            sermons["sermon_date"].max().date(),
        )
        if sermons["sermon_date"].notna().any()
        else None,
    )
    filtered = sermons if not selected else sermons[sermons["church_name"].isin(selected)]
    if selected_preachers:
        filtered = filtered[filtered["preacher"].isin(selected_preachers)]
    if query:
        needle = query.lower()
        filtered = filtered[
            filtered["title"].str.lower().str.contains(needle, na=False)
            | filtered["summary"].fillna("").str.lower().str.contains(needle, na=False)
        ]
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start, end = date_range
        mask = filtered["sermon_date"].between(
            pd.Timestamp(start), pd.Timestamp(end)
        )
        filtered = filtered[mask.fillna(False)]
    st.caption(f"{len(filtered):,} sermons")
    display_cols = [
        "sermon_date", "church_name", "title", "preacher", "series_name",
        "episode_number", "author", "audio_url", "source_link",
    ]
    display_cols = [c for c in display_cols if c in filtered.columns]
    st.dataframe(
        filtered[display_cols].sort_values("sermon_date", ascending=False),
        use_container_width=True,
        hide_index=True,
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title="Church Sermon Explorer", layout="wide")
    st.title("Church Sermon Explorer")
    if not Path(config.DB_PATH).exists():
        st.error(
            f"Database not found at {config.DB_PATH}. "
            "Run `python -m church_data init-db && python -m church_data seed && "
            "python -m church_data ingest` first."
        )
        return

    tabs = st.tabs([
        "Overview",
        "Bible",
        "Drill-through",
        "Geography",
        "Demographics",
        "Trends",
        "Denominations",
        "Preachers",
        "Themes",
        "Search",
    ])
    with tabs[0]:
        _overview_tab()
    with tabs[1]:
        _bible_tab()
    with tabs[2]:
        _drillthrough_tab()
    with tabs[3]:
        _geo_tab()
    with tabs[4]:
        _demographics_tab()
    with tabs[5]:
        _trends_tab()
    with tabs[6]:
        _denomination_tab()
    with tabs[7]:
        _preachers_tab()
    with tabs[8]:
        _themes_tab()
    with tabs[9]:
        _search_tab()


if __name__ == "__main__":
    main()
