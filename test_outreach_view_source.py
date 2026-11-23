"""Task 11: the Outreach tab (frontend). No JS test runner in this repo, so
these read the component sources (same approach as test_audit_recovery.py
and test_import_view_reaudit_confirm.py)."""
import re
from pathlib import Path

SRC = Path(__file__).parent / "frontend" / "src"
VIEW_FILES = ("OutreachView.jsx", "OutreachLeadDrawer.jsx", "OutreachAuditEditor.jsx", "outreachApi.js",
              "outreachUi.js", "OutreachScreenshots.jsx", "outreachNext.js")


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _all_outreach_sources() -> dict:
    return {name: _read(name) for name in VIEW_FILES}


def _function_body(src: str, start_marker: str) -> str:
    """The text of a function from its marker to the matching closing brace."""
    start = src.index(start_marker)
    open_at = src.index("{", start + len(start_marker) - 1)
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after {start_marker!r}")


# ---------------------------------------------------------------- entry points

def test_nav_has_outreach_tab_and_renders_view():
    app = _read("App.jsx")
    assert re.search(r"^import OutreachView from '\./OutreachView(\.jsx)?';$", app, re.M)
    assert "setCurrentView('outreach')" in app
    assert "currentView === 'outreach' && <OutreachView" in app
    assert re.search(r"^\s+outreach: \{\n\s+title: ", app, re.M), "HELP_CONTENT has an outreach entry"


def test_add_to_outreach_button_on_instagram_result():
    app = _read("App.jsx")
    body = _function_body(app, "const addToOutreach = async (")
    assert "createLead(" in body and "auto_snapshot" in body
    assert "source:" in body
    # shown on the Instagram block of renderSocialAuditResult (Social and Full Audit)
    result = _function_body(app, "const renderSocialAuditResult = (biz, view) =>")
    assert "Add to outreach" in result and "platform === 'instagram'" in result
    assert "addToOutreach(" in result
    api = _read("outreachApi.js")
    assert re.search(r"export (async )?function createLead\(", api) or "export const createLead" in api
    assert "`${BASE}/leads`" in api


def test_full_audit_marks_its_source():
    app = _read("App.jsx")
    assert "source: 'full_audit'" in app and "source: 'social'" in app


def test_import_view_has_send_to_outreach():
    src = _read("ImportView.jsx")
    assert "Send to outreach" in src
    assert "createFromImport(" in src
    assert "include_archived" in src, "an archived filter on the import list"
    api = _read("outreachApi.js")
    assert "/leads/from-import" in api and "import_lead_ids" in api


# ---------------------------------------------------------------- batch send

def test_send_batch_disabled_unless_single_geography_and_all_queued():
    view = _read("OutreachView.jsx")
    m = re.search(r"const canSendBatch = ([^;]+);", view)
    assert m, "OutreachView defines canSendBatch"
    expr = m.group(1)
    assert "geography" in expr and "allQueued" in expr and "!batchRunning" in expr
    assert "status === 'queued'" in view
    guide = _read("OutreachGuide.jsx")
    assert "canSend={canSendBatch}" in view and "disabled={!canSend}" in guide
    # the batch is the queued leads of the one chosen geography
    assert "l.geography === geography" in view


def test_batch_progress_polls_and_stops_on_unmount():
    view = _read("OutreachView.jsx")
    assert re.search(r"setInterval\([^,]+, (3000|4000|5000)\)", view)
    assert "clearInterval(" in view
    assert "cancelBatch(" in view
    assert "weekly" in view and "remaining" in view


def test_send_errors_use_describe_send_error():
    sources = _all_outreach_sources()
    for name in ("OutreachView.jsx", "OutreachLeadDrawer.jsx"):
        src = sources[name]
        for call in ("startBatch(", "runFollowups(", "retryLead(", "cancelBatch("):
            for m in re.finditer(re.escape(call), src):
                if src[max(0, m.start() - 16):m.start()].rstrip().endswith(("function", "import {", ",")):
                    continue
                tail = src[m.end():]
                catch = tail.find("catch (")
                if catch < 0:
                    continue
                block = tail[catch:catch + 300]
                assert "describeSendError(" in block, f"{name}: the catch after {call} must use describeSendError"
    api = sources["outreachApi.js"]
    body = _function_body(api, "export function describeSendError(")
    assert "SEND_ERROR_HINT[code]" in body and "status === 423" in body and "status === 429" in body
    body += api[api.index("const SEND_ERROR_HINT = {"):api.index("export function describeSendError(")]
    for code in ("423", "sending_paused", "weekly_cap", "daily_cap", "mixed_geography", "batch_running",
                 "outreach_not_ready"):
        assert code in body


