"""Keyword-based sermon theme classification.

Loads a taxonomy YAML that maps theme → list of keywords/phrases, and scores
each theme by counting distinct keyword matches in the input text. Themes
scoring at or above the minimum threshold are returned with a confidence
proportional to match density.

This is deliberately simple (Phase 1): it gives interpretable results with
no ML dependencies. A Phase 2 upgrade could swap in a zero-shot classifier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from .. import config


@dataclass(frozen=True)
class ThemeScore:
    theme: str
    confidence: float
    matched_keywords: tuple


def _compile_keyword_pattern(keywords: List[str]) -> re.Pattern:
    escaped = [re.escape(k.lower()) for k in keywords]
    return re.compile(r"\b(" + "|".join(escaped) + r")\b", re.IGNORECASE)


@lru_cache(maxsize=1)
def load_taxonomy(path: Optional[str] = None) -> Dict[str, re.Pattern]:
    if path:
        candidates = [Path(path)]
    else:
        # Prefer a user-customized taxonomy under the data dir, but fall back
        # to the default that ships alongside the source tree.
        candidates = [
            config.TAXONOMY_DIR / "themes.yml",
            config.PROJECT_ROOT / "data" / "taxonomy" / "themes.yml",
        ]
    taxonomy_path = next((p for p in candidates if p.exists()), None)
    if taxonomy_path is None:
        return {}
    with taxonomy_path.open() as fh:
        raw = yaml.safe_load(fh) or {}
    compiled: Dict[str, re.Pattern] = {}
    for theme, kws in raw.items():
        if not kws:
            continue
        compiled[theme] = _compile_keyword_pattern(list(kws))
    return compiled


def extract(
    text: str, *, min_confidence: float = 0.2, max_themes: int = 5
) -> List[ThemeScore]:
    if not text:
        return []
    taxonomy = load_taxonomy()
    if not taxonomy:
        return []

    results: List[ThemeScore] = []
    for theme, pattern in taxonomy.items():
        matches = {m.group(1).lower() for m in pattern.finditer(text)}
        if not matches:
            continue
        # Confidence: saturates around 3 distinct keywords.
        confidence = min(1.0, len(matches) / 3.0)
        if confidence < min_confidence:
            continue
        results.append(
            ThemeScore(theme=theme, confidence=round(confidence, 2), matched_keywords=tuple(sorted(matches)))
        )
    results.sort(key=lambda r: r.confidence, reverse=True)
    return results[:max_themes]
