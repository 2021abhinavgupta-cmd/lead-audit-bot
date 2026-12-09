"""
Reply detection — reads the mailbox replies land in and matches them back to
the emails this tool sent.

Why this and not open tracking: a reply is the only engagement signal that is
both accurate and worth something. It can't be faked by an image pre-fetch,
it can't be missed by someone reading with images off, and it's what actually
moves sender reputation — an open moves nothing.

Works regardless of which transport sent the mail. Two mailboxes can be
scanned (see _mailboxes): the outreach mailbox (OUTREACH_IMAP_*), where
replies to every send from the outreach sender land, and the legacy IMAP_*
mailbox, where replies to older main-domain sends still arrive. One failing
does not stop the other.

Two deliberate limits:

- **Headers first.** Messages are fetched with BODY.PEEK so scanning never
  marks anything as read in a mailbox a human also uses, and only headers are
  pulled for every message — enough to identify and match a reply.
- **Bounces are counted, not acted on.** Identifying *which address* bounced
  means parsing the delivery-status part of the message body, which this
  doesn't fetch. So a bounce is reported as "there are N of these, go look"
  rather than silently added to the suppression list — auto-suppressing on a
  guess would permanently block a real lead.

A third limit was relaxed 2026-08-10: **the body is now fetched, but only
for messages already confirmed to be a genuine, matched, non-auto reply** —
bounces, auto-replies, and unmatched mail never trigger the second fetch.
Still `BODY.PEEK`, so nothing is ever marked read, and the body is used for a
local, offline VADER sentiment score and an explicit opt out check, never sent
anywhere external. This exists so a follow-up sequence can tell "replied,
sounds interested" apart from "replied, said no" without a human re-reading
every thread by hand.

Since schema v25 (2026-11-18, the outreach Replies inbox) one small part of
the body IS stored: a snippet, the first 280 characters of the reply's own
words with the quoted history dropped and whitespace collapsed (_snippet), so
the inbox can show what was said. The rest of the body is still discarded.
"""

import email
import html
import imaplib
import re
import sqlite3
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

import config
from storage import db

IMAP_PORT = 993
# Socket timeout for every IMAP operation: a hung server fails the mailbox
# (and leaves its last good scan time stale) instead of blocking forever.
IMAP_TIMEOUT_SECONDS = 30
# app_settings key prefix for "last successful scan" per mailbox label.
SCAN_KEY_PREFIX = "reply_scan_ok_at:"
# Enough to identify and match a reply; deliberately not the body.
_HEADER_FIELDS = (
    "MESSAGE-ID IN-REPLY-TO REFERENCES FROM SUBJECT DATE "
    "AUTO-SUBMITTED PRECEDENCE X-AUTOREPLY X-AUTORESPOND CONTENT-TYPE RETURN-PATH "
    "X-FAILED-RECIPIENTS CONTENT-TRANSFER-ENCODING"
)
# An incremental scan (the follow-up's pre send scan) looks back from the
# mailbox's last successful scan minus this margin.
INCREMENTAL_MARGIN_DAYS = 1
# A "database is locked" write is retried this many times in all.
_LOCK_RETRIES = 3
_LOCK_RETRY_DELAY_S = 0.5

# Personal mail providers: a reply from one of these domains says nothing
# about which company wrote, so an unthreaded reply is never matched to an
# outreach lead by domain when the domain is one of them.
FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.in", "yahoo.co.uk", "ymail.com",
    "rocketmail.com", "outlook.com", "outlook.in", "hotmail.com", "hotmail.co.uk", "hotmail.in", "live.com",
    "live.in", "live.co.uk", "msn.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com",
    "pm.me", "rediffmail.com", "rediff.com", "aol.com", "zoho.com", "zohomail.com", "zohomail.in",
    "mail.com", "gmx.com", "gmx.net", "yandex.com", "yandex.ru", "fastmail.com", "tutanota.com", "hey.com",
    # Regional providers common among Indian and UAE small businesses.
    "protonmail.ch", "indiatimes.com", "sify.com", "vsnl.net", "emirates.net.ae", "eim.ae",
})


def is_free_mail_domain(domain: str) -> bool:
    return (domain or "").strip().lower().rstrip(".") in FREE_MAIL_DOMAINS


def _with_lock_retry(fn, *args, **kwargs):
    """Run a DB write, retrying a "database is locked" error a couple of
    times (the web app and the scheduler share the SQLite file)."""
    for attempt in range(_LOCK_RETRIES):
        try:
            return fn(*args, **kwargs)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt == _LOCK_RETRIES - 1:
                raise
            time.sleep(_LOCK_RETRY_DELAY_S * (attempt + 1))

# VADER's compound score runs -1 (most negative) to +1 (most positive).
# 0.2 is VADER's own commonly-cited threshold for "clearly one direction,
# not just noise" — kept deliberately wide on the neutral band, since a
# wrong "positive"/"negative" label actively misleads a human deciding
# whether to bother following up, while "neutral" just means "go read it",
# which is what happened for every reply before this existed.
_SENTIMENT_POSITIVE_THRESHOLD = 0.2
_SENTIMENT_NEGATIVE_THRESHOLD = -0.2

_sentiment_analyzer = SentimentIntensityAnalyzer()

_MSGID_RE = re.compile(r"<[^<>@\s]+@[^<>\s]+>")

_AUTO_SUBJECT_PREFIXES = (
    "auto:", "automatic reply", "autoreply", "out of office", "out-of-office",
    "away from", "on vacation", "on leave", "vacation reply",
)