# ---------------------------------------------------------------- lead and audit editor

def test_audit_editor_posts_put_audit_and_shows_problems_from_422():
    editor = _read("OutreachAuditEditor.jsx")
    assert "putAudit(" in editor
    assert "status === 422" in editor and ".problems" in editor
    assert "brand_observation" in editor and "35" in editor, "observation word limit shown"
    assert "MAX_FINDINGS = 8" in editor
    for field in ("label", "detail", "why", "fix", "severity"):
        assert f"'{field}'" in editor or f"{field}:" in editor
    api = _read("outreachApi.js")
    assert "axios.put(`${BASE}/leads/${id}/audit`" in api


def test_audit_editor_is_read_only_for_leads_in_sequence():
    editor = _read("OutreachAuditEditor.jsx")
    for status in ("sending_1", "sent_1", "sending_2"):
        assert f"'{status}'" in editor
    assert "readOnly" in editor


def test_screenshots_are_fetched_with_the_api_key_not_a_public_url():
    sources = _all_outreach_sources()
    api = sources["outreachApi.js"]
    body = _function_body(api, "export async function screenshotBlobUrl(")
    assert "responseType: 'blob'" in body and "URL.createObjectURL" in body
    pdf = _function_body(api, "export async function pdfBlobUrl(")
    assert "responseType: 'blob'" in pdf
    for name, src in sources.items():
        assert not re.search(r"src=\{?[`'\"]/api/", src), f"{name} points an <img> at an API url"
    upload = _function_body(api, "export async function uploadScreenshot(")
    assert "readAsBase64(" in upload and "SCREENSHOT_TYPES" in upload and "SCREENSHOT_MAX_BYTES" in upload
    assert "new FileReader()" in api and "readAsDataURL" in api
    assert "5 * 1024 * 1024" in api and "image/png" in api and "image/jpeg" in api


def test_retry_needs_the_confirm_checkbox_and_resolve_needs_typed_text():
    drawer = _read("OutreachLeadDrawer.jsx")
    assert "confirm_not_sent" in drawer or "confirmNotSent" in drawer
    assert "type=\"checkbox\"" in drawer
    api = _read("outreachApi.js")
    assert "confirm_not_sent: !!confirmNotSent" in api
    assert "/resolve-delivery" in api and "confirm_text" in api
    assert "NOT SENT" in drawer


def test_archive_off_target_previews_and_archives_only_ticked_items():
    view = _read("OutreachView.jsx")
    api = _read("outreachApi.js")
    assert "dry_run: true" in api and "dry_run: false" in api
    assert ".matched" in view, "the matched word is shown per lead"
    body = _function_body(view, "const confirmArchive = async (")
    assert "archiveOffTarget(" in body and "ticked" in body


def test_followups_panel_has_run_now_and_last_run():
    view = _read("OutreachView.jsx")
    assert "runFollowups(" in view and "followupsLastRun(" in view
    assert "outside_hours" in view and "busy" in view


# ---------------------------------------------------------------- safety of rendered text

def test_no_dashes_in_user_facing_copy_strings_written_in_outreach_view():
    dashes = re.compile("[‐-―−]")
    for name, src in _all_outreach_sources().items():
        assert not dashes.search(src), f"{name} has a dash character in its copy"
        assert "dangerouslySetInnerHTML" not in src, f"{name} renders HTML"
        assert "innerHTML" not in src
    # the view shows server rendered copy; it never writes an email itself
    for name, src in _all_outreach_sources().items():
        assert not re.search(r"\b(subject_1|body_1|subject_2|body_2)\s*:", src), \
            f"{name} must not send email copy to the server"


def test_rendered_copy_is_shown_as_plain_text():
    drawer = _read("OutreachLeadDrawer.jsx")
    assert "lead.body_1" in drawer and "lead.body_2" in drawer
    assert "whiteSpace: 'pre-wrap'" in drawer
    assert "wordCount(" in drawer


# ---------------------------------------------------------------- review fixes (round 1)

def test_day4_doubt_says_which_touch_and_never_offers_retry():
    drawer = _read("OutreachLeadDrawer.jsx")
    assert "const day4Doubt = !!lead.touch2_due_at" in drawer
    assert "day 4 follow-up" in drawer and "ends the sequence" in drawer
    # a lead with a day 1 on record is never emailed again: no Retry button
    assert "const dayOneOnRecord = !!(lead.touch1_history_id || lead.touch1_message_id)" in drawer
    assert "!dayOneOnRecord" in drawer
    assert "known_sent" in drawer


