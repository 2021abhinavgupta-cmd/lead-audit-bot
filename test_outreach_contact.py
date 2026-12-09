"""Contact search and company size in the hand audit (2026-11-23): validation,
storage, the apply rule onto the lead, and the queue blockers they add."""
import pytest

import app as app_module
from outreach import audits, contact, store
from storage import db
from test_outreach_routes import (TODAY, _audit, _blockers, _create, _save_audit, _set, env)  # noqa: F401

FOUND = {"name": "Meera Shah", "role": "Co-founder", "email": "meera@glowco.in",
         "email_source_url": "https://glowco.in/about", "linkedin_url": "https://www.linkedin.com/in/meerashah",
         "notes": "Listed on the about page."}


def _put(client, lead_id, **over):
    return client.put(f"/api/outreach/leads/{lead_id}/audit", json=_audit(**over))


# ---------------------------------------------------------------- helpers

@pytest.mark.parametrize("email,generic", [
    ("help@brand.in", True), ("Info@brand.in", True), ("support@brand.in", True), ("hello@brand.in", True),
    ("contact@brand.in", True), ("info+sales@brand.in", True), ("meera@brand.in", False),
    ("meera.shah@brand.in", False),
])
def test_generic_inbox_detection(email, generic):
    assert contact.is_generic_email(email) is generic


def test_placeholder_addresses(monkeypatch):
    monkeypatch.setattr(app_module.config, "OUTREACH_TEST_EMAILS", "me@test.example, @mine.in", raising=False)
    assert contact.is_placeholder_email("x@example.com")
    assert contact.is_placeholder_email("ME@test.example") and contact.is_placeholder_email("a@mine.in")
    assert not contact.is_placeholder_email("founder@glowco.in") and not contact.is_placeholder_email("")


# ---------------------------------------------------------------- validation

def test_contact_is_stored_and_flagged_not_generic(env):
    lead = _create(env, email="", contact_name="")
    r = _put(env, lead["id"], contact=FOUND, company_size={
        "band": "under_5cr", "evidence": "Team of 12", "source_url": "https://www.linkedin.com/company/glowco"})
    assert r.status_code == 200, r.text
    saved = audits.get_audits(lead["id"])["manual"]
    assert saved["contact"]["email"] == "meera@glowco.in" and saved["contact"]["generic"] is False
    assert saved["company_size"]["band"] == "under_5cr"


@pytest.mark.parametrize("bad,field", [
    ({"email": "meera@glowco.in"}, "email_source_url"),
    ({**FOUND, "email": "not an email"}, "contact.email"),
    ({**FOUND, "email_source_url": "glowco.in/about"}, "email_source_url"),
    ({**FOUND, "linkedin_url": "https://example.com/in/x"}, "linkedin_url"),
    ({**FOUND, "name": "Meera​ Shah"}, "hidden characters"),
    ({**FOUND, "role": "Founder \U0001F680"}, "emoji"),
    ({**FOUND, "guess": "x"}, "guess"),
])
def test_contact_rules_refuse_and_save_nothing(env, bad, field):
    lead = _create(env)
    r = _put(env, lead["id"], contact=bad)
    assert r.status_code == 422, r.text
    assert field in r.text
    assert audits.get_audits(lead["id"])["manual"] is None


def test_generic_inbox_is_recorded_as_generic_and_not_applied(env):
    lead = _create(env, email="", contact_name="")
    r = _put(env, lead["id"], contact={"email": "info@glowco.in", "email_source_url": "https://glowco.in/contact"})
    assert r.status_code == 200 and r.json()["applied"]["contact"] is False
    assert audits.get_audits(lead["id"])["manual"]["contact"]["generic"] is True
    assert store.get_lead(lead["id"])["email"] is None


def test_company_size_needs_evidence_for_a_band(env):
    lead = _create(env)
    assert _put(env, lead["id"], company_size={"band": "over_50cr"}).status_code == 422
    assert _put(env, lead["id"], company_size={"band": "unknown"}).status_code == 200
    assert _put(env, lead["id"], company_size={"band": "huge", "evidence": "x"}).status_code == 422


def test_an_edit_without_contact_keeps_it_and_an_empty_object_clears_it(env):
    lead = _create(env)
    _put(env, lead["id"], contact=FOUND, company_size={"band": "5_50cr", "evidence": "Series A, 80 staff"})
    _save_audit(env, lead["id"])  # the editor saves the audit text only
    saved = audits.get_audits(lead["id"])["manual"]
    assert saved["contact"]["name"] == "Meera Shah" and saved["company_size"]["band"] == "5_50cr"
    _put(env, lead["id"], contact={})
    assert audits.get_audits(lead["id"])["manual"]["contact"] == {}


# ---------------------------------------------------------------- apply rule

def test_contact_fills_an_empty_lead(env):
    lead = _create(env, email="", contact_name="")
    r = _put(env, lead["id"], contact=FOUND)
    assert r.json()["applied"]["contact"] is True
    got = store.get_lead(lead["id"])
    assert (got["email"], got["contact_name"], got["contact_role"]) == ("meera@glowco.in", "Meera Shah", "Co-founder")


def test_contact_replaces_a_placeholder_address(env, monkeypatch):
    monkeypatch.setattr(app_module.config, "OUTREACH_TEST_EMAILS", "me@test.example", raising=False)
    lead = _create(env, email="me@test.example", contact_name="Test")
    assert _put(env, lead["id"], contact=FOUND).json()["applied"]["contact"] is True
    assert store.get_lead(lead["id"])["email"] == "meera@glowco.in"