_BOUNCE_SENDERS = ("mailer-daemon", "postmaster", "no-reply@", "noreply@")
_BOUNCE_SUBJECT_MARKERS = (
    "undeliverable", "delivery status notification", "returned mail",
    "failure notice", "delivery has failed", "mail delivery failed",
    "undelivered mail returned",
)


def _extract_message_ids(value: str) -> list[str]:
    """Pull every RFC message-id out of an In-Reply-To or References header."""
    return _MSGID_RE.findall(value or "")


def is_auto_reply(headers: dict) -> bool:
    """
    True for out-of-office and other machine-generated replies.

    These must not count as engagement: an autoresponder proves the address is
    live, not that a human read anything, and treating one as a reply would
    inflate the only metric here that's supposed to be trustworthy.
    """
    auto_submitted = (headers.get("auto-submitted") or "").strip().lower()
    if auto_submitted and auto_submitted != "no":
        return True

    if headers.get("x-autoreply") or headers.get("x-autorespond"):
        return True

    precedence = (headers.get("precedence") or "").strip().lower()
    if precedence in ("bulk", "auto_reply", "junk", "list"):
        return True

    subject = (headers.get("subject") or "").strip().lower()
    # Strip a leading Re: so "Re: Automatic reply: ..." still matches.
    if subject.startswith("re:"):
        subject = subject[3:].strip()
    return subject.startswith(_AUTO_SUBJECT_PREFIXES)


def is_bounce(headers: dict) -> bool:
    """True for delivery-failure notifications."""
    sender = (headers.get("from") or "").lower()
    if any(marker in sender for marker in _BOUNCE_SENDERS):
        return True

    # An empty Return-Path is the RFC-mandated envelope sender for a DSN,
    # which is exactly what stops bounce notifications bouncing themselves.
    if (headers.get("return-path") or "").strip() in ("<>", ""):
        if "report" in (headers.get("content-type") or "").lower():
            return True

    subject = (headers.get("subject") or "").lower()
    return any(marker in subject for marker in _BOUNCE_SUBJECT_MARKERS)


_DSN_RECIPIENT_RE = re.compile(r"(?im)^(?:final|original)-recipient:\s*(?:rfc822\s*;)?\s*<?([^\s<>;]+@[^\s<>;]+)>?")
_DSN_ACTION_RE = re.compile(r"(?im)^action:\s*([a-z]+)")
_DSN_STATUS_RE = re.compile(r"(?im)^status:\s*([245])\.\d{1,3}\.\d{1,3}")
_DSN_IDS_RE = re.compile(r"(?im)^(?:message-id|in-reply-to|references):\s*(.+)$")
_DSN_TO_RE = re.compile(r"(?im)^to:\s*(.+)$")


def parse_dsn(text: str, headers: dict) -> dict:
    """
    What a delivery status notification says, from its body text (read with
    BODY.PEEK, never stored) and headers: the recipients that failed
    (Final-Recipient / Original-Recipient, X-Failed-Recipients), the
    Message-IDs and To addresses of the embedded original message, and
    whether it is a hard bounce (True: Action failed or a 5.x.x status;
    False: delayed / a 4.x.x status; None: cannot tell).

    `is_dsn` is False when nothing marks the message as a delivery report:
    no Action / Status / failed recipient in it, a sender that is not a mail
    system (mailer-daemon, postmaster) and a content type that is not
    multipart/report. The subject fallback ("delay", "warning") applies only
    to a real report; anything else is a normal message (a help desk's
    noreply@ "sorry for the delay" answer is a reply, not a delayed bounce).
    """
    text = text or ""
    recipients: list[str] = []
    for addr in _DSN_RECIPIENT_RE.findall(text):
        addr = addr.strip().lower()
        if addr not in recipients:
            recipients.append(addr)
    for addr in re.split(r"[,\s]+", headers.get("x-failed-recipients") or ""):
        addr = parseaddr(addr)[1].strip().lower()
        if "@" in addr and addr not in recipients:
            recipients.append(addr)
    message_ids: list[str] = []
    for value in _DSN_IDS_RE.findall(text):
        for mid in _extract_message_ids(value):
            if mid not in message_ids:
                message_ids.append(mid)
    to_addresses = []
    for value in _DSN_TO_RE.findall(text):
        for _name, addr in email.utils.getaddresses([value]):
            addr = (addr or "").strip().lower()
            if "@" in addr and addr not in to_addresses:
                to_addresses.append(addr)
    actions = {a.lower() for a in _DSN_ACTION_RE.findall(text)}
    statuses = set(_DSN_STATUS_RE.findall(text))
    sender = (headers.get("from") or "").lower()
    mail_system = "mailer-daemon" in sender or "postmaster" in sender
    report = "multipart/report" in (headers.get("content-type") or "").lower()
    is_dsn = True
    if "failed" in actions or "5" in statuses:
        hard = True
    elif actions & {"delayed", "relayed", "delivered", "expanded"} or "4" in statuses or "2" in statuses:
        hard = False
    elif mail_system or report:
        subject = (headers.get("subject") or "").lower()
        hard = False if ("delay" in subject or "warning" in subject) else None
    else:
        hard = None
        is_dsn = bool(recipients)
    return {"recipients": recipients, "message_ids": message_ids, "to_addresses": to_addresses, "hard": hard,
            "is_dsn": is_dsn}


