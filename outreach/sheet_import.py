"""Add leads from a spreadsheet (.xlsx or .csv).

The owner keeps a company list in Excel (columns like Company, Website, maybe
Email, Instagram). `parse_sheet` turns the file bytes into plain rows and
`import_rows` adds them as outreach leads through the same path as "Add a lead
by hand", so every rule (duplicates, limits, needs_research without a handle)
still applies. Nothing is sent and no audit runs here.
"""
from __future__ import annotations

import csv
import io
import re
from urllib.parse import urlparse

from outreach import leads, store
from outreach import service as outreach_service

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 500

# Header words (lower case, letters only) -> our field.
_HEADERS = {
    "company": ("company", "companyname", "name", "organization", "organisation", "brand", "business"),
    "website": ("website", "site", "url", "web", "domain", "websiteurl"),
    "email": ("email", "emailid", "mail", "emailaddress"),
    "instagram_handle": ("instagram", "insta", "handle", "instagramhandle", "ig"),
    "contact_name": ("contact", "contactname", "person", "founder", "owner"),
    "contact_role": ("role", "title", "designation"),
    "country": ("country", "geography", "region", "location"),
}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DOMAIN_RE = re.compile(r"^(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:[/?#].*)?$", re.I)


class SheetError(ValueError):
    """The file cannot be read; the message is shown to the owner."""


def _key(text) -> str:
    return re.sub(r"[^a-z]", "", str(text or "").lower())


def _cell(value) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _read_grid(data: bytes, filename: str) -> list[list[str]]:
    if len(data) > MAX_BYTES:
        raise SheetError("That file is too big (limit 5 MB).")
    if not data:
        raise SheetError("That file is empty.")
    name = (filename or "").lower()
    if name.endswith(".csv") or name.endswith(".txt"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return [[_cell(c) for c in row] for row in csv.reader(io.StringIO(text), dialect)]
    if name.endswith(".xlsx") or name.endswith(".xlsm"):
        import openpyxl
        try:
            book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # corrupt or not an xlsx
            raise SheetError("Could not open that Excel file. Save it as .xlsx or .csv and try again.") from exc
        try:
            sheet = book.worksheets[0]
            return [[_cell(c) for c in row] for row in sheet.iter_rows(values_only=True, max_row=MAX_ROWS + 50)]
        finally:
            book.close()
    raise SheetError("Use an Excel file (.xlsx) or a .csv file. Old .xls files: save as .xlsx first.")


def _normalise_website(value: str) -> str:
    """A site, or "" for anything else (a note like "parent company of X")."""
    value = value.strip()
    if not value or " " in value or not _DOMAIN_RE.match(value):
        return ""
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    return value.lower() if len(urlparse(value).path) <= 1 else value


def _host(url: str) -> str:
    host = urlparse(url).netloc.lower() if url else ""
    return host[4:] if host.startswith("www.") else host


def _handle(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", value)
    value = m.group(1) if m else value.lstrip("@")
    return value if re.fullmatch(r"[A-Za-z0-9._]{1,30}", value) else ""


def _geography(value: str, default: str) -> str:
    v = _key(value)
    if v in ("india", "in", "ind"):
        return "india"
    if v in ("uae", "dubai", "unitedarabemirates", "abudhabi"):
        return "uae"
    if v in ("uk", "singapore", "sg", "unitedkingdom", "uksg"):
        return "uk_sg"
    return default


def parse_sheet(data: bytes, filename: str, default_geography: str = "india") -> list[dict]:
    """Rows as dicts (company, website, email, instagram_handle, contact_name,
    contact_role, geography). Raises SheetError when no Company column exists."""
    grid = [row for row in _read_grid(data, filename) if any(row)]
    if not grid:
        raise SheetError("No rows found in that file.")
    # The header is the first row (of the first 10) that has a company column.
    header_at, columns = None, {}
    for i, row in enumerate(grid[:10]):
        found = {}
        for idx, text in enumerate(row):
            k = _key(text)
            for field, names in _HEADERS.items():
                if k in names and field not in found:
                    found[field] = idx
        if "company" in found:
            header_at, columns = i, found
            break
    if header_at is None:
        raise SheetError("Could not find a column called Company (or Name). Put the headings in the first row.")
    rows = []
    for raw in grid[header_at + 1:]:
        def get(field):
            idx = columns.get(field)
            return raw[idx] if idx is not None and idx < len(raw) else ""
        company = get("company")
        if not company:
            continue
        email = get("email").lower()
        rows.append({
            "company": company[:200],
            "website": _normalise_website(get("website")),
            "email": email if _EMAIL_RE.match(email) else "",
            "instagram_handle": _handle(get("instagram_handle")),
            "contact_name": get("contact_name")[:120],
            "contact_role": get("contact_role")[:120],
            "geography": _geography(get("country"), default_geography),
        })
    if not rows:
        raise SheetError("The Company column has no rows under the heading.")
    if len(rows) > MAX_ROWS:
        raise SheetError(f"That sheet has {len(rows)} companies. Add at most {MAX_ROWS} at a time.")
    return rows


def import_rows(rows: list[dict]) -> dict:
    """Add each row as a lead. Returns {"added": [...], "skipped": [...]} with a
    plain reason per skipped row. A company or website already in the list
    (including archived ones) is skipped, so importing the same sheet twice is
    safe."""
    known_hosts, known_names = set(), set()
    for lead in store.list_leads(include_archived=True):
        known_names.add(_key(lead.get("company")))
        host = _host(lead.get("website") or "")
        if host:
            known_hosts.add(host)
    added, skipped = [], []
    for row in rows:
        name_key, host = _key(row["company"]), _host(row.get("website") or "")
        if (host and host in known_hosts) or name_key in known_names:
            skipped.append({"company": row["company"], "reason": "Already in your list."})
            continue
        payload = {k: v for k, v in row.items() if v}
        payload["source"] = "import"
        try:
            lead = outreach_service.create_from_payload(payload)
        except outreach_service.FlowError as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            skipped.append({"company": row["company"], "reason": detail.get("message") or "Could not add it."})
            continue
        known_names.add(name_key)
        if host:
            known_hosts.add(host)
        added.append({"id": lead["id"], "company": lead.get("company"), "geography": lead.get("geography")})
    return {"added": added, "skipped": skipped}


def import_sheet(data: bytes, filename: str, default_geography: str = "india") -> dict:
    if default_geography not in leads.GEOGRAPHIES:
        default_geography = "india"
    rows = parse_sheet(data, filename, default_geography)
    result = import_rows(rows)
    result["rows_read"] = len(rows)
    return result
