"""Task 12: Replies inbox, weekly analytics table and the new reply badge
(frontend). No JS test runner in this repo, so these read the sources."""
import re
from pathlib import Path

from storage import db

SRC = Path(__file__).parent / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_badge_polls_unread_count_every_60s():
    app = _read("App.jsx")
    assert "/api/outreach/replies/unread-count" in app or "unreadReplyCount" in app
    api = _read("outreachApi.js")
    assert "/replies/unread-count" in api
    assert re.search(r"setInterval\([^;]*,\s*60000\)", app), "poll must run every 60000 ms"
    assert "clearInterval" in app
    # a toast when the count rises
    assert re.search(r"new repl", app, re.I)


def test_tag_options_match_backend_tags():
    panel = _read("RepliesPanel.jsx")
    block = re.search(r"TAG_OPTIONS\s*=\s*\[(.*?)\];", panel, re.S).group(1)
    values = re.findall(r"value:\s*'([a-z_]+)'", block)
    labels = re.findall(r"label:\s*'([^']+)'", block)
    assert tuple(values) == tuple(db.REPLY_TAGS)
    assert labels == [db.REPLY_TAG_LABELS[v] for v in db.REPLY_TAGS]
    # filter chips: All, Unread, Untagged, then the tags
    assert "'unread'" in panel and "'untagged'" in panel and "'all'" in panel


def test_unsubscribe_tag_confirms_first():
    panel = _read("RepliesPanel.jsx")
    handler = panel[panel.index("const changeTag"):]
    assert handler.index("window.confirm(") < handler.index("tagReply(")
    assert "unsubscribe" in handler[:handler.index("tagReply(")]
    assert re.search(r"removing the tag (later )?does not", panel, re.I)


def test_analytics_table_has_brief_columns():
    panel = _read("RepliesPanel.jsx")
    for col in ("Week", "Sent", "Open rate", "Replies", "Positive replies", "Meetings booked"):
        assert f">{col}<" in panel, col
    assert "Reply rate" in panel
    assert "above 10%" in panel
    assert "positive_reply_rate" in panel and "tracked_sends" in panel


def test_open_rate_shows_not_tracked_when_null():
    panel = _read("RepliesPanel.jsx")
    assert "not tracked" in panel
    assert re.search(r"open_rate\s*(==|===)\s*null|open_rate\s*==\s*null", panel)


def test_snippets_rendered_as_text_only():
    for name in ("RepliesPanel.jsx", "OutreachView.jsx"):
        assert "dangerouslySetInnerHTML" not in _read(name)


def test_outreach_view_has_replies_and_analytics_subtabs():
    view = _read("OutreachView.jsx")
    assert "RepliesPanel" in view and "AnalyticsTable" in view


def test_last_page_offset_is_clamped_and_pager_stays():
    panel = _read("RepliesPanel.jsx")
    assert "Math.max(0, (Math.ceil(d.total / PAGE) - 1) * PAGE)" in panel
    assert "d.total > 0 && offset >= d.total" in panel
    assert "offset > 0 || total > PAGE" in panel


def test_badge_poll_skips_hidden_tab_and_logs_failures():
    app = _read("App.jsx")
    assert "document.hidden" in app and "visibilitychange" in app
    assert "console.warn" in app[app.index("unreadReplyCount()"):app.index("unreadReplyCount()") + 400]


def test_first_poll_toasts_existing_unread():
    app = _read("App.jsx")
    assert "waiting in Outreach" in app


def test_batch_progress_visible_on_other_subtabs_and_analytics_refresh():
    view = _read("OutreachView.jsx")
    assert "tab !== 'leads'" in view and "progress?.running" in view[view.index("tab !== 'leads'"):]
    panel = _read("RepliesPanel.jsx")
    assert panel.count("Refresh") >= 2
    assert ">n/a<" in panel
