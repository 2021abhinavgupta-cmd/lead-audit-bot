"""The guided four step Review & send screen (2026-11-23): the pure helpers in
frontend/src/outreachNext.js (run in node when it is installed) and source
checks for the components that use them."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).parent / "frontend" / "src"
MODULE = SRC / "outreachNext.js"

SCRIPT = """
import * as m from %s;
const L = (status, extra = {}) => ({ status, ...extra });
const leads = [
  L('needs_research'), L('ready'), L('ready'), L('queued'), L('queued'), L('queued'), L('sent_1'), L('sending_1'),
  L('failed'), L('replied_manual'), L('inactive'), L('ready', { archived_at: '2026-11-20 10:00:00' }),
];
const out = {};
out.counts = m.stageCounts(leads);
out.stageOf = leads.map((l) => m.stageOf(l));
out.fitGood = m.fitLabel(4); out.fitWeak = m.fitLabel(3); out.fitMin = m.fitLabel(2, 2);
out.contact = [m.contactLine({ contact_name: 'Asha Rao', contact_role: 'Founder' }), m.contactLine({ contact_name: ' ' }), m.contactLine(null)];
out.sentence = m.statusSentence({ status: 'queued', instagram_handle: 'g' }, {});
out.actions = {
  audit: m.cardAction({ status: 'ready', instagram_handle: 'g' }),
  queued: m.cardAction({ status: 'queued', instagram_handle: 'g' }),
  fix: m.cardAction({ status: 'ready', instagram_handle: 'g', has_manual_audit: true, email: '' }),
  make: m.cardAction({ status: 'ready', instagram_handle: 'g', has_manual_audit: true, email: 'a@b.in' }),
  sent: m.cardAction({ status: 'sent_1' }),
  replied: m.cardAction({ status: 'replied_manual' }),
  check: m.cardAction({ status: 'check_delivery' }),
  archived: m.cardAction({ status: 'ready', archived_at: 'x' }),
  inactive: m.cardAction({ status: 'inactive' }),
};
out.generic = [m.isGenericEmail('info@x.in'), m.isGenericEmail('Help+a@x.in'), m.isGenericEmail('asha@x.in')];
out.genericRow = m.nextStep({ status: 'ready', instagram_handle: 'g', has_manual_audit: true, email: 'info@glow.in' }, { blockers: null }).title;
out.missing = {
  none: m.missingFields({ instagram_handle: 'g', email: 'a@b.in' }, []),
  email: m.missingFields({ instagram_handle: 'g', email: '' }, ['No email address.']),
  generic: m.missingFields({ instagram_handle: 'g', email: 'info@x.in' }, ['Email goes to a generic inbox (info@x.in): find a named contact.']),
  name: m.missingFields({ instagram_handle: 'g', email: 'a@b.in' }, ['No named contact: add the founder.']),
  handle: m.missingFields({ instagram_handle: '', email: 'a@b.in' }, []),
};
out.sections = ['needs_handle', 'blocked', 'needs_audit', 'audit_done', 'queued', 'waiting_followup', 'replied'].map((k) => m.currentSection(k));
out.setupAll = m.setupChecklist({ paused: true, unpause_blockers: [], outreach: { from_email: 'a@o.example' } }).map((i) => [i.key, i.done]);
out.setupSome = m.setupChecklist({ paused: true, outreach: { from_email: 'a@o.example' }, unpause_blockers: [
  'The outreach mailbox needs IMAP settings (OUTREACH_IMAP_HOST).', 'The running app sends as x@main.com, not the outreach address a@o.example. Restart the app so it picks up the OUTREACH_* settings.',
  'Something nobody planned for.'] }).map((i) => [i.key, i.done, i.detail ? 1 : 0]);
out.setupNone = m.setupChecklist(null);
out.send = [
  m.sendSummary({ count: 3, country: 'India', weeklyRemaining: 27, cap: 30, sendsLeft: 25 }),
  m.sendSummary({ count: 1, country: '', weeklyRemaining: 2, cap: 30, sendsLeft: 0 }),
];
out.order = m.sortForList([L('replied_manual'), L('ready'), L('queued'), L('failed'), L('sent_1')]).map((l) => l.status);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def r():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = SCRIPT % json.dumps(MODULE.as_uri())
    proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_leads_are_counted_into_the_four_steps(r):
    c = r["counts"]
    assert (c["find"], c["check"], c["review"], c["send"]) == (1, 2, 3, 2)
    assert c["attention"] == 1 and c["replied"] == 1 and c["finished"] == 1
    assert c["archived"] == 1 and c["all"] == 11, "an archived lead only counts as archived"
    assert r["stageOf"][-1] == "archived"


def test_fit_and_contact_words(r):
    assert r["fitGood"] == {"good": True, "text": "Good fit"}
    assert r["fitWeak"]["text"] == "Weak fit" and r["fitMin"]["good"] is True
    assert r["contact"][0] == {"has": True, "text": "Asha Rao, Founder"}
    assert r["contact"][1] == {"has": False, "text": "No contact yet"} and r["contact"][2]["has"] is False


