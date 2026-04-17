"""Geocode churches via Nominatim, cached on disk."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Optional, Tuple

from .. import config

logger = logging.getLogger(__name__)


def _load_cache(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with path.open() as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_cache(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        json.dump(cache, fh, indent=2, sort_keys=True)


class Geocoder:
    def __init__(self, cache_path: Optional[Path] = None):
        self.cache_path = cache_path or config.GEOCODE_CACHE_PATH
        self.cache = _load_cache(self.cache_path)
        self._geolocator = None

    def _lazy_geolocator(self):
        if self._geolocator is None:
            from geopy.geocoders import Nominatim  # lazy: network dep

            self._geolocator = Nominatim(user_agent=config.USER_AGENT, timeout=config.HTTP_TIMEOUT)
        return self._geolocator

    def resolve(
        self, city: Optional[str], state: Optional[str], country: Optional[str]
    ) -> Optional[Tuple[float, float]]:
        query_parts = [p for p in (city, state, country) if p]
        if not query_parts:
            return None
        query = ", ".join(query_parts)
        if query in self.cache:
            hit = self.cache[query]
            if hit is None:
                return None
            return hit["lat"], hit["lon"]
        try:
            locator = self._lazy_geolocator()
            # Nominatim politeness: at most 1 req/sec.
            time.sleep(config.PER_HOST_DELAY_SECONDS)
            result = locator.geocode(query)
        except Exception as exc:  # pragma: no cover - network errors
            logger.warning("geocode failed for %s: %s", query, exc)
            return None
        if result is None:
            self.cache[query] = None
            _save_cache(self.cache_path, self.cache)
            return None
        self.cache[query] = {"lat": result.latitude, "lon": result.longitude}
        _save_cache(self.cache_path, self.cache)
        return result.latitude, result.longitude
