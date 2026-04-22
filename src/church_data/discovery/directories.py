"""Scrape denominational directory pages for member-church links.

Each directory is configured in ``data/seeds/denominations.yml`` with:
    - denomination: display name
    - url: index or state list page
    - link_selector: CSS selector for the anchor elements whose href is a
      church site URL. Kept explicit per-directory since layouts vary.
    - base: optional base URL override
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional
from urllib.parse import urljoin, urlparse

import httpx
import yaml
from bs4 import BeautifulSoup

from .. import config

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DirectorySpec:
    denomination: str
    url: str
    link_selector: str = ""  # retained for backward compat; ignored by directory_crawler
    base: Optional[str] = None
    state: Optional[str] = None
    js_rendered: bool = False


@dataclass(frozen=True)
class DirectoryHit:
    denomination: str
    source_url: str
    church_name: str
    church_url: str


def load_directory_specs(path: Optional[Path] = None) -> List[DirectorySpec]:
    specs_path = path or (config.SEEDS_DIR / "denominations.yml")
    if not specs_path.exists():
        return []
    with specs_path.open() as fh:
        raw = yaml.safe_load(fh) or []
    return [DirectorySpec(**entry) for entry in raw]


def _looks_like_church_url(url: str) -> bool:
    parsed = urlparse(url)
    if not parsed.scheme.startswith("http"):
        return False
    if not parsed.netloc:
        return False
    # Skip social / utility links.
    skip_hosts = ("facebook.com", "twitter.com", "instagram.com", "youtube.com", "mailto:")
    return not any(h in parsed.netloc for h in skip_hosts)


def scrape_directory(
    spec: DirectorySpec, *, client: Optional[httpx.Client] = None
) -> List[DirectoryHit]:
    owns_client = client is None
    client = client or httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    )
    try:
        try:
            response = client.get(spec.url, follow_redirects=True)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("directory fetch failed %s: %s", spec.url, exc)
            return []

        soup = BeautifulSoup(response.text, "lxml")
        hits: List[DirectoryHit] = []
        base = spec.base or spec.url
        for anchor in soup.select(spec.link_selector):
            href = anchor.get("href")
            if not href:
                continue
            absolute = urljoin(base, href)
            if not _looks_like_church_url(absolute):
                continue
            name = (anchor.get_text() or "").strip() or urlparse(absolute).netloc
            hits.append(
                DirectoryHit(
                    denomination=spec.denomination,
                    source_url=spec.url,
                    church_name=name,
                    church_url=absolute,
                )
            )
        return hits
    finally:
        if owns_client:
            client.close()


def scrape_all(specs: Optional[List[DirectorySpec]] = None) -> List[DirectoryHit]:
    specs = specs if specs is not None else load_directory_specs()
    hits: List[DirectoryHit] = []
    with httpx.Client(
        headers={"User-Agent": config.USER_AGENT},
        timeout=config.HTTP_TIMEOUT,
    ) as client:
        for spec in specs:
            hits.extend(scrape_directory(spec, client=client))
    return hits
