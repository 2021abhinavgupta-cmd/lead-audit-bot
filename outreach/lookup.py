"""Fill a lead's missing Instagram handle and email from its own website.

Reads the homepage for an Instagram link and for a contact email (the same
helpers Find leads uses). Only empty fields are filled; nothing is overwritten,
audited, queued or sent. The contact person's name is found later by the audit.
"""
from __future__ import annotations

import asyncio
import re

from outreach import leads, service

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Template leftovers that websites ship with (john@company.com, name@example.com).
_PLACEHOLDER_DOMAINS = {
    "company.com", "example.com", "example.org", "domain.com", "yourdomain.com", "yourcompany.com",
    "email.com", "mysite.com", "website.com", "test.com", "sentry.io", "sentry.wixpress.com",
}
_PLACEHOLDER_LOCALS = {"john", "jane", "name", "yourname", "user", "username", "email", "you", "your", "test"}


def _is_real_email(email: str) -> bool:
    if not _EMAIL_RE.match(email):
        return False
    local, _, domain = email.partition("@")
    return domain not in _PLACEHOLDER_DOMAINS and not (local in _PLACEHOLDER_LOCALS and domain.count(".") == 1
                                                      and domain.split(".")[0] in {"company", "domain", "email", "example"})


def _default_find_handles():
    from scrapers.social.discover import find_social_handles
    return find_social_handles


def _default_find_email(website: str) -> str:
    from enrichment.decision_maker import DecisionMaker
    try:
        return DecisionMaker()._scrape_website_for_email(website) or ""
    except Exception as e:  # noqa: BLE001
        print(f"[Lookup] email lookup failed for {website}: {e}")
        return ""


async def lookup(lead_id: int, find_handles=None, find_email=None) -> dict:
    """Returns {"lead", "found": {"instagram_handle", "email"}, "message"}."""
    lead = await asyncio.to_thread(service._load, lead_id)
    website = (lead.get("website") or "").strip()
    if not website:
        raise service._fail(422, "This lead has no website to look at. Add the website under Edit details.",
                            "no_website")
    find_handles = find_handles or _default_find_handles()
    find_email = find_email or _default_find_email

    fields, found, taken = {}, {}, None
    if not lead.get("instagram_handle"):
        try:
            handles = await find_handles(website) or {}
        except Exception as e:  # noqa: BLE001
            print(f"[Lookup] handle lookup failed for {website}: {e}")
            handles = {}
        handle = leads.normalise_handle(handles.get("instagram") or "")
        if handle and not service._duplicate(None, handle, exclude=lead_id):
            fields["instagram_handle"] = handle
            found["instagram_handle"] = handle
    if not lead.get("email"):
        email = (await asyncio.to_thread(find_email, website) or "").strip().lower()
        if _is_real_email(email):
            other = service._duplicate(email, None, exclude=lead_id)
            if other:
                taken = (email, other.get("company") or f"lead {other['id']}")
            else:
                fields["email"] = email
                found["email"] = email

    if fields:
        updated = (await asyncio.to_thread(service.update_fields, lead_id, fields))["lead"]
    else:
        updated = lead
    names = {"instagram_handle": "the Instagram page", "email": "an email"}
    missing = []
    if not updated.get("instagram_handle"):
        missing.append("Instagram link")
    if not updated.get("email"):
        missing.append("email address")
    if found and not missing:
        message = "Found the Instagram page and an email on their website."
    elif found:
        message = (f"Found {' and '.join(names[k] for k in found)}. "
                   f"Their website shows no {' or '.join(missing)}.")
    elif taken:
        message = (f"Their website lists {taken[0]}, but {taken[1]} in your list already uses that address "
                   "and one address can only belong to one lead. Change or clear it there, then look it up again.")
    else:
        message = f"Their website shows no {' or '.join(missing) or 'new details'}."
    return {"lead": updated, "found": found, "message": message}
