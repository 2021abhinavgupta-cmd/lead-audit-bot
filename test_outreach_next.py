"""frontend/src/outreachNext.js: the plain "what happens next" for a lead.

No JS test runner in this repo. When node is installed the pure module is
imported and run on real cases; the source checks run either way."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).parent / "frontend" / "src"
MODULE = SRC / "outreachNext.js"

CASES = {
    "needs_audit": ({"status": "ready", "instagram_handle": "glow"}, {"blockers": ["No manual audit yet (D5: the automatic audit is only a first filter)."]}),
    "needs_handle": ({"status": "needs_research", "instagram_handle": ""}, {}),
    "audit_done": ({"status": "ready", "instagram_handle": "glow", "has_manual_audit": True}, {"blockers": []}),
    "audit_done_row": ({"status": "ready", "instagram_handle": "glow", "has_manual_audit": True, "email": "a@b.in"}, {}),
    "no_email_row": ({"status": "ready", "instagram_handle": "glow", "has_manual_audit": True, "email": ""}, {}),
    "blocked": ({"status": "ready", "instagram_handle": "glow"}, {"hasAudit": True, "blockers": ["No email address."]}),
    "blocked_setup": ({"status": "ready", "instagram_handle": "glow"}, {"hasAudit": True, "blockers": [
        "The outreach mailbox is not set up, so the PDF would have no contact address."]}),
    "queued": ({"status": "queued", "instagram_handle": "glow"}, {"hasAudit": True, "blockers": [], "geographyLabel": "India"}),
    "queued_hold": ({"status": "queued", "instagram_handle": "glow"}, {"hasAudit": True, "blockers": [], "sending": {"paused": True}}),
    "queued_locked": ({"status": "queued", "instagram_handle": "glow"}, {"hasAudit": True, "blockers": [],
                      "sending": {"paused": False, "prep_lock": {"on": True, "until_hhmm_ist": "14:30"}}}),
    "waiting_followup": ({"status": "sent_1", "touch1_sent_at": "2026-11-16 04:30:00", "touch2_due_at": "2026-11-19 04:30:00"}, {}),
    "replied": ({"status": "replied_manual"}, {}),
    "inactive": ({"status": "inactive"}, {}),
    "bounced": ({"status": "bounced"}, {}),
    "check_delivery": ({"status": "check_delivery", "touch2_due_at": "2026-11-19 04:30:00"}, {}),
    "failed": ({"status": "failed", "last_error": "SMTP said no."}, {}),
    "failed_final": ({"status": "failed", "touch1_message_id": "<x@y>"}, {}),
    "archived": ({"status": "ready", "archived_at": "2026-11-17 10:00:00"}, {}),
    "too_big": ({"status": "ready", "instagram_handle": "glow", "has_manual_audit": True, "revenue_band": "over_50cr"}, {"blockers": ["Too big for cold email (over 50 Cr): contact on LinkedIn instead."]}),
    "too_big_row": ({"status": "ready", "instagram_handle": "glow", "revenue_band": "over_50cr"}, {}),
    "auditing": ({"status": "ready", "instagram_handle": "glow"}, {"liveRunning": True}),
}

SCRIPT = """
import { nextStep, rowStrip, plainReason, splitReasons } from %s;
const cases = %s;
const out = {};
for (const [name, [lead, opts]] of Object.entries(cases)) out[name] = nextStep(lead, opts);
out.__row = rowStrip({ status: 'ready', instagram_handle: 'glow' });
out.__score = plainReason('The score is 3; at least 4 is needed.');
out.__copy = plainReason('Day 1 copy: it has a dash.');
out.__unknown = plainReason('Something new from the server.');
out.__split = splitReasons(['No manual audit yet (D5).', 'No email address.',
  'The outreach mailbox is not set up, so the PDF would have no contact address.', "The lead is 'sent_1'; only a ready lead can be queued."]);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def results():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = SCRIPT % (json.dumps(MODULE.as_uri()), json.dumps(CASES))
    proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True,
                          timeout=60, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("name", [n for n in CASES if not n.endswith("_row") and n != "queued_locked"])
