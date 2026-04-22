"""Full-site markdown crawl using crawl4ai.

The heavy browser dependency (crawl4ai / patchright / Chromium) is only
imported lazily inside site.crawl_site, so the package can be imported for
type hints and tests without the [crawl] extra installed.
"""

from .site import CrawlResult, crawl_site

__all__ = ["CrawlResult", "crawl_site"]
