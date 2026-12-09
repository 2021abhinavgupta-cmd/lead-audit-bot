import asyncio
import os
import sys

from emailer import get_sender
from emailer import send_guard
from storage import db
from storage.sheets import SheetsStorage
from analyzer.visuals import generate_audit_screenshot

# email_history variant for sends from this script (counted by the caps).
SHEETS_APPROVED_VARIANT = "sheets-approved"

async def send_approved_emails():
    """
    Finds all leads in Google Sheets with Status="approved",
    sends the drafted email via SES, and marks them as "emailed".
    Does nothing (no Sheets read, no screenshots) while sending is paused.
    """
    if send_guard.is_paused():
        print("[SendApproved] Sending is paused; nothing to do.")
        return
    try:
        ses = get_sender()
        sheets = SheetsStorage()
    except Exception as e:
        print(f"Failed to initialize components: {e}")
        sys.exit(1)

    approved_leads = sheets.get_approved_leads()
    print(f"Found {len(approved_leads)} approved leads ready to send.")

    for lead in approved_leads:
        company = lead.get("Company", "Unknown Company")
        email = lead.get("Email", "")
        subject = lead.get("Email Subject", "")
        body = lead.get("Email Body", "")
        website = lead.get("Website", "")
        row_number = lead.get("row_number")

        if not email or not subject or not body:
            print(f"  Skipping {company} - missing email, subject, or body.")
            continue

        # A legacy route: it may only email someone who replied (unless
        # LEGACY_COLD_SENDS is on; never agriculture or textile). Checked
        # before the screenshots, so a refused lead costs nothing.
        try:
            send_guard.check_legacy_route(email)
        except send_guard.SendRefused as e:
            print(f"  Skipping {company} ({email}): {e.message}")
            continue

        print(f"  Sending email to {email} ({company})...")

        # Generate fresh screenshots for the email. All three captures are
        # attached (see BaseSender._build_initial_message) — this used to
        # keep only the desktop path and drop the mobile one on the floor,
        # which is the same two-call-sites-drift shape as the /api/audit vs
        # main.py bug in CLAUDE.md §8: whenever the screenshot plumbing gains
        # a parameter, every caller of send_email needs it, not just the
        # busiest one.
        image_path = None
        mobile_image_path = None
        closeup_image_path = None
        if website:
            image_path, _html_content, extra_audit_data = await generate_audit_screenshot(website, company)
            mobile_image_path = (extra_audit_data or {}).get("mobile_image_path")
            closeup_image_path = (extra_audit_data or {}).get("closeup_image_path")

        refused = None
        try:
            message_id = ses.send_email(
                email, subject, body,
                image_path=image_path, mobile_image_path=mobile_image_path,
                closeup_image_path=closeup_image_path,
            )
        except send_guard.SendRefused as e:
            # Paused, wrong From, or the weekly/daily cap: nothing was sent and
            # every later lead would be refused the same way, so stop here.
            refused, message_id = e, None
        success = bool(message_id)

        for path in (image_path, mobile_image_path, closeup_image_path):
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass

        if refused is not None:
            print(f"  [STOPPED] Not sent to {company}: send refused ({refused.code}): {refused.message}")
            break

        if success:
            # The history row is what the weekly and daily caps count. A
            # logging error must not hide that the email went out.
            try:
                db.log_email(
                    company, website, email, getattr(ses, "from_email", "") or "",
                    subject, body, message_id=message_id, variant=SHEETS_APPROVED_VARIANT,
                )
            except Exception as e:
                print(f"  [WARN] Sent to {company} but could not log the send: {e}")
            sheets.update_status(row_number, "emailed")
            sheets.set_message_id(row_number, message_id)
            print(f"  [SUCCESS] Emailed {company}")
        else:
            sheets.update_status(row_number, "failed_error")
            print(f"  [FAILED] Could not send to {company}")

if __name__ == "__main__":
    asyncio.run(send_approved_emails())
