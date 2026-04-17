"""Pydantic models for core domain entities."""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class Church(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    name: str
    denomination: Optional[str] = None
    website: Optional[str] = None
    rss_feed_url: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: str = "Australia"
    lat: Optional[float] = None
    lon: Optional[float] = None


class Sermon(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[int] = None
    church_id: int
    title: str
    author: Optional[str] = None
    summary: Optional[str] = None
    sermon_date: Optional[date] = None
    published_at: Optional[datetime] = None
    audio_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    guid: str
    source_link: Optional[str] = None


class BibleRef(BaseModel):
    sermon_id: Optional[int] = None
    book: str
    chapter: int
    verse_start: Optional[int] = None
    verse_end: Optional[int] = None
    reference_text: str
    confidence: float = Field(ge=0.0, le=1.0, default=1.0)


class ThemeTag(BaseModel):
    sermon_id: Optional[int] = None
    theme: str
    confidence: float = Field(ge=0.0, le=1.0, default=1.0)


class FeedCandidate(BaseModel):
    url: str
    source: str  # e.g. "directory:anglican" or "crawl:example.org"
    status: str = "pending"  # pending | validated | rejected
    notes: Optional[str] = None
