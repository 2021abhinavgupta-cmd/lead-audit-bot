"""Look a lead up from its own website (outreach/lookup.py). Fills only empty
Instagram handle and email; nothing is audited, queued or sent."""
import asyncio

import pytest

from import_test_support import use_temp_db
from outreach import lookup, service, store


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)


def _lead(**over):
    fields = {"company": "Glow Co", "website": "https://glow.in", "geography": "india"}
    fields.update(over)
    return store.create_lead(fields)


def _run(lead_id, handle="glowco", email="hello@glow.in"):
    async def handles(site):
        return {"instagram": f"https://www.instagram.com/{handle}/" if handle else ""}
    return asyncio.run(lookup.lookup(lead_id, find_handles=handles, find_email=lambda site: email))


def test_fills_a_missing_handle_and_email_and_the_lead_becomes_ready(env):
    lead_id = _lead()
    out = _run(lead_id)
    assert out["found"] == {"instagram_handle": "glowco", "email": "hello@glow.in"}
    saved = store.get_lead(lead_id)
    assert (saved["instagram_handle"], saved["email"], saved["status"]) == ("glowco", "hello@glow.in", "ready")


def test_never_overwrites_what_is_already_there(env):
    lead_id = _lead(instagram_handle="mine", email="me@glow.in")
    out = _run(lead_id, handle="other", email="other@glow.in")
    assert out["found"] == {}
    saved = store.get_lead(lead_id)
    assert (saved["instagram_handle"], saved["email"]) == ("mine", "me@glow.in")


def test_nothing_found_says_so_in_plain_words(env):
    lead_id = _lead()
    out = _run(lead_id, handle="", email="")
    assert out["found"] == {}
    assert out["message"] == "Their website shows no Instagram link or email address."


def test_a_handle_already_used_by_another_lead_is_not_taken(env):
    _lead(company="Other", website="https://other.in", instagram_handle="glowco")
    lead_id = _lead()
    assert "instagram_handle" not in _run(lead_id)["found"]


def test_no_website_is_a_clear_error(env):
    lead_id = _lead(website="")
    with pytest.raises(service.FlowError) as err:
        _run(lead_id)
    assert err.value.detail["code"] == "no_website"


@pytest.mark.parametrize("fake", ["john@company.com", "name@example.com", "user@domain.com", "abc@sentry.io"])
def test_template_placeholder_emails_are_never_saved(env, fake):
    lead_id = _lead()
    assert "email" not in _run(lead_id, email=fake)["found"]
    assert not store.get_lead(lead_id).get("email")


def test_an_address_another_lead_already_uses_is_reported_not_called_missing(env):
    _lead(company="Emoha", website="https://emoha.com", instagram_handle="emoha", email="hello@glow.in")
    lead_id = _lead(instagram_handle="glowco2")
    out = _run(lead_id, handle="", email="hello@glow.in")
    assert out["found"] == {}
    assert "Emoha" in out["message"] and "already uses" in out["message"]
