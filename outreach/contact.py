"""
Contact search and company size helpers (2026-11-23, brief section 03).

The hand audit may carry the person to email (`contact`) and a company size
estimate (`company_size`). This module holds the pure rules around them: what a
generic inbox is, what counts as a placeholder or test address on a lead, and
which lead fields a saved audit may fill. Nothing here touches the database.
"""
import re
from urllib.parse import urlparse

import config

# The local part of an address nobody reads by name. A generic inbox is recorded
# but never satisfies the contact requirement (brief section 03).
GENERIC_LOCALS = frozenset({
    "help", "info", "support", "hello", "contact", "contactus", "sales", "admin", "care",
    "customercare", "customersupport", "enquiry", "enquiries", "inquiry", "inquiries",
    "office", "team", "mail", "hi", "hey", "feedback", "orders", "order", "service",
    "services", "reach", "connect", "noreply", "no-reply", "donotreply", "webmaster",
    "marketing", "press", "media", "pr", "careers", "jobs", "hr",
})
_PLACEHOLDER_DOMAINS = frozenset({"example.com", "example.org", "example.net", "localhost"})
_PLACEHOLDER_SUFFIXES = (".invalid", ".test", ".example", ".localhost")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'\-]+@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)+$")

SIZE_BANDS = ("under_5cr", "5_50cr", "over_50cr", "unknown")


def is_generic_email(email: str) -> bool:
    """True when the address goes to a shared inbox (help@, info@, support@ ...),
    also for a tagged one such as info+sales@."""
    local = str(email or "").strip().lower().split("@", 1)[0]
    return local.split("+", 1)[0] in GENERIC_LOCALS


def configured_test_emails() -> set[str]:
    """OUTREACH_TEST_EMAILS: a comma list of addresses, or @domain.tld entries,
    that are placeholders on a lead (default none)."""
    raw = getattr(config, "OUTREACH_TEST_EMAILS", "") or ""
    return {p.strip().lower() for p in str(raw).split(",") if p.strip()}


def is_placeholder_email(email: str) -> bool:
    """A test or placeholder address the audit's found contact may replace:
    one of OUTREACH_TEST_EMAILS (an address, or @domain for a whole domain) or a
    reserved example domain."""
    email = str(email or "").strip().lower()
    if not email or "@" not in email:
        return False
    domain = email.rsplit("@", 1)[1]
    if domain in _PLACEHOLDER_DOMAINS or domain.endswith(_PLACEHOLDER_SUFFIXES):
        return True
    listed = configured_test_emails()
    return email in listed or f"@{domain}" in listed


def is_web_url(value: str, *, host_suffix: str | None = None) -> bool:
    """An http(s) link with a host (and, when asked, on that site)."""
    value = str(value or "").strip()
    if not value or re.search(r"\s", value):
        return False
    try:
        parts = urlparse(value)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or "." not in host:
        return False
    return host == host_suffix or host.endswith("." + host_suffix) if host_suffix else True


def usable(contact: dict | None) -> bool:
    """A saved contact that may be written onto a lead: a named, non generic
    address with its source link."""
    c = contact if isinstance(contact, dict) else {}
    email = str(c.get("email") or "").strip()
    return bool(email and c.get("email_source_url") and not c.get("generic")
                and not is_generic_email(email) and str(c.get("name") or "").strip())
