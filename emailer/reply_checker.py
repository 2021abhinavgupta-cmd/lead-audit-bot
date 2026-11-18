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

- **Headers only.** Messages are fetched with BODY.PEEK so scanning never
  marks anything as read in a mailbox a human also uses, and only headers are
  pulled — enough to identify and match a reply, not enough to show its text.
  Read the actual reply in your inbox.
- **Bounces are counted, not acted on.** Identifying *which address* bounced
  means parsing the delivery-status part of the message body, which this
  doesn't fetch. So a bounce is reported as "there are N of these, go look"
  rather than silently added to the suppression list — auto-suppressing on a
  guess would permanently block a real lead.

A third limit was relaxed 2026-08-10: **the body is now fetched, but only
for messages already confirmed to be a genuine, matched, non-auto reply** —
bounces, auto-replies, and unmatched mail never trigger the second fetch.
Still `BODY.PEEK`, so nothing is ever marked read, and the body is used for
exactly one purpose (a local, offline VADER sentiment score) and then
discarded — never stored, never sent anywhere external. This exists so a
follow-up sequence can tell "replied, sounds interested" apart from
"replied, said no" without a human re-reading every thread by hand.
"""

import email
import imaplib
import re
import ssl
from datetime import datetime, timedelta, timezone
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
    "AUTO-SUBMITTED PRECEDENCE X-AUTOREPLY X-AUTORESPOND CONTENT-TYPE RETURN-PATH"
)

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
                    charset = part.get_content_charset() or "utf-8"
                    return part.get_payload(decode=True).decode(charset, errors="replace")
            for part in message.walk():
                if part.get_content_type() == "text/html" and not part.get_filename():
                    charset = part.get_content_charset() or "utf-8"
                    html = part.get_payload(decode=True).decode(charset, errors="replace")
                    return re.sub(r"<[^>]+>", " ", html)
            return ""
        charset = message.get_content_charset() or "utf-8"
        payload = message.get_payload(decode=True)
        return payload.decode(charset, errors="replace") if payload else ""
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


def _mark_outreach_lead(target_email: str, *, bounce: bool, auto: bool) -> None:
    """
    Outreach leads (outreach/store.py) follow replies directly: a genuine
    reply (including an opt out) stops every automated touch and tags the
    lead "Replied - Manual"; a bounce marks it bounced. An auto reply changes
    nothing (the follow-up still goes). Best effort: a failure here never
    stops the scan, and the follow-up re-checks email_replies before sending.
    """
    if not target_email or auto:
        return
    try:
        from outreach import store as outreach_store

        if bounce:
            changed = outreach_store.mark_bounced(target_email)
            label = "bounced"
        else:
            now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            changed = outreach_store.mark_replied(target_email, at=now)
            label = "Replied - Manual"
        if changed:
            print(f"[Replies] {changed} outreach lead(s) for {target_email} marked {label}.")
    except Exception as e:
        print(f"[Replies] Could not update the outreach lead for {target_email}: {e}")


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


def check_replies(lookback_days: int | None = None) -> dict:
    """
    Scan every reply mailbox (see _mailboxes) and record anything matching a
    sent email.

    Returns a summary dict, with `mailboxes: {label: "ok" | "error: ..."}`.
    One mailbox failing does not stop the others; only when every mailbox
    failed does this raise. Safe to call repeatedly, since replies are stored
    keyed on their own Message-ID and re-recording one is a no-op.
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
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")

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
            _scan_mailbox(box, since, sent_by_msgid, sent_by_address, own_addresses, summary, seen_ids)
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

        for number in message_numbers:
            _handle_message(connection, number, sent_by_msgid, sent_by_address, own_addresses, summary,
                            seen_ids)
    finally:
        try:
            connection.logout()
        except Exception:
            pass


def _handle_message(connection, number, sent_by_msgid: dict, sent_by_address: dict,
                    own_addresses: set, summary: dict, seen_ids: set | None = None) -> None:
    """Classify and record one message. A message that cannot be parsed is
    skipped with a log line rather than aborting the mailbox scan. A
    Message-ID already handled in this scan (the same reply in a second
    mailbox) is skipped."""
    try:
        status, fetched = connection.fetch(number, f"(BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})])")
        if status != "OK" or not fetched or not isinstance(fetched[0], tuple):
            return

        headers = _headers_from_raw(fetched[0][1])
        reply_message_id = (headers.get("message-id") or "").strip()
        if reply_message_id and seen_ids is not None:
            if reply_message_id in seen_ids:
                return
            seen_ids.add(reply_message_id)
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
        if not matched:
            summary["unmatched"] += 1
            return

        sentiment = ""
        if bounce:
            summary["bounces"] += 1
        elif auto:
            summary["auto_replies"] += 1
        else:
            summary["replies"] += 1
            body_text = ""

            # Second, separate fetch — deliberately only reached for
            # a confirmed genuine reply, never for bounces/auto-
            # replies/unmatched mail. Still BODY.PEEK: read-only,
            # nothing marked read. The body is used only to compute
            # `sentiment`/an explicit opt-out below and is never
            # stored or retained.
            try:
                body_status, body_fetched = connection.fetch(number, "(BODY.PEEK[TEXT])")
                if body_status == "OK" and body_fetched and isinstance(body_fetched[0], tuple):
                    message = email.message_from_bytes(body_fetched[0][1])
                    body_text = _plain_text_body(message)
                    sentiment = classify_sentiment(body_text)
            except Exception as e:
                print(f"[Replies] Could not read body for sentiment (non-fatal): {e}")

            target = matched.get("target_email") or sender
            if body_text and is_unsubscribe_request(body_text):
                # An EXPLICIT stop-contact request, not just a
                # decline — this is what actually warrants a
                # permanent suppression-list entry (see
                # _UNSUBSCRIBE_PHRASES), the same mechanism the
                # RFC 8058 one-click /unsubscribe link uses. Replying
                # "no thanks" alone does not reach this branch.
                summary["unsubscribe_requests"] = summary.get("unsubscribe_requests", 0) + 1
                _handle_reply_unsubscribe(target)
            else:
                # A genuine reply, not a bounce or an auto-responder,
                # is a decision — mark it in the Sheet, not just this
                # local table, because run_followups() (main.py)
                # reads its skip list from the Sheet's own Status
                # column and has no visibility into email_replies at
                # all. Without this, nothing stopped a follow-up
                # going out to someone who already said yes or no.
                _mark_replied_in_sheet(target, sentiment=sentiment)

        db.log_reply(
            reply_message_id=reply_message_id,
            in_reply_to=matched.get("message_id") or "",
            from_email=sender,
            target_email=matched.get("target_email") or "",
            subject=(headers.get("subject") or "")[:300],
            is_auto=auto,
            is_bounce=bounce,
            sentiment=sentiment,
        )
        _mark_outreach_lead(matched.get("target_email") or "", bounce=bounce, auto=auto)
    except Exception as e:
        print(f"[Replies] Skipped a message that could not be parsed: {e}")
