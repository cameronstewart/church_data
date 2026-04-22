"""DNS + HTTP-CNAME probing for church websites.

Produces a row per normalised website capturing A/AAAA/MX/NS/TXT records
plus derived fingerprints:

  - ``email_provider`` — inferred from the highest-priority MX host
    (google|microsoft|proofpoint|zoho|...).
  - ``hosting_fingerprint`` — inferred from the ``www`` CNAME or NS records
    (squarespace|wix|wordpress|godaddy|shopify|subsplash|...).

DNS lookups are per-host and independent, so the probe runs a worker pool.
Errors are captured per-record type rather than failing the whole probe.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse

import dns.resolver
import dns.exception

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 5.0  # seconds per record-type lookup


_EMAIL_PROVIDER_HINTS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"google|googlemail|gmail", re.IGNORECASE), "google"),
    (re.compile(r"outlook\.com|protection\.outlook|office365|microsoft",
                re.IGNORECASE), "microsoft"),
    (re.compile(r"proofpoint|pphosted", re.IGNORECASE), "proofpoint"),
    (re.compile(r"mimecast", re.IGNORECASE), "mimecast"),
    (re.compile(r"zoho", re.IGNORECASE), "zoho"),
    (re.compile(r"fastmail|messagingengine", re.IGNORECASE), "fastmail"),
    (re.compile(r"yahoodns|yahoo\.com", re.IGNORECASE), "yahoo"),
    (re.compile(r"mailchannels", re.IGNORECASE), "mailchannels"),
    (re.compile(r"secureserver\.net", re.IGNORECASE), "godaddy"),
)


_HOSTING_HINTS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"squarespace", re.IGNORECASE), "squarespace"),
    (re.compile(r"wixdns|wix\.com", re.IGNORECASE), "wix"),
    (re.compile(r"github\.io|github\.com", re.IGNORECASE), "github-pages"),
    (re.compile(r"subsplash", re.IGNORECASE), "subsplash"),
    (re.compile(r"cloudflare", re.IGNORECASE), "cloudflare"),
    (re.compile(r"netlify", re.IGNORECASE), "netlify"),
    (re.compile(r"vercel", re.IGNORECASE), "vercel"),
    (re.compile(r"heroku", re.IGNORECASE), "heroku"),
    (re.compile(r"shopify", re.IGNORECASE), "shopify"),
    (re.compile(r"pushpay|mp\.pushpay", re.IGNORECASE), "pushpay"),
    (re.compile(r"wordpress\.com|wpengine", re.IGNORECASE), "wordpress"),
    (re.compile(r"elvanto", re.IGNORECASE), "elvanto"),
    (re.compile(r"godaddy|secureserver|domaincontrol", re.IGNORECASE), "godaddy"),
    (re.compile(r"amazonaws|cloudfront|awsglobalaccelerator",
                re.IGNORECASE), "aws"),
    (re.compile(r"azureedge|azurefd|trafficmanager",
                re.IGNORECASE), "azure"),
    (re.compile(r"googleusercontent|appspot", re.IGNORECASE), "gcp"),
)


@dataclass
class DnsRecords:
    """Resolved DNS records for one host."""
    host: str
    a: list[str] = field(default_factory=list)
    aaaa: list[str] = field(default_factory=list)
    mx: list[str] = field(default_factory=list)          # "priority:host"
    ns: list[str] = field(default_factory=list)
    txt: list[str] = field(default_factory=list)
    cname_www: Optional[str] = None
    errors: dict = field(default_factory=dict)           # rtype -> error

    def to_row(self, *, website: str, church_id: Optional[int] = None) -> dict:
        return {
            "website": website,
            "church_id": church_id,
            "host": self.host,
            "a_records": ",".join(self.a) or None,
            "aaaa_records": ",".join(self.aaaa) or None,
            "mx_records": ",".join(self.mx) or None,
            "ns_records": ",".join(self.ns) or None,
            "txt_records": "\n".join(self.txt) or None,
            "cname_www": self.cname_www,
            "email_provider": infer_email_provider(self.mx),
            "hosting_fingerprint": infer_hosting(self.cname_www, self.ns, self.a),
            "error_detail": json.dumps(self.errors) if self.errors else None,
        }


def write_dns_snapshot(
    raw_root: Path, domain: str, row: dict, *, when: Optional[str] = None,
) -> Optional[Path]:
    """Save a per-probe DNS snapshot under ``{raw_root}/{domain}/ping/{stamp}.json``.

    Mirrors the ``provenance/{stamp}/`` pattern used for robots/llms/sitemap
    so every run is forever-auditable.
    """
    from datetime import datetime

    import json as _json

    stamp = when or datetime.now().strftime("%Y-%m-%dT%H%M")
    dest_dir = raw_root / domain / "ping"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        logger.warning("could not create ping dir %s: %s", dest_dir, exc)
        return None

    path = dest_dir / f"{stamp}.json"
    try:
        path.write_text(_json.dumps(row, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("could not write ping snapshot %s: %s", path, exc)
        return None
    return path


def _resolver(timeout: float = _DEFAULT_TIMEOUT) -> dns.resolver.Resolver:
    r = dns.resolver.Resolver(configure=True)
    r.lifetime = timeout
    r.timeout = timeout
    return r


def _lookup(resolver: dns.resolver.Resolver, host: str, rtype: str) -> list[str]:
    """Return record strings for (host, rtype) or raise on lookup failure."""
    answer = resolver.resolve(host, rtype)
    results: list[str] = []
    for rdata in answer:
        if rtype == "MX":
            results.append(f"{int(rdata.preference)}:{rdata.exchange.to_text().rstrip('.')}")
        elif rtype == "TXT":
            parts = rdata.strings if hasattr(rdata, "strings") else [str(rdata)]
            joined = "".join(
                (p.decode("utf-8", "replace") if isinstance(p, bytes) else str(p))
                for p in parts
            )
            results.append(joined)
        elif rtype == "CNAME":
            results.append(rdata.target.to_text().rstrip("."))
        else:
            results.append(rdata.to_text().rstrip("."))
    return results


def probe_host(host: str, *, timeout: float = _DEFAULT_TIMEOUT) -> DnsRecords:
    """Resolve A/AAAA/MX/NS/TXT plus the ``www`` CNAME for ``host``.

    Each record type is looked up independently — a failure on one does
    not short-circuit the others. All errors are collected into
    ``DnsRecords.errors`` so the caller can inspect what was missing.
    """
    rec = DnsRecords(host=host)
    r = _resolver(timeout=timeout)

    for rtype, attr in (
        ("A", "a"), ("AAAA", "aaaa"), ("MX", "mx"),
        ("NS", "ns"), ("TXT", "txt"),
    ):
        try:
            setattr(rec, attr, _lookup(r, host, rtype))
        except dns.resolver.NoAnswer:
            pass
        except dns.resolver.NXDOMAIN as exc:
            rec.errors[rtype] = f"NXDOMAIN"
            break  # no point trying further rtypes for a non-existent host
        except (dns.resolver.Timeout, dns.exception.DNSException) as exc:
            rec.errors[rtype] = f"{type(exc).__name__}: {exc}"

    # www CNAME — optional; most sites have it, some serve apex only.
    www_host = host if host.startswith("www.") else f"www.{host}"
    try:
        cnames = _lookup(r, www_host, "CNAME")
        if cnames:
            rec.cname_www = cnames[0]
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        pass
    except (dns.resolver.Timeout, dns.exception.DNSException) as exc:
        rec.errors["CNAME_www"] = f"{type(exc).__name__}: {exc}"

    return rec


def infer_email_provider(mx_records: list[str]) -> Optional[str]:
    """Map MX records to a coarse email-provider label."""
    if not mx_records:
        return None
    # Prefer the lowest-priority (primary) MX.
    try:
        sorted_mx = sorted(
            mx_records,
            key=lambda s: int(s.split(":", 1)[0]) if ":" in s else 99,
        )
    except ValueError:
        sorted_mx = mx_records
    primary = sorted_mx[0]
    host = primary.split(":", 1)[-1]
    for pattern, label in _EMAIL_PROVIDER_HINTS:
        if pattern.search(host):
            return label
    return None


def infer_hosting(
    cname_www: Optional[str],
    ns_records: list[str],
    a_records: list[str],
) -> Optional[str]:
    """Map DNS fingerprints to a coarse hosting label.

    Checks the ``www`` CNAME first (most telling), then NS records, then
    A records (least specific — reverse DNS would be stronger but adds
    another round trip we don't need).
    """
    for candidate in [cname_www] + list(ns_records) + list(a_records):
        if not candidate:
            continue
        for pattern, label in _HOSTING_HINTS:
            if pattern.search(candidate):
                return label
    return None


def website_to_host(website: str) -> Optional[str]:
    """Extract the hostname from a website URL for DNS resolution."""
    if not website:
        return None
    if "://" not in website:
        website = "https://" + website
    host = urlparse(website).hostname
    if not host:
        return None
    return host.lstrip(".").lower()


def probe_websites(
    websites: list[str],
    *,
    workers: int = 8,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, DnsRecords]:
    """Probe many websites in parallel via a thread pool."""
    out: dict[str, DnsRecords] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {}
        for site in websites:
            host = website_to_host(site)
            if not host:
                continue
            futures[pool.submit(probe_host, host, timeout=timeout)] = site
        for fut in as_completed(futures):
            site = futures[fut]
            try:
                out[site] = fut.result()
            except Exception as exc:
                logger.warning("dns probe crashed for %s: %s", site, exc)
                rec = DnsRecords(host=website_to_host(site) or "")
                rec.errors["probe"] = f"{type(exc).__name__}: {exc}"
                out[site] = rec
    return out


def upsert_dns(conn: sqlite3.Connection, row: dict) -> None:
    """Insert or replace a site_dns row."""
    conn.execute(
        """INSERT INTO site_dns (
               website, church_id, host,
               a_records, aaaa_records, mx_records, ns_records, txt_records,
               cname_www, email_provider, hosting_fingerprint, error_detail,
               probed_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
           ON CONFLICT(website) DO UPDATE SET
               church_id = COALESCE(excluded.church_id, church_id),
               host = excluded.host,
               a_records = excluded.a_records,
               aaaa_records = excluded.aaaa_records,
               mx_records = excluded.mx_records,
               ns_records = excluded.ns_records,
               txt_records = excluded.txt_records,
               cname_www = excluded.cname_www,
               email_provider = excluded.email_provider,
               hosting_fingerprint = excluded.hosting_fingerprint,
               error_detail = excluded.error_detail,
               probed_at = excluded.probed_at""",
        (
            row["website"], row["church_id"], row["host"],
            row["a_records"], row["aaaa_records"], row["mx_records"],
            row["ns_records"], row["txt_records"],
            row["cname_www"], row["email_provider"],
            row["hosting_fingerprint"], row["error_detail"],
        ),
    )