def test_contact_never_overwrites_an_address_the_owner_typed(env):
    lead = _create(env)  # founder@glowco.in, Asha Rao
    applied = _put(env, lead["id"], contact=FOUND).json()["applied"]
    assert applied["contact"] is False and applied["contact_skipped"] == "lead_has_email"
    got = store.get_lead(lead["id"])
    assert got["email"] == "founder@glowco.in" and got["contact_name"] == "Asha Rao"


def test_contact_skipped_when_suppressed_or_another_lead_has_it(env):
    lead = _create(env, email="", contact_name="")
    db.add_suppression("meera@glowco.in")
    assert _put(env, lead["id"], contact=FOUND).json()["applied"]["contact_skipped"] == "suppressed"
    other = _create(env, email="", contact_name="", instagram_handle="otherbrand")
    twin = _create(env, email="a@x.in", instagram_handle="twinbrand")
    _set(twin["id"], email="dup@glowco.in")
    r = _put(env, other["id"], contact={**FOUND, "email": "dup@glowco.in"})
    assert r.json()["applied"]["contact_skipped"] == "duplicate"


def test_company_size_fills_only_an_unknown_band(env):
    lead = _create(env, revenue_band="unknown")
    r = _put(env, lead["id"], company_size={"band": "over_50cr", "evidence": "Listed company, 900 staff"})
    assert r.json()["applied"]["revenue_band"] is True
    assert store.get_lead(lead["id"])["revenue_band"] == "over_50cr"
    typed = _create(env, email="b@b.in", instagram_handle="bbrand", revenue_band="under_5cr")
    r = _put(env, typed["id"], company_size={"band": "5_50cr", "evidence": "80 staff"})
    assert r.json()["applied"]["revenue_band"] is False
    assert store.get_lead(typed["id"])["revenue_band"] == "under_5cr"


# ---------------------------------------------------------------- blockers

def test_over_50cr_lead_is_refused_with_plain_words(env):
    lead = _create(env, revenue_band="unknown")
    _put(env, lead["id"], company_size={"band": "over_50cr", "evidence": "Listed company, 900 staff"})
    assert "Too big for cold email" in _blockers(env, lead["id"])


def test_generic_inbox_only_warns_but_a_missing_name_on_a_personal_address_blocks(env):
    lead = _create(env, email="help@glowco.in")
    _save_audit(env, lead["id"])
    assert env.post(f"/api/outreach/leads/{lead['id']}/queue").status_code == 200  # a warning only
    named = _create(env, email="x@glowco.in", instagram_handle="nameless", contact_name="")
    _save_audit(env, named["id"])
    assert "No named contact" in _blockers(env, named["id"])


def test_allow_no_name_tick_lets_a_nameless_lead_through(env):
    lead = _create(env, email="x@glowco.in", contact_name="")
    _save_audit(env, lead["id"])
    assert env.patch(f"/api/outreach/leads/{lead['id']}", json={"allow_no_name": True}).status_code == 200
    assert env.post(f"/api/outreach/leads/{lead['id']}/queue").status_code == 200
    generic = _create(env, email="info@glowco.in", instagram_handle="gen", allow_no_name=True)
    _save_audit(env, generic["id"])
    assert env.post(f"/api/outreach/leads/{generic['id']}/queue").status_code == 200


# ------------------------------------------------ website only audit finds the Instagram page

def test_audit_fills_the_handle_of_a_lead_that_has_none_and_makes_it_ready(env):
    lead = store.create_lead({"company": "Loop", "website": "https://loophealth.com", "geography": "india",
                              "industry": "healthcare_aesthetics"})
    assert store.get_lead(lead)["status"] == "needs_research"
    r = _put(env, lead, instagram_handle="https://www.instagram.com/loophealthindia/")
    assert r.status_code == 200, r.text
    saved = store.get_lead(lead)
    assert saved["instagram_handle"] == "loophealthindia" and saved["status"] == "ready"
    assert r.json()["applied"]["instagram_handle"] is True


def test_audit_never_replaces_an_existing_handle_or_takes_one_another_lead_has(env):
    mine = _create(env)  # has a handle
    r = _put(env, mine["id"], instagram_handle="someoneelse")
    assert r.status_code == 200 and store.get_lead(mine["id"])["instagram_handle"] == mine["instagram_handle"]
    other = store.create_lead({"company": "X", "website": "https://x.in", "geography": "india"})
    r = _put(env, other, instagram_handle=mine["instagram_handle"])
    assert r.status_code == 200 and not store.get_lead(other).get("instagram_handle")


def test_a_bad_handle_in_the_audit_is_refused(env):
    lead = store.create_lead({"company": "X", "website": "https://x.in", "geography": "india"})
    assert _put(env, lead, instagram_handle="https://example.com/not-instagram").status_code == 422


def test_audit_fills_a_missing_website_but_never_replaces_one(env):
    bare = store.create_lead({"company": "MMGA", "geography": "india"})
    r = _put(env, bare, website="https://mmga.agency", instagram_handle="mmga.agency")
    assert r.status_code == 200, r.text
    saved = store.get_lead(bare)
    assert saved["website"] == "https://mmga.agency" and saved["instagram_handle"] == "mmga.agency"
    has = store.create_lead({"company": "Y", "website": "https://y.in", "geography": "india"})
    assert _put(env, has, website="https://other.in").status_code == 200
    assert store.get_lead(has)["website"] == "https://y.in"
    assert _put(env, has, website="not a link").status_code == 422