def test_each_state_has_its_own_key(results, name):
    assert results[name]["key"] == name


def test_one_primary_action_per_state(results):
    want = {
        "needs_audit": "audit", "needs_handle": "fix", "audit_done": "queue", "blocked": "fix",
        "queued": "send", "queued_hold": "read", "check_delivery": "resolve", "failed": "retry",
        "archived": "unarchive", "replied": "reply",
    }
    for name, action in want.items():
        assert results[name]["action"]["id"] == action, name
    for name in ("waiting_followup", "inactive", "bounced", "failed_final", "blocked_setup", "auditing", "too_big"):
        assert results[name]["action"] is None, name


def test_titles_say_what_is_happening_in_plain_words(results):
    assert results["needs_audit"]["title"] == "Needs audit"
    assert "website and Instagram" in results["needs_audit"]["text"]
    assert results["audit_done"]["title"] == "Audit done: press Make emails"
    assert results["audit_done"]["action"]["label"] == "Make emails"
    assert results["queued"]["title"] == "Emails ready: read them, then send"
    assert "India" in results["queued"]["text"]
    assert results["waiting_followup"]["title"].startswith("Waiting for the follow-up on ")
    assert results["replied"]["title"] == "Replied: answer by hand"
    assert results["blocked"]["title"] == "Cannot make the emails yet"
    assert "email address" in results["blocked"]["text"]
    assert "paused" in results["queued_hold"]["text"]
    assert "14:30" in results["queued_locked"]["text"]
    assert "SMTP said no." in results["failed"]["text"]
    assert "follow-up" in results["check_delivery"]["text"]


def test_setup_reasons_are_kept_apart_from_lead_reasons(results):
    assert results["blocked_setup"]["setup"] and not results["blocked_setup"]["reasons"]
    split = results["__split"]
    assert split["lead"] == ["There is no email address: type it in the box below."]
    assert len(split["setup"]) == 1 and "set up" in split["setup"][0]
    # no audit is the audit step itself, and a status is said by the status
    assert all("audit" not in r.lower() for r in split["lead"])


def test_row_strip_and_reasons(results):
    assert results["__row"] == {"tone": "todo", "text": "Needs audit"}
    assert results["audit_done_row"]["key"] == "audit_done" and results["audit_done_row"]["action"]["id"] == "queue"
    assert results["no_email_row"]["title"] == "Needs an email address"
    assert results["__score"].startswith("The lead scores 3 of 5 and needs at least 4")
    assert results["__copy"] == "The first email breaks a writing rule: it has a dash."
    assert results["__unknown"] == "Something new from the server."


def test_over_50cr_says_it_in_plain_words_on_the_panel_and_the_row(results):
    assert results["too_big"]["title"] == "Too big for cold email: contact on LinkedIn instead"
    assert results["too_big"]["tone"] == "stop"
    assert results["too_big_row"]["key"] == "too_big"
    assert "LinkedIn" in results["too_big_row"]["text"]


def test_new_blockers_are_put_in_plain_words(results):
    src = MODULE.read_text(encoding="utf-8")
    assert "Too big for cold email: contact on LinkedIn instead." in src
    assert "shared inbox" in src and "No person is named" in src


def test_module_is_pure_and_used_by_the_panel_and_the_rows():
    src = MODULE.read_text(encoding="utf-8")
    assert "import " not in src.split("export function whenText")[0], "no imports: pure module"
    for word in ("axios", "react", "fetch(", "localStorage"):
        assert word not in src
    drawer = (SRC / "OutreachLeadDrawer.jsx").read_text(encoding="utf-8")
    view = (SRC / "OutreachView.jsx").read_text(encoding="utf-8")
    assert "nextStep(" in drawer and "What happens next" in drawer
    guide = (SRC / "OutreachGuide.jsx").read_text(encoding="utf-8")
    assert "cardAction(" in guide and "statusSentence(" in guide and "<LeadCard" in view
