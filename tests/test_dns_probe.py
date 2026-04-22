"""Tests for the DNS probe fingerprint inference."""

from __future__ import annotations

from church_data.discovery import dns_probe


def test_website_to_host_strips_scheme_and_fragment():
    assert dns_probe.website_to_host("https://www.example.org.au/") == "www.example.org.au"
    assert dns_probe.website_to_host("example.org.au") == "example.org.au"
    assert dns_probe.website_to_host("") is None


def test_infer_email_provider_google():
    mx = ["10:aspmx.l.google.com", "20:alt1.aspmx.l.google.com"]
    assert dns_probe.infer_email_provider(mx) == "google"


def test_infer_email_provider_microsoft():
    mx = ["0:example-org.mail.protection.outlook.com"]
    assert dns_probe.infer_email_provider(mx) == "microsoft"


def test_infer_email_provider_none():
    assert dns_probe.infer_email_provider([]) is None


def test_infer_email_provider_sorts_by_priority():
    # Primary is Google (lower priority wins).
    mx = ["30:backup.example.com", "10:aspmx.l.google.com"]
    assert dns_probe.infer_email_provider(mx) == "google"


def test_infer_hosting_squarespace():
    assert dns_probe.infer_hosting(
        "ext-sq.squarespace.com", [], [],
    ) == "squarespace"


def test_infer_hosting_wix():
    assert dns_probe.infer_hosting(
        "www.wixdns.net", [], [],
    ) == "wix"


def test_infer_hosting_cloudflare_via_ns():
    assert dns_probe.infer_hosting(
        None, ["cory.ns.cloudflare.com"], [],
    ) == "cloudflare"


def test_infer_hosting_none_on_plain_ip():
    assert dns_probe.infer_hosting(None, [], ["192.0.2.1"]) is None


def test_to_row_round_trip():
    rec = dns_probe.DnsRecords(
        host="example.org.au",
        a=["203.0.113.1"],
        mx=["10:aspmx.l.google.com"],
        ns=["ns1.example.com"],
        txt=["v=spf1 include:_spf.google.com ~all"],
        cname_www="www.example.org.au.squarespace.com",
    )
    row = rec.to_row(website="https://example.org.au", church_id=42)
    assert row["a_records"] == "203.0.113.1"
    assert row["mx_records"] == "10:aspmx.l.google.com"
    assert row["email_provider"] == "google"
    assert row["hosting_fingerprint"] == "squarespace"
    assert row["church_id"] == 42
