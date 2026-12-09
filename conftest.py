"""Shared test setup."""
import sys

import pytest

import config

# The machine's real AI switch (env / .env), read before any test patches it.
_REAL_AI_CALLS_ENABLED = getattr(config, "AI_CALLS_ENABLED", False) is True


@pytest.fixture(autouse=True)
def _ai_switch_for_tests(request, monkeypatch):
    # AI_CALLS_ENABLED defaults off (owner decision D8). The suite's AI paths
    # are mocked, so they run with the switch on; test_ai_switch.py turns it
    # off again to test the off state. Tests marked live_ai make real, paid
    # provider calls: they follow the machine's real switch and are skipped
    # (with this reason) while it is off, never run as if AI were allowed.
    live = request.node.get_closest_marker("live_ai")
    if live and not _REAL_AI_CALLS_ENABLED:
        pytest.skip("live AI test: AI_CALLS_ENABLED is off; set AI_CALLS_ENABLED=true to run it")
    monkeypatch.setattr(config, "AI_CALLS_ENABLED", True, raising=False)
    if live:
        return  # the machine's real keys and clients, for the real calls
    # Everyone else: no real key reaches a provider. Tests that need a key (a
    # fake one, with a mocked SDK) set it themselves.
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setattr(config, name, None, raising=False)
    # Long lived objects built at import may already hold a client made from
    # the real key: drop those too (only for modules a test has imported).
    for module_name in ("app", "main"):
        module = sys.modules.get(module_name)
        if module is None:
            continue
        auditor = getattr(module, "auditor", None)
        for attr in ("_anthropic_client", "_openai_client", "_openrouter_client"):
            if auditor is not None and hasattr(auditor, attr):
                monkeypatch.setattr(auditor, attr, None)
        finder = getattr(module, "decision_maker", None)
        if finder is not None and hasattr(finder, "_anthropic_client"):
            monkeypatch.setattr(finder, "_anthropic_client", None)


@pytest.fixture(autouse=True)
def _no_bcc_copy_from_the_real_env(monkeypatch):
    # BCC_EMAIL comes from the machine's .env (the laptop sets it). Tests that
    # assert on who a send goes to must not depend on that; test_bcc_copy.py
    # sets it explicitly where it matters.
    monkeypatch.setattr(config, "BCC_EMAIL", "", raising=False)


@pytest.fixture(autouse=True)
def _no_outreach_sender_from_the_real_env(monkeypatch):
    # Same reason as BCC_EMAIL: once the laptop's .env configures the outreach
    # mailbox, get_sender() would return it in every test and reply checking
    # would try to scan it. Tests that need an outreach sender set it up
    # explicitly (import_test_support.make_outreach_ready).
    for name in ("OUTREACH_FROM_EMAIL", "OUTREACH_REPLY_TO", "OUTREACH_SMTP_USER",
                 "OUTREACH_SMTP_PASSWORD", "OUTREACH_IMAP_USER", "OUTREACH_IMAP_PASSWORD",
                 # no test may hold real AWS credentials (tests that need SES set fakes)
                 "AWS_ACCESS_KEY", "AWS_SECRET_KEY"):
        monkeypatch.setattr(config, name, "", raising=False)
    monkeypatch.setattr(config, "OUTREACH_PROVIDER", "smtp", raising=False)


@pytest.fixture(autouse=True)
def _permissive_send_guard(request, monkeypatch):
    # Sending is paused whenever the app_settings row is missing, which is
    # every test database. Tests that are not about the guard get a no op
    # check (and an unpaused scheduler); tests for the guard opt back in with
    # @pytest.mark.real_send_guard.
    if request.node.get_closest_marker("real_send_guard"):
        return
    from emailer import send_guard

    monkeypatch.setattr(send_guard, "check", lambda *a, **k: None)
    monkeypatch.setattr(send_guard, "check_legacy_route", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(send_guard, "is_paused", lambda: False)
    # The startup readiness check would write the pause setting to whatever
    # database the app points at; guard tests call it for real.
    monkeypatch.setattr(send_guard, "pause_if_not_ready", lambda *a, **k: [])


@pytest.fixture(autouse=True)
def _no_in_app_followup_job(monkeypatch):
    # A test that enters `with TestClient(app)` runs the app lifespan, which
    # starts the in-app follow-up job (app._followup_job). With the guard
    # patched permissive above, a test that happened to straddle 10:30 IST
    # could reach a real transport. Tests of the job turn it on explicitly.
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUPS_IN_APP", False, raising=False)


@pytest.fixture(autouse=True)
def _no_live_instagram(monkeypatch, tmp_path):
    # The Instagram web reader opens a real browser on instagram.com by
    # default. No test may do that: point the spare-session dir at an empty
    # temp path (so no saved login is ever used) and make the public load fail
    # loudly as a browser error (read_instagram turns that into a note).
    from playwright.sync_api import Error as PlaywrightError
    from scrapers.social import instagram_web

    def _blocked(handle):
        raise PlaywrightError("live Instagram is disabled in tests")

    monkeypatch.setattr(config, "IG_SESSION_DIR", str(tmp_path / "no_ig_session"), raising=False)
    monkeypatch.setattr(instagram_web, "_playwright_public_fetch", _blocked)
    # same for the per-post embed pages read after a public profile load
    monkeypatch.setattr(instagram_web, "_playwright_embed_fetch", _blocked)
    # fresh, non-sleeping throttle per test (the module one is process-wide)
    monkeypatch.setattr(instagram_web, "_THROTTLE", instagram_web.InstagramThrottle(min_interval=0))


@pytest.fixture(autouse=True)
def _no_live_bio_link_fetch(monkeypatch):
    # The social audit fetches a profile's bio link. No test may touch the
    # network for it: the default getter fails like a dead connection and the
    # "is our network up" probe says no, so check_bio_link returns "unknown"
    # (never "broken") unless a test injects its own fakes. The cache is fresh
    # per test.
    import httpx
    from analyzer import social_link

    def _blocked(url):
        raise httpx.ConnectError("live bio link fetch is disabled in tests")

    monkeypatch.setattr(social_link, "_default_get", _blocked)
    monkeypatch.setattr(social_link, "_default_network_ok", lambda: False)
    monkeypatch.setattr(social_link, "_default_hop_check", lambda url: "ok")
    monkeypatch.setattr(social_link, "_CACHE", {})
    monkeypatch.setattr(social_link, "_RETRY_PAUSE", 0)


@pytest.fixture(autouse=True)
def _sender_settings_for_tests(monkeypatch):
    # The owner's real sender (OUTREACH_FROM_EMAIL, the SMTP and IMAP passwords,
    # MAIN_SENDING_DOMAINS in .env) must never change what a test expects. Tests
    # that need a sender set their own after this runs.
    monkeypatch.setattr(config, "OUTREACH_FROM_EMAIL", "", raising=False)
    monkeypatch.setattr(config, "OUTREACH_REPLY_TO", "", raising=False)
    monkeypatch.setattr(config, "OUTREACH_SMTP_PASSWORD", "", raising=False)
    monkeypatch.setattr(config, "OUTREACH_IMAP_PASSWORD", "", raising=False)
    monkeypatch.setattr(config, "MAIN_SENDING_DOMAINS", list(config.DEFAULT_MAIN_SENDING_DOMAINS), raising=False)