def test_one_card_action_per_lead(r):
    a = r["actions"]
    assert a["audit"]["id"] == "audit" and a["audit"]["label"] == "Audit this lead"
    assert a["queued"]["id"] == "send" and a["queued"]["label"] == "Read the emails"
    assert a["fix"]["id"] == "fix" and a["make"]["id"] == "queue" and a["make"]["label"] == "Make emails"
    assert a["sent"]["id"] == "open" and a["sent"]["label"] == "See details"
    assert a["replied"]["label"] == "Open Replies" and a["check"]["label"] == "Check delivery"
    assert a["archived"]["label"] == "Unarchive" and a["inactive"]["id"] == "open"
    assert "ready" in r["sentence"].lower()


def test_a_shared_inbox_is_caught_on_the_list_row_too(r):
    assert r["generic"] == [True, True, False]
    assert r["genericRow"] == "Audit done: make the emails"


def test_inline_fix_fields_follow_the_reasons(r):
    m = r["missing"]
    assert m["none"] == [] and m["email"] == ["email"]
    assert m["generic"] == ["email", "contact_name"] and m["name"] == ["contact_name"] and m["handle"] == ["website", "instagram_handle"]


def test_current_section_of_the_panel(r):
    assert r["sections"] == [1, 1, 2, 3, 3, 4, 4]


def test_setup_checklist_says_what_is_done_and_missing(r):
    keys = [k for k, _ in r["setupAll"]]
    assert keys == ["address", "login", "inbox", "restart", "test", "resume"]
    assert all(done for k, done in r["setupAll"] if k not in ("test", "resume"))
    some = {k: [done, detail] for k, done, detail in r["setupSome"]}
    assert some["address"][0] and some["login"][0]
    assert some["inbox"] == [False, 1] and some["restart"] == [False, 1]
    assert some["other0"] == [False, 0], "an unknown problem is still listed"
    assert r["setupNone"] == []


def test_send_sentence_is_plain(r):
    assert r["send"][0] == ("Send first email to 3 leads in India now. Follow-ups go automatically 4 days later "
                            "if there is no reply. 27 of 30 sends left this week.")
    assert r["send"][1].startswith("Send first email to 1 lead now.") and "Only 0 can go" in r["send"][1]


def test_cards_are_listed_with_what_needs_you_first(r):
    assert r["order"] == ["queued", "failed", "ready", "sent_1", "replied_manual"]


def test_the_module_stays_pure():
    src = MODULE.read_text(encoding="utf-8")
    assert "from 'react'" not in src and "localStorage" not in src and "fetch(" not in src


def test_view_uses_strip_cards_send_card_and_empty_states():
    view = (SRC / "OutreachView.jsx").read_text(encoding="utf-8")
    guide = (SRC / "OutreachGuide.jsx").read_text(encoding="utf-8")
    assert "<ProgressStrip" in view and "More filters and tools" in view and "CHIPS" not in view
    assert "No leads yet. Go to Find leads in the menu" in view.replace("<b>", "").replace("</b>", "")
    assert "or add one by hand below" in view
    assert "How this page works" in view and "<Tour" in view
    # one confirm button, no checkbox on the send card, no browser confirm box
    assert "window.confirm" not in view[view.index("const sendBatch"):view.index("const stopBatch")]
    send_card = guide[guide.index("export function SendCard"):guide.index("// ---------------------------------------------------------------- inline fixes")]
    assert "type=\"checkbox\"" not in send_card and "sendSummary(" in send_card and "<SetupChecklist" in send_card


def test_tour_is_shown_once_with_guarded_storage_and_can_be_dismissed():
    ui = (SRC / "outreachUi.js").read_text(encoding="utf-8")
    body = ui[ui.index("export function tourSeen"):]
    assert body.count("try {") == 2 and body.count("catch") == 2
    guide = (SRC / "OutreachGuide.jsx").read_text(encoding="utf-8")
    assert "const TOUR = [" in guide and guide.count("target:") == 4
    assert "'Escape'" in guide and 'aria-label="Close the tour"' in guide and "markTourSeen()" in guide
    assert "tourSeen()" in (SRC / "OutreachView.jsx").read_text(encoding="utf-8")


def test_panel_shows_only_the_current_step_open_and_fixes_inline():
    drawer = (SRC / "OutreachLeadDrawer.jsx").read_text(encoding="utf-8")
    assert "aria-expanded={open}" in drawer and "hidden={!open}" in drawer, "folded steps stay mounted"
    assert "currentSection(step.key)" in drawer and "sectionOpen(" in drawer
    assert drawer.count("<Section n={") == 4 and "summary=" in drawer
    assert "<InlineFix" in drawer and "missingFields(" in drawer
    assert "fontSize: 17" in drawer, "the main button is large"
    assert "useState({ details: false, audit: false, tech: false })" in drawer, "the edit forms stay folded"
    assert "Choose it for sending" in drawer
