"""
A suggested brand_observation for a lead, built from its automatic Instagram
audit. Pure, no AI, no network.

Owner rule D5 keeps the observation a hand written note: this is only a
starting point the operator edits (or replaces) in the audit editor before
saving. It never reaches an email by itself; the manual audit save runs the
full copy rules on whatever the operator keeps.

Every phrase is a lowercase clause that reads after "Looked at <brand>'s
Instagram earlier:" (docs/outreach-brief.md section 04), carries no digits
(so it can never quote a number the auditor did not record), and is checked
against outreach/rules.py before it is offered. A phrase that breaks a rule is
simply not suggested.
"""
from outreach import rules

# Keyed by analyzer/social_audit.py issue labels (and the one audience
# quality outreach label). Ordered roughly by how concrete the hook is.
PHRASES: dict[str, str] = {
    "Link in bio is broken":
        "the link in your bio does not open, so people tapping it to shop land on an error page",
    "Inactive account":
        "the page has gone quiet lately, so anyone checking it before they buy sees an account that looks paused",
    "No link in the bio":
        "there is no clickable link in the bio, so someone ready to buy has no direct way to your site",
    "Posting has slowed":
        "posts have slowed down recently, so the page drops out of followers' feeds between updates",
    "Not using short video":
        "the recent grid is all photos with no reels, and reels are where new people find brands like yours right now",
    "Uneven posting schedule":
        "posts come in bursts with long quiet gaps in between, so followers see you a lot and then not at all",
    "No call to action in the bio":
        "the bio never tells a visitor what to do next, like order, book or send a message",
    "Low engagement":
        "posts are getting fewer likes and comments than an account your size usually does",
    "Posts are not reaching the audience":
        "likes look low for the size of your following, which usually means posts are not reaching your followers",
    "Link in bio is a link list page":
        "the bio link opens a list of links instead of your own site, which adds an extra tap before anyone can buy",
    "Link in bio skips the website":
        "the bio link goes somewhere other than your website, so shoppers never land on your own store",
    "Captions never ask for action":
        "none of the recent captions ask people to order, book or message, so interested followers just scroll on",
    "Many posts have no caption":
        "many recent posts go out without a caption, so nothing tells people what they are looking at or how to buy",
    "Bio does not say what or where":
        "the bio does not quite say what you offer or where you are, so new visitors have to guess",
    "Thin or empty bio":
        "the bio is very short, so a new visitor does not get a clear reason to follow or buy",
    "Very few comments":
        "the posts get very few comments, so there is not much conversation happening on the page",
}

_SEVERITY = {"high": 0, "medium": 1, "low": 2}
MAX_WORDS = 35  # outreach/audits.py MAX_OBSERVATION_WORDS


def _clean(phrase: str) -> str:
    if len(phrase.split()) > MAX_WORDS:
        return ""
    if rules.text_problems(phrase, field="brand_observation", allowed=set()):
        return ""
    return phrase


def suggest_observation(findings) -> dict:
    """{"text": str, "from_label": str} for the most severe finding that has
    a phrase, or {"text": "", "from_label": ""} when none does. `findings` is
    a list of {"severity", "label", ...} dicts (the auto audit's findings or
    the snapshot's issues); order within a severity is kept."""
    items = [f for f in (findings or []) if isinstance(f, dict)]
    ranked = sorted(enumerate(items), key=lambda p: (_SEVERITY.get(p[1].get("severity"), 3), p[0]))
    for _, finding in ranked:
        label = str(finding.get("label") or "").strip()
        text = _clean(PHRASES.get(label, ""))
        if text:
            return {"text": text, "from_label": label}
    return {"text": "", "from_label": ""}