def _match_dsn(dsn: dict, sent_by_msgid: dict, sent_by_address: dict) -> dict | None:
    """The send a bounce is about, from its DSN: the original Message-ID
    first, then the failed recipient, then the embedded To."""
    for mid in dsn["message_ids"]:
        if mid in sent_by_msgid:
            return sent_by_msgid[mid]
    for addr in dsn["recipients"] + dsn["to_addresses"]:
        if addr in sent_by_address:
            return sent_by_address[addr]
    return None


def _message_date(headers: dict) -> datetime | None:
    """The Date header as an aware UTC datetime, or None when missing or
    unreadable."""
    try:
        at = email.utils.parsedate_to_datetime(headers.get("date") or "")
    except (TypeError, ValueError, IndexError):
        return None
    if at is None:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


# A reply's Date can be off (a wrong clock or time zone on the sender's
# side), so a message dated up to this long before day 1 still counts.
DOMAIN_MATCH_DATE_GRACE = timedelta(hours=24)


def _sent_before(lead: dict, at: datetime | None) -> bool:
    """True when the lead's day 1 went out at or before `at` plus
    DOMAIN_MATCH_DATE_GRACE (always True when either time is unknown: a reply
    that cannot be dated still stops the touches)."""
    if at is None:
        return True
    try:
        sent = datetime.strptime(str(lead.get("touch1_sent_at") or "")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    return sent.replace(tzinfo=timezone.utc) <= at + DOMAIN_MATCH_DATE_GRACE


def _bounce_subject(matched: dict, dsn: dict) -> dict:
    """The send a bounce is recorded against. When the DSN names its failed
    recipients and the matched send's address is not one of them (a BCC or
    archive copy bounced), the bounce is about that other address: it is
    recorded for the first failed recipient and the send's lead is not
    marked bounced."""
    failed = dsn.get("recipients") or []
    target = (matched.get("target_email") or "").strip().lower()
    if not failed or target in failed:
        return matched
    return {"message_id": matched.get("message_id") or "", "target_email": failed[0]}


def _match_by_lead_domain(sender: str, at: datetime | None = None) -> dict | None:
    """An unthreaded reply from an outreach lead's company domain (never a
    free mail domain): the newest lead of that domain in its sequence, as a
    matched send. Only leads whose day 1 went out at or before the message's
    Date `at` plus DOMAIN_MATCH_DATE_GRACE count (mail written before day 1
    is not a reply to it). None when there is none."""
    domain = sender.rsplit("@", 1)[-1].strip().lower() if "@" in sender else ""
    if not domain or is_free_mail_domain(domain):
        return None
    from outreach import store as outreach_store

    leads = [lead for lead in outreach_store.find_sequence_leads_by_domain(domain) if _sent_before(lead, at)]
    if not leads:
        return None
    lead = leads[0]
    return {"target_email": lead.get("email") or "", "message_id": lead.get("touch1_message_id") or "",
            "domain_emails": [l.get("email") for l in leads if l.get("email")],
            "outreach_lead_id": lead.get("id")}


def _headers_from_raw(raw: bytes) -> dict:
    """Flatten a raw header block into a lowercase-keyed dict."""
    parsed = email.message_from_bytes(raw)
    return {key.lower(): str(value) for key, value in parsed.items()}


# Quoted-reply boilerplate that would otherwise dilute or invert the
# sentiment score with the ORIGINAL outbound email's own words being quoted
# back — a reply that says "No thanks" above a quoted copy of our own
# upbeat cold-email pitch must be scored on the "No thanks" line, not on
# the pitch. Deliberately simple line-prefix stripping rather than a full
# quote-parser; this only needs to be good enough to stop the two most
# common mail-client quoting conventions from swamping a short reply.
_QUOTE_LINE_PREFIXES = (">",)
_QUOTE_HEADER_MARKERS = ("on ", "wrote:", "-----original message-----", "from:")


def _strip_quoted_reply(body_text: str) -> str:
    """The new content a human actually typed, with quoted history dropped."""
    kept = []
    for line in (body_text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith(_QUOTE_LINE_PREFIXES):
            break
        lowered = stripped.lower()
        if lowered.startswith(_QUOTE_HEADER_MARKERS) and ("wrote" in lowered or lowered.startswith("from:")):
            break
        kept.append(line)
    return "\n".join(kept).strip()


# Lines where the quoted history of a reply starts (the snippet stops there):
# a ">" quote, Outlook's "-----Original Message-----" or underscore rule, a
# quoted "From:" header block, and the "On <date>, <name> wrote:" line, which
# Gmail often wraps onto two lines. A bare "--" is the signature delimiter.
_ORIGINAL_MESSAGE_RE = re.compile(r"^-{2,}\s*original message", re.IGNORECASE)
_UNDERSCORE_RULE_RE = re.compile(r"^_{8,}$")


def _quote_starts(lines: list[str], i: int) -> bool:
    stripped = lines[i].strip()
    lowered = stripped.lower()
    if stripped.startswith(">") or stripped == "--":
        return True
    if _ORIGINAL_MESSAGE_RE.match(stripped) or _UNDERSCORE_RULE_RE.match(stripped):
        return True
    if lowered.startswith("from:"):
        return True
    if lowered.startswith("on "):
        if "wrote:" in lowered:
            return True
        following = next((line.strip().lower() for line in lines[i + 1:] if line.strip()), "")
        if following.startswith("wrote:") or (following.endswith("wrote:") and len(following) < 120):
            return True
    return False


def _quoted_line(lines: list[str], i: int) -> bool:
    """A ">" quote or a line of the "On <date>, <name> wrote:" header (either
    line when Gmail wraps it): skipped while the reply's own text has not
    started yet (a bottom posted or inline reply)."""
    stripped = lines[i].strip()
    lowered = stripped.lower()
    if stripped.startswith(">"):
        return True
    if lowered.startswith("wrote:"):
        return True
    return lowered.startswith("on ") and _quote_starts(lines, i)


def _snippet(body_text) -> str:
    """
    What the inbox shows of a reply: the reply's own words up to where its
    quoted history starts (_quote_starts), HTML entities decoded, every run of
    whitespace collapsed to one space, cut to db.REPLY_SNIPPET_CHARS (280)
    characters. "" for an empty or unreadable body.

    Quoted lines before the reply's own text (a bottom posted reply, or an
    inline reply that starts with a quote) are skipped; the snippet stops at
    the first quote after its own text has started. An Outlook style
    original message block before any own text means there is none.
    """
    lines = str(body_text or "").splitlines()
    kept = []
    started = False
    for i in range(len(lines)):
        if not started:
            if not lines[i].strip() or _quoted_line(lines, i):
                continue
            if _quote_starts(lines, i):
                break
            started = True
        elif _quote_starts(lines, i):
            break
        kept.append(lines[i])
    text = html.unescape("\n".join(kept))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:db.REPLY_SNIPPET_CHARS].rstrip()


def _display_name(from_header: str) -> str:
    """The sender's display name from a From header (RFC 2047 encoded words
    decoded), or ""."""
    name = parseaddr(from_header or "")[0]
    try:
        name = str(make_header(decode_header(name)))
    except Exception:
        pass
    return re.sub(r"\s+", " ", name).strip().strip('"').strip()[:200]


def _message_from_text(headers: dict, raw: bytes) -> "email.message.Message":
    """Parse a BODY.PEEK[TEXT] fetch. The TEXT section carries no headers, so
    the message's own Content-Type (and Content-Transfer-Encoding) from the
    header fetch go in front: without them a multipart reply (most of them)
    would read as raw MIME boundaries and part headers."""
    content_type = re.sub(r"\s+", " ", headers.get("content-type") or "").strip()
    encoding = re.sub(r"\s+", " ", headers.get("content-transfer-encoding") or "").strip()
    if not content_type and not encoding:
        return email.message_from_bytes(raw)
    prefix = "MIME-Version: 1.0\r\n"
    if content_type:
        prefix += f"Content-Type: {content_type}\r\n"
    if encoding:
        # Also without a Content-Type (text/plain is the default), so a
        # base64 or quoted-printable body still decodes.
        prefix += f"Content-Transfer-Encoding: {encoding}\r\n"
    return email.message_from_bytes(prefix.encode("utf-8", errors="replace") + b"\r\n" + raw)


def _decode_part(part) -> str:
    """A part's decoded text. An unknown or bogus charset falls back to UTF-8
    with replacement characters instead of losing the body."""
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _plain_text_body(message: "email.message.Message") -> str:
    """
    Best-effort plain text from a possibly-multipart message.

    Prefers a real text/plain part; falls back to a crude tag-strip of
    text/html when that's all a client sent. Never raises — a body VADER
    can't score is exactly as safe as no body at all (see classify_sentiment).
    """
    try:
        if message.is_multipart():
            for part in message.walk():
                if part.get_content_type() == "text/plain" and not part.get_filename():
                    return _decode_part(part)
            for part in message.walk():
                if part.get_content_type() == "text/html" and not part.get_filename():
                    markup = _decode_part(part)
                    markup = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", markup)
                    markup = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", markup)
                    return re.sub(r"<[^>]+>", " ", markup)
            return ""
        return _decode_part(message)
    except Exception:
        return ""


# VADER's lexicon scores these as neutral-to-positive — "please" and
# "interested" read as politeness/engagement words to a general-purpose
# sentiment model, not as a decline. Empirically verified against this exact
# list: "Please take me off your list." and "No longer interested, thanks"
# both scored positive-or-neutral from VADER alone. Checked BEFORE VADER and
# forces "negative" outright. Deliberately broader than
# _UNSUBSCRIBE_PHRASES below — "not interested" is a clear no, but is NOT
# by itself a request to stop being contacted ever again, so it must not
# ALSO trigger the permanent suppression-list add that phrase does.
_NEGATIVE_INTENT_PHRASES = (
    "unsubscribe", "remove me", "take me off", "opt out", "opt-out",
    "stop emailing", "stop contacting", "don't contact", "do not contact",
    "don't email", "do not email", "no longer interested", "not interested",
    "no thanks", "not a fit", "no thank you",
)

# Narrower than _NEGATIVE_INTENT_PHRASES on purpose: an EXPLICIT request to
# stop being contacted, which is what actually warrants db.add_suppression
# (a hard, effectively permanent block) rather than just a negative
# sentiment label on this one reply. "Not interested" is a clear no but not
# a request never to be contacted about anything again — CAN-SPAM/GDPR-style
# unsubscribe handling is about honouring an EXPLICIT opt-out, not inferring
# a permanent block from mere lack of interest.
_UNSUBSCRIBE_PHRASES = (
    "unsubscribe", "remove me", "take me off", "opt out", "opt-out",
    "stop emailing", "stop contacting", "don't contact", "do not contact",
    "don't email", "do not email",
)


def is_unsubscribe_request(body_text: str) -> bool:
    """True if the reply's own words explicitly ask to stop being contacted."""
    text = _strip_quoted_reply(body_text).lower()
    return any(phrase in text for phrase in _UNSUBSCRIBE_PHRASES)


def _has_negative_intent(body_text: str) -> bool:
    """True for a clear decline, whether or not it's also an opt-out request."""
    text = _strip_quoted_reply(body_text).lower()
    return any(phrase in text for phrase in _NEGATIVE_INTENT_PHRASES)


def classify_sentiment(body_text: str) -> str:
    """
    "positive" / "negative" / "neutral" via VADER, entirely offline and
    local — no network call, no data leaves the process. Empty/unscoreable
    text returns "neutral" rather than a guess in either direction.
    """
    text = _strip_quoted_reply(body_text)
    if not text.strip():
        return "neutral"
    if _has_negative_intent(body_text):
        return "negative"
    try:
        compound = _sentiment_analyzer.polarity_scores(text)["compound"]
    except Exception as e:
        print(f"[Replies] Sentiment scoring failed (non-fatal): {e}")
        return "neutral"
    if compound >= _SENTIMENT_POSITIVE_THRESHOLD:
        return "positive"
    if compound <= _SENTIMENT_NEGATIVE_THRESHOLD:
        return "negative"
    return "neutral"


def _match_to_sent_email(headers: dict, sent_by_msgid: dict, sent_by_address: dict) -> dict | None:
    """
    Find which sent email a message is replying to.

    Threading headers first — that's an exact match and survives the
    recipient replying from a different address than the one we mailed. The
    sender-address fallback exists because plenty of mail clients (and most
    forwarded/rewritten replies) drop In-Reply-To entirely, and losing a real
    reply is worse than the small chance of crediting the wrong one.
    """
    candidates = _extract_message_ids(headers.get("in-reply-to", "")) + \
        _extract_message_ids(headers.get("references", ""))
    for candidate in candidates:
        if candidate in sent_by_msgid:
            return sent_by_msgid[candidate]

    sender = parseaddr(headers.get("from", ""))[1].lower()
    return sent_by_address.get(sender)


def _mark_replied_in_sheet(target_email: str, sentiment: str = "") -> None:
    """
    Best-effort: find this lead's row and set Status to "replied" (or
    "replied-{sentiment}") so run_followups stops sending it further
    follow-ups.

    A module-level function (not inlined in check_replies) so tests can
    monkeypatch it wholesale without needing real Sheets credentials — the
    real SheetsStorage() is only constructed here, at call time, never at
    import time. A Sheets API failure must not blow up the whole reply scan
    over one row it couldn't update; the reply itself is still logged to
    the local DB by the caller regardless of whether this succeeds.
    """
    if not target_email:
        return
    try:
        from storage.sheets import SheetsStorage

        sheets = SheetsStorage()
        row = sheets.find_row_by_email(target_email)
        if row:
            sheets.mark_replied(row, sentiment=sentiment)
        else:
            print(f"[Replies] {target_email} replied but has no row in the sheet — nothing to mark.")
    except Exception as e:
        print(f"[Replies] Could not mark {target_email} as replied in the sheet: {e}")


def _mark_outreach_lead(target_email: str, *, bounce: bool, auto: bool, hard: bool = True) -> None:
    """
    Outreach leads (outreach/store.py) follow replies directly: a genuine
    reply (including an opt out) stops every automated touch and tags the
    lead "Replied - Manual"; a hard bounce marks it bounced. An auto reply or
    a delayed delivery notice changes nothing. Raises when the write fails
    (after the lock retries): the scan counts it as a failed message and the
    mailbox is not reported as ok.
    """
    if not target_email or auto or (bounce and not hard):
        return
    from outreach import store as outreach_store

    if bounce:
        changed = _with_lock_retry(outreach_store.mark_bounced, target_email)
        label = "bounced"
    else:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        changed = _with_lock_retry(outreach_store.mark_replied, target_email, at=now)
        label = "Replied - Manual"
    if changed:
        print(f"[Replies] {changed} outreach lead(s) for {target_email} marked {label}.")


def _outreach_lead_id(matched: dict) -> int | None:
    """The outreach lead a matched send belongs to: the lead a domain match
    found, else the lead whose day 1 or day 4 is that History row. None for a
    send that is not an outreach touch (or when the lookup fails)."""
    if matched.get("outreach_lead_id") is not None:
        return matched["outreach_lead_id"]
    if matched.get("id") is None:
        return None
    try:
        from outreach import store as outreach_store

        return outreach_store.lead_id_for_history(matched["id"])
    except Exception as e:
        print(f"[Replies] Could not look up the outreach lead of a reply (non-fatal): {e}")
        return None


def _record_message(reply_message_id: str, matched: dict, sender: str, headers: dict, *, auto: bool,
                    bounce: bool, hard: bool, sentiment: str, snippet: str = "", mailbox: str = "") -> None:
    """Store one matched message and update its outreach leads. Raises when a
    write fails after the lock retries."""
    _with_lock_retry(
        db.log_reply,
        reply_message_id=reply_message_id,
        in_reply_to=matched.get("message_id") or "",
        from_email=sender,
        target_email=matched.get("target_email") or "",
        subject=(headers.get("subject") or "")[:300],
        is_auto=auto,
        is_bounce=bounce,
        # A delayed delivery notice is not a bounce for the follow-up
        # (db.has_bounce_for skips it); it is still counted as a bounce here.
        sentiment="delayed" if (bounce and not hard) else sentiment,
        from_name=_display_name(headers.get("from") or ""),
        snippet=snippet,
        mailbox=mailbox,
        outreach_lead_id=_outreach_lead_id(matched),
    )
    for address in matched.get("domain_emails") or [matched.get("target_email") or ""]:
        _mark_outreach_lead(address, bounce=bounce, auto=auto, hard=hard)


def _handle_reply_unsubscribe(target_email: str) -> None:
    """
    An explicit stop-contact request found in a reply's own words — add the
    permanent suppression-list entry, the same one the RFC 8058 one-click
    /unsubscribe link produces (app.py), and mark the Sheet row so a future
    re-scrape of the same business doesn't quietly re-add them as a fresh
    lead. Best-effort in both halves independently: a Sheets failure must
    not stop the (more important) local suppression-list write, and vice
    versa — this request must not go half-honoured over one system being
    briefly unavailable.
    """
    if not target_email:
        return
    try:
        db.add_suppression(target_email, "reply-opt-out")
    except Exception as e:
        print(f"[Replies] Could not add {target_email} to the suppression list: {e}")
    try:
        from storage.sheets import SheetsStorage

        sheets = SheetsStorage()
        row = sheets.find_row_by_email(target_email)
        if row:
            sheets.mark_unsubscribed(row)
    except Exception as e:
        print(f"[Replies] Could not mark {target_email} unsubscribed in the sheet: {e}")


def _mailboxes() -> list[dict]:
    """
    Every mailbox replies can land in, in scan order: the outreach mailbox
    (OUTREACH_IMAP_*) first, then the legacy IMAP_* one, where replies to the
    old main-domain sends still arrive. The legacy one is skipped when it is
    the same login as the outreach one. Contains passwords: internal only.
    """
    from emailer import outreach_config

    boxes = []
    outreach = outreach_config.imap_settings() if (config.OUTREACH_FROM_EMAIL or "").strip() else None
    if outreach:
        boxes.append({"label": "outreach", **outreach})
    if config.IMAP_HOST and config.IMAP_USER and config.IMAP_PASSWORD:
        legacy = {"label": "legacy", "host": config.IMAP_HOST, "user": config.IMAP_USER,
                  "password": config.IMAP_PASSWORD}
        same = outreach and (
            outreach["host"].strip().lower() == legacy["host"].strip().lower()
            and outreach["user"].strip().lower() == legacy["user"].strip().lower()
        )
        if not same:
            boxes.append(legacy)
    return boxes


def mailbox_labels() -> list[str]:
    """Labels of the configured reply mailboxes ("outreach", "legacy"), no secrets."""
    try:
        return [box["label"] for box in _mailboxes()]
    except Exception as e:
        print(f"[Replies] Could not read the mailbox settings: {e}")
        return []


def _since(label: str, days: int, incremental: bool, since_at_most: datetime | None = None) -> str:
    """The IMAP SINCE date for one mailbox: the full lookback, or with
    `incremental` the mailbox's last successful scan minus
    INCREMENTAL_MARGIN_DAYS (never further back than the full lookback).
    `since_at_most` (the follow-up passes its earliest due lead's day 1 send)
    caps it: the scan then starts no later than that time minus
    INCREMENTAL_MARGIN_DAYS, even if that is beyond the full lookback."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=days)
    if incremental:
        last = last_scan_at(label)
        if last is not None:
            start = max(start, last - timedelta(days=INCREMENTAL_MARGIN_DAYS))
    if since_at_most is not None:
        bound = since_at_most if since_at_most.tzinfo else since_at_most.replace(tzinfo=timezone.utc)
        start = min(start, bound.astimezone(timezone.utc) - timedelta(days=INCREMENTAL_MARGIN_DAYS))
    return start.strftime("%d-%b-%Y")


def check_replies(lookback_days: int | None = None, *, incremental: bool = False,
                  since_at_most: datetime | None = None) -> dict:
    """
    Scan every reply mailbox (see _mailboxes) and record anything matching a
    sent email.

    Returns a summary dict, with `mailboxes: {label: "ok" | "error: ..."}`.
    One mailbox failing does not stop the others; only when every mailbox
    failed does this raise. Safe to call repeatedly, since replies are stored
    keyed on their own Message-ID and re-recording one is a no-op.
    `since_at_most` bounds each mailbox's SINCE date (see _since).
    """
    boxes = _mailboxes()
    if not boxes:
        raise Exception(
            "Reply checking is not configured: set the outreach mailbox's "
            "OUTREACH_IMAP_HOST / OUTREACH_IMAP_USER / OUTREACH_IMAP_PASSWORD, or "
            "IMAP_HOST, IMAP_USER and IMAP_PASSWORD (the password must be an App "
            "Password, not the account password)."
        )

    days = lookback_days if lookback_days is not None else config.REPLY_LOOKBACK_DAYS
    since = _since("", days, False)

    sent = db.get_email_history()
    sent_by_msgid = {row["message_id"]: row for row in sent if row.get("message_id")}
    sent_by_address = {}
    for row in sent:
        address = (row.get("target_email") or "").strip().lower()
        # Newest-first ordering means the first row per address is the most
        # recent send, which is the one a reply almost certainly answers.
        if address and address not in sent_by_address:
            sent_by_address[address] = row

    from emailer import outreach_config

    outreach = outreach_config.identity()
    own_addresses = {
        parseaddr((a or "").strip())[1].strip().lower()
        for a in (
            config.FROM_EMAIL, config.REPLY_TO_EMAIL, config.BCC_EMAIL,
            outreach["from_email"], outreach["reply_to"],
            outreach["smtp_user"], outreach["imap_user"],
            *(box["user"] for box in boxes),
        )
        if a
    }
    own_addresses.discard("")

    summary = {"scanned": 0, "replies": 0, "auto_replies": 0, "bounces": 0, "unmatched": 0,
               "unsubscribe_requests": 0, "mailboxes": {}}

    # A reply can sit in both mailboxes (a forward, a shared alias). Recording
    # it twice would overwrite the first scan's sentiment with the second's.
    seen_ids: set = set()
    errors = []
    for box in boxes:
        try:
            box_since = _since(box["label"], days, incremental, since_at_most)
            _scan_mailbox(box, box_since, sent_by_msgid, sent_by_address, own_addresses, summary, seen_ids)
            summary["mailboxes"][box["label"]] = "ok"
            _record_scan_ok(box["label"])
        except Exception as e:
            text = str(e).replace(box["password"], "***") if box["password"] else str(e)
            print(f"[Replies] The {box['label']} mailbox could not be scanned: {text}")
            summary["mailboxes"][box["label"]] = f"error: {text}"[:300]
            errors.append(f"{box['label']}: {text}")

    if len(errors) == len(boxes):
        raise Exception("Reply check failed for every mailbox. " + " | ".join(errors))

    print(
        f"[Replies] Scanned {summary['scanned']} messages since {since}: "
        f"{summary['replies']} real replies, {summary['auto_replies']} auto-replies, "
        f"{summary['bounces']} bounces, {summary['unmatched']} unrelated. "
        f"Mailboxes: {summary['mailboxes']}"
    )
    return summary


def _record_scan_ok(label: str) -> None:
    try:
        db.set_setting(SCAN_KEY_PREFIX + label, datetime.now(timezone.utc).isoformat())
    except Exception as e:
        print(f"[Replies] Could not record the {label} scan time: {e}")


def last_scan_at(label: str) -> datetime | None:
    """When the `label` mailbox was last scanned without an error, or None."""
    try:
        value = db.get_setting(SCAN_KEY_PREFIX + label)
        if not value:
            return None
        at = datetime.fromisoformat(value)
        return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except Exception as e:
        print(f"[Replies] Could not read the {label} scan time: {e}")
        return None


def outreach_replies_fresh(max_age_hours: float = 6) -> bool:
    """
    True when follow-ups may rely on the reply data: the outreach mailbox was
    scanned successfully within `max_age_hours`. A failed scan never counts,
    so a broken IMAP login stops follow-ups instead of mailing someone whose
    reply was never read. True when no outreach sender is configured at all
    (nothing can be sent then anyway; the send guard refuses).
    """
    if not (config.OUTREACH_FROM_EMAIL or "").strip():
        return True
    at = last_scan_at("outreach")
    if at is None:
        return False
    return datetime.now(timezone.utc) - at <= timedelta(hours=max_age_hours)


def _scan_mailbox(box: dict, since: str, sent_by_msgid: dict, sent_by_address: dict,
                  own_addresses: set, summary: dict, seen_ids: set | None = None) -> None:
    """Scan one mailbox's INBOX (read only) into `summary`. Raises on a
    connection, login or search failure; a single bad message is skipped.
    TLS is verified and every socket operation times out, so one hung server
    cannot stall the scan (or the follow-ups waiting on it)."""
    seen_ids = set() if seen_ids is None else seen_ids
    connection = imaplib.IMAP4_SSL(
        box["host"], IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=IMAP_TIMEOUT_SECONDS,
    )
    try:
        connection.login(box["user"], box["password"])
        connection.select("INBOX", readonly=True)

        status, data = connection.search(None, f'(SINCE "{since}")')
        if status != "OK":
            raise Exception(f"IMAP search failed: {status}")

        message_numbers = data[0].split()
        summary["scanned"] += len(message_numbers)

        failed: list[str] = []
        for number in message_numbers:
            try:
                _handle_message(connection, number, sent_by_msgid, sent_by_address, own_addresses, summary,
                                seen_ids, mailbox=box.get("label") or "")
            except Exception as e:
                # Named by its sequence number and Message-ID, so a message
                # that fails on every scan (and keeps the mailbox not ok) can
                # be found in the mailbox.
                number_text = number.decode() if isinstance(number, bytes) else str(number)
                name = f"#{number_text}" + (f" {e.message_id}" if getattr(e, "message_id", "") else "")
                failed.append(name)
                print(f"[Replies] Message {name} in the {box.get('label')} mailbox could not be read or "
                      f"recorded: {e}")
        if failed:
            # Not an ok scan: a reply that was never recorded must not let a
            # follow-up go out (the scan time is not recorded either).
            names = ", ".join(failed[:5]) + (f" and {len(failed) - 5} more" if len(failed) > 5 else "")
            raise Exception(f"{len(failed)} message{'s' if len(failed) != 1 else ''} failed to be read or "
                            f"recorded: {names}")
    finally:
        try:
            connection.logout()
        except Exception:
            pass


def _pick_fetch(fetched, number):
    """The literal of the FETCH response for message `number` in an imaplib
    fetch result, or None. Unsolicited untagged responses for other messages
    (a FLAGS change, another FETCH) can sit in the same list and are skipped:
    only a tuple whose prefix starts with the requested number counts."""
    wanted = number.decode() if isinstance(number, bytes) else str(number)
    wanted = wanted.strip()
    for item in fetched or ():
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        prefix = item[0].decode("ascii", errors="replace") if isinstance(item[0], bytes) else str(item[0])
        if prefix.strip().split(" ", 1)[0] == wanted:
            return item[1]
    return None


class _MessageFailed(Exception):
    """A message that could not be read or recorded, with its Message-ID
    when the headers were read."""

    def __init__(self, message_id: str, cause: Exception):
        super().__init__(str(cause))
        self.message_id = message_id


def _fetch_text(connection, number) -> str:
    """The message body text (BODY.PEEK: nothing is marked read), "" when it
    cannot be read. Used for bounces (DSN parsing) and genuine replies."""
    try:
        status, fetched = connection.fetch(number, "(BODY.PEEK[TEXT])")
        raw = _pick_fetch(fetched, number) if status == "OK" else None
        if raw is not None:
            return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    except Exception as e:
        print(f"[Replies] Could not read a message body (non-fatal): {e}")
    return ""


def _handle_message(connection, number, sent_by_msgid: dict, sent_by_address: dict,
                    own_addresses: set, summary: dict, seen_ids: set | None = None, *,
                    mailbox: str = "") -> None:
    """Classify and record one message. Raises when the message cannot be
    fetched, parsed or recorded: the caller counts it and the mailbox scan is
    then not ok. A Message-ID already handled in this scan (the same reply in
    a second mailbox) is skipped; it is marked handled only once recorded."""
    status, fetched = connection.fetch(number, f"(BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})])")
    raw = _pick_fetch(fetched, number) if status == "OK" else None
    if raw is None:
        raise Exception(f"could not fetch message {number!r} ({status})")

    headers = _headers_from_raw(raw)
    reply_message_id = (headers.get("message-id") or "").strip()
    if reply_message_id and seen_ids is not None and reply_message_id in seen_ids:
        return
    try:
        _classify_and_record(connection, number, headers, reply_message_id, sent_by_msgid, sent_by_address,
                             own_addresses, summary, seen_ids, mailbox)
    except Exception as e:
        raise _MessageFailed(reply_message_id, e) from e


def _classify_and_record(connection, number, headers: dict, reply_message_id: str, sent_by_msgid: dict,
                         sent_by_address: dict, own_addresses: set, summary: dict, seen_ids: set | None,
                         mailbox: str) -> None:
    """The rest of _handle_message, once the headers are read."""
    sender = parseaddr(headers.get("from", ""))[1].lower()

    # Our own mail is never a reply. BCC_EMAIL copies of every send
    # land in this mailbox looking like they came from FROM_EMAIL,
    # and the sender-address fallback below would credit them to
    # any send that went to one of our own addresses.
    if sender and sender in own_addresses:
        summary["unmatched"] += 1
        return

    bounce = is_bounce(headers)
    auto = False if bounce else is_auto_reply(headers)

    matched = _match_to_sent_email(headers, sent_by_msgid, sent_by_address)
    hard = True
    if bounce:
        # A DSN rarely carries threading headers: the failed recipient and the
        # original Message-ID are in its body.
        dsn = parse_dsn(_fetch_text(connection, number), headers)
        if not dsn["is_dsn"]:
            # Looked like a bounce (a noreply@ sender, a subject word) but
            # nothing in it is a delivery report: a normal message.
            bounce = False
            auto = is_auto_reply(headers)
        else:
            if not matched:
                matched = _match_dsn(dsn, sent_by_msgid, sent_by_address)
            hard = dsn["hard"] is not False
            if matched:
                matched = _bounce_subject(matched, dsn)
    if not bounce and not auto and not matched:
        # No thread and an unknown address: someone else at the lead's company.
        matched = _match_by_lead_domain(sender, _message_date(headers))
    if not matched:
        summary["unmatched"] += 1
        return

    sentiment = ""
    snippet = ""
    if bounce:
        summary["bounces"] += 1
    elif auto:
        summary["auto_replies"] += 1
    else:
        summary["replies"] += 1
        body_text = ""

        # Second, separate fetch, only for a confirmed genuine reply. Still
        # BODY.PEEK: read only, nothing marked read. The body is used to
        # compute `sentiment` / an explicit opt out below and the stored
        # 280 character snippet; the rest of it is never stored.
        try:
            body_status, body_fetched = connection.fetch(number, "(BODY.PEEK[TEXT])")
            body_raw = _pick_fetch(body_fetched, number) if body_status == "OK" else None
            if body_raw is not None:
                message = _message_from_text(headers, body_raw)
                body_text = _plain_text_body(message)
                sentiment = classify_sentiment(body_text)
                snippet = _snippet(body_text)
        except Exception as e:
            print(f"[Replies] Could not read body for sentiment (non-fatal): {e}")

        target = matched.get("target_email") or sender
        if body_text and is_unsubscribe_request(body_text):
            # An EXPLICIT stop-contact request, not just a decline: a permanent
            # suppression-list entry, the same mechanism the RFC 8058
            # one-click /unsubscribe link uses. "No thanks" alone does not
            # reach this branch.
            summary["unsubscribe_requests"] = summary.get("unsubscribe_requests", 0) + 1
            _handle_reply_unsubscribe(target)
        else:
            # A genuine reply is a decision: mark it in the Sheet too, which
            # main.run_followups reads its skip list from.
            _mark_replied_in_sheet(target, sentiment=sentiment)

    _record_message(reply_message_id, matched, sender, headers, auto=auto, bounce=bounce, hard=hard,
                    sentiment=sentiment, snippet=snippet, mailbox=mailbox)
    if reply_message_id and seen_ids is not None:
        seen_ids.add(reply_message_id)
