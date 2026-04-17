"""Streamlit dashboard for church sermon metadata.

Tabs: Overview, Map, Bible heatmap, Themes trends, Search & browse.
Run with: ``streamlit run src/church_data/dashboard/app.py``
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import plotly.express as px
import pydeck as pdk
import streamlit as st

from .. import config


@st.cache_resource
def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@st.cache_data(ttl=60)
def load_churches() -> pd.DataFrame:
    conn = _connect()
    return pd.read_sql_query(
        """SELECT c.*, COUNT(s.id) AS sermon_count
             FROM churches c
             LEFT JOIN sermons s ON s.church_id = c.id
         GROUP BY c.id""",
        conn,
    )


@st.cache_data(ttl=60)
def load_sermons() -> pd.DataFrame:
    conn = _connect()
    return pd.read_sql_query(
        """SELECT s.*, c.name AS church_name, c.denomination
             FROM sermons s
             JOIN churches c ON c.id = s.church_id""",
        conn,
        parse_dates=["sermon_date", "published_at"],
    )


@st.cache_data(ttl=60)
def load_bible_refs() -> pd.DataFrame:
    conn = _connect()
    return pd.read_sql_query(
        """SELECT b.*, s.sermon_date, s.church_id, c.name AS church_name, c.denomination
             FROM bible_references b
             JOIN sermons s ON s.id = b.sermon_id
             JOIN churches c ON c.id = s.church_id""",
        conn,
        parse_dates=["sermon_date"],
    )


@st.cache_data(ttl=60)
def load_themes() -> pd.DataFrame:
    conn = _connect()
    return pd.read_sql_query(
        """SELECT t.*, s.sermon_date, s.church_id, c.name AS church_name, c.denomination
             FROM themes t
             JOIN sermons s ON s.id = t.sermon_id
             JOIN churches c ON c.id = s.church_id""",
        conn,
        parse_dates=["sermon_date"],
    )


@st.cache_data(ttl=60)
def last_run() -> dict | None:
    conn = _connect()
    row = conn.execute(
        "SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def _overview_tab() -> None:
    churches = load_churches()
    sermons = load_sermons()
    themes = load_themes()
    run = last_run()

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Churches", len(churches))
    col2.metric("Sermons", len(sermons))
    col3.metric("Bible refs", len(load_bible_refs()))
    col4.metric("Last ingest", run["finished_at"] if run else "—")

    if themes.empty:
        st.info("No themes extracted yet — run `python -m church_data ingest`.")
        return
    recent = themes[themes["sermon_date"] >= pd.Timestamp.utcnow() - pd.Timedelta(days=90)]
    if recent.empty:
        recent = themes
    top = (
        recent.groupby("theme")["confidence"].sum().sort_values(ascending=False).head(10)
    )
    st.subheader("Top themes (last 90 days)")
    fig = px.bar(top.reset_index(), x="theme", y="confidence")
    st.plotly_chart(fig, use_container_width=True)


def _map_tab() -> None:
    churches = load_churches()
    located = churches.dropna(subset=["lat", "lon"])
    if located.empty:
        st.warning(
            "No churches have been geocoded yet. Run "
            "`python -m church_data ingest --geocode`."
        )
        st.dataframe(churches[["name", "denomination", "city", "state", "sermon_count"]])
        return
    view = pdk.ViewState(
        latitude=float(located["lat"].mean()),
        longitude=float(located["lon"].mean()),
        zoom=4,
    )
    layer = pdk.Layer(
        "ScatterplotLayer",
        data=located,
        get_position="[lon, lat]",
        get_radius="50 + sermon_count * 200",
        get_fill_color=[30, 144, 255, 160],
        pickable=True,
    )
    deck = pdk.Deck(
        initial_view_state=view,
        layers=[layer],
        tooltip={"text": "{name}\n{denomination}\n{city}, {state}\nSermons: {sermon_count}"},
    )
    st.pydeck_chart(deck)
    st.dataframe(located[["name", "denomination", "city", "state", "sermon_count"]])


def _bible_tab() -> None:
    refs = load_bible_refs()
    if refs.empty:
        st.info("No Bible references extracted yet.")
        return

    denoms = sorted(refs["denomination"].dropna().unique().tolist())
    selected = st.multiselect("Filter by denomination", denoms, default=denoms)
    if selected:
        refs = refs[refs["denomination"].isin(selected)]
    refs = refs.dropna(subset=["sermon_date"])
    if refs.empty:
        st.info("No dated sermons match that filter.")
        return

    refs["month"] = refs["sermon_date"].dt.to_period("M").astype(str)
    heatmap = refs.groupby(["book", "month"]).size().reset_index(name="count")
    pivot = heatmap.pivot(index="book", columns="month", values="count").fillna(0)
    pivot = pivot.loc[pivot.sum(axis=1).sort_values(ascending=False).index]
    st.subheader("Bible books preached over time")
    st.plotly_chart(
        px.imshow(pivot, aspect="auto", color_continuous_scale="Blues"),
        use_container_width=True,
    )

    st.subheader("Top 20 passages")
    top_passages = (
        refs.groupby("reference_text").size().sort_values(ascending=False).head(20).reset_index(name="count")
    )
    st.plotly_chart(px.bar(top_passages, x="reference_text", y="count"), use_container_width=True)


def _themes_tab() -> None:
    themes = load_themes()
    if themes.empty:
        st.info("No themes extracted yet.")
        return
    themes = themes.dropna(subset=["sermon_date"])
    if themes.empty:
        st.info("No dated sermons to chart.")
        return
    themes["month"] = themes["sermon_date"].dt.to_period("M").astype(str)
    by_theme = themes.groupby(["month", "theme"]).size().reset_index(name="count")
    fig = px.area(by_theme, x="month", y="count", color="theme")
    st.subheader("Theme frequency over time")
    st.plotly_chart(fig, use_container_width=True)


def _search_tab() -> None:
    sermons = load_sermons()
    if sermons.empty:
        st.info("No sermons yet. Seed and ingest first.")
        return

    query = st.text_input("Search title or summary")
    churches_opt = sorted(sermons["church_name"].unique().tolist())
    selected = st.multiselect("Churches", churches_opt, default=churches_opt)
    date_range = st.date_input(
        "Date range",
        value=(sermons["sermon_date"].min().date(), sermons["sermon_date"].max().date())
        if sermons["sermon_date"].notna().any()
        else None,
    )
    filtered = sermons[sermons["church_name"].isin(selected)]
    if query:
        needle = query.lower()
        filtered = filtered[
            filtered["title"].str.lower().str.contains(needle, na=False)
            | filtered["summary"].fillna("").str.lower().str.contains(needle, na=False)
        ]
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start, end = date_range
        mask = filtered["sermon_date"].between(pd.Timestamp(start), pd.Timestamp(end))
        filtered = filtered[mask.fillna(False)]
    st.caption(f"{len(filtered)} sermons")
    st.dataframe(
        filtered[
            ["sermon_date", "church_name", "title", "author", "audio_url", "source_link"]
        ].sort_values("sermon_date", ascending=False),
        use_container_width=True,
    )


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
    tabs = st.tabs(["Overview", "Map", "Bible heatmap", "Themes", "Search"])
    with tabs[0]:
        _overview_tab()
    with tabs[1]:
        _map_tab()
    with tabs[2]:
        _bible_tab()
    with tabs[3]:
        _themes_tab()
    with tabs[4]:
        _search_tab()


if __name__ == "__main__":
    main()