def test_rows_and_dialogs_work_from_the_keyboard():
    view = _read("OutreachView.jsx")
    drawer = _read("OutreachLeadDrawer.jsx")
    ui = _read("outreachUi.js")
    guide = _read("OutreachGuide.jsx")
    assert view.count("tabIndex={0}") >= 1, "follow-up rows are focusable"
    assert "onRowKey(" in view
    # a lead card has a real button for its name and one for its action, plus a labelled checkbox
    assert "aria-label={`Open ${name}`}" in guide and "aria-label={`Include ${name} in the send`}" in guide
    body = _function_body(ui, "export function onRowKey(")
    assert "'Enter'" in body and "' '" in body
    for src in (view, drawer):
        assert 'role="dialog"' in src and 'aria-modal="true"' in src and "useDialog(" in src
    hook = _function_body(ui, "export function useDialog(")
    assert "'Escape'" in hook and ".focus()" in hook and "document.activeElement" in hook


def test_batch_respects_the_daily_remaining_too():
    view = _read("OutreachView.jsx")
    assert "sending?.daily" in view and "Math.min(" in view
    assert re.search(r"const sendsLeft = ", view)
    assert "batchLeads.length <= sendsLeft" in view


def test_a_stale_pdf_link_is_dropped_when_the_pdf_changes():
    drawer = _read("OutreachLeadDrawer.jsx")
    assert "pdfShaRef" in drawer and "setPdfUrl('')" in drawer


def test_day4_preview_follows_the_attach_flag():
    drawer = _read("OutreachLeadDrawer.jsx")
    assert "meta?.followup_attach_pdf === false" in drawer and "meta?.day4_pdf_line" in drawer


def test_sending_on_banner_text_is_readable():
    banner = _read("SendingBanner.jsx")
    assert "color: '#d1fae5'" not in banner
    assert "#065f46" in banner


def test_retry_refusal_is_not_said_twice():
    api = _read("outreachApi.js")
    hints = api[api.index("const SEND_ERROR_HINT = {"):api.index("export function describeSendError(")]
    # the server message already says these; a hint would repeat it
    for code in ("queue_blocked", "missing_variables", "not_failed", "may_have_been_sent"):
        assert f"{code}:" not in hints


# ---------------------------------------------------------------- plain language flow (2026-11-23)

def test_lead_panel_is_one_numbered_flow_with_the_edit_forms_folded():
    drawer = _read("OutreachLeadDrawer.jsx")
    order = [drawer.index(t) for t in ("What happens next", 'title="The lead"', 'title="The audit (what we found)"',
                                       'title="The emails (exactly what they will receive)"', 'title="Send"')]
    assert order == sorted(order), "banner, then 1 The lead, 2 The audit, 3 The emails, 4 Send"
    for n in (1, 2, 3, 4):
        assert f"<Section n={{{n}}}" in drawer
    # the editable forms are folded (closed by default), so the audit summary, the
    # emails and the PDF are what the panel shows
    assert "useState({ details: false, audit: false, tech: false })" in drawer
    assert drawer.index("<OutreachAuditEditor") > drawer.index("<Disclosure dark")
    assert 'title="Edit details"' in drawer and "'Edit the audit'" in drawer and "Details (exact values" in drawer
    assert "<iframe" in drawer and "pdfBlobUrl(" in drawer, "the PDF is shown, not only linked"
    assert "nextStep(" in drawer and "TONES" in drawer


def test_plain_words_replace_the_jargon():
    view = _read("OutreachView.jsx")
    drawer = _read("OutreachLeadDrawer.jsx")
    for src in (view, drawer):
        assert "Unqueue" not in src and "> Queue\n" not in src and "Send a batch" not in src
        assert "Choose one geography" not in src
    assert "Make emails" in drawer and "Back to draft" in drawer and "Ready to send" in drawer
    guide = _read("OutreachGuide.jsx")
    assert "Send the first emails" in guide and "Choose one country" in guide and "Choose all" in guide
    assert "<HowItWorks />" in view and "How this works" in view
    assert "follow-up 4 days later" in view
    assert "<LeadCard" in view and "<ProgressStrip" in view


def test_screenshots_list_has_thumbnails_finding_and_delete():
    shots = _read("OutreachScreenshots.jsx")
    assert "deleteScreenshot(" in shots and "window.confirm(" in shots
    assert "<Thumb " in shots and "screenshotBlobUrl(" in shots
    assert "Shown under" in shots and "uploadScreenshot(" in shots
    api = _read("outreachApi.js")
    assert "axios.delete(`${BASE}/leads/${id}/audit/screenshots/${encodeURIComponent(name)}`)" in api
    editor = _read("OutreachAuditEditor.jsx")
    assert "uploadScreenshot" not in editor, "screenshots live in one place"
