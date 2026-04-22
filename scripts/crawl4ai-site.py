#!/usr/bin/env python3
"""Thin CLI wrapper around church_data.crawl.site.crawl_site.

Mirrors the argument surface of ``~/.claude/scripts/crawl4ai-site.py`` so
the `/crawl4ai` slash command can be pointed at the project copy during
development without touching its behaviour.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from church_data.crawl.site import crawl_site


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Crawl a website via sitemap.xml into clean Markdown."
    )
    parser.add_argument("base_url", help="Site root URL, e.g. https://example.org")
    parser.add_argument("--out", default="./data/crawled",
                        help="Output directory (default: ./data/crawled)")
    parser.add_argument("--keep-images", action="store_true", default=True,
                        help="Keep image references in markdown (default)")
    parser.add_argument("--strip-images", dest="keep_images", action="store_false",
                        help="Strip image references from markdown")
    parser.add_argument("--no-organise", action="store_true",
                        help="Disable subfolder grouping by navigation section")
    parser.add_argument("--timeout", type=int, default=60,
                        help="Per-page navigation timeout in seconds (default 60)")
    parser.add_argument("--depth", type=int, default=2,
                        help="Link-discovery depth when no sitemap.xml (default 2)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    result = asyncio.run(
        crawl_site(
            args.base_url,
            Path(args.out),
            keep_images=args.keep_images,
            organise=not args.no_organise,
            timeout=args.timeout,
            depth=args.depth,
        )
    )

    print(
        f"status={result.status} pages={result.pages_crawled} "
        f"failed={result.pages_failed} bytes={result.bytes_written} "
        f"secs={result.duration_s:.1f} out={result.output_dir}"
    )
    if result.error:
        print(f"error: {result.error}", file=sys.stderr)
    return 0 if result.status in ("success", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
