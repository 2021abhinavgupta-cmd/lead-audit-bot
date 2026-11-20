"""Day 1 batches cannot spend the follow-up capacity (final review item 2).

followup_reserve = active sent_1 leads whose touch 2 window (day 4 10:00 IST
to the end of day OUTREACH_FOLLOWUP_LAST_DAY, weekday sending hours) still
overlaps the rest of this IST cap week and whose touch 2 is not sent. A day 1
batch may use at most day1_remaining = min(weekly, daily remaining) - reserve.
"""
from datetime import datetime, timedelta, timezone

import pytest

import app as app_module
import config
from emailer import send_guard
from import_test_support import client_with_key, make_outreach_ready, use_temp_db
from outreach import runner, sequence, service, store

IST = sequence.IST
FROM = "kshitij@outreach-mmga.example"
# Wednesday 18 Nov 2026, 12:00 IST (the cap week is Mon 16 to Mon 23 00:00 IST).
WED_NOON = datetime(2026, 11, 18, 12, 0, tzinfo=IST)


def _ist(day, hour=10, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=IST)


def _sql(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    make_outreach_ready(monkeypatch, FROM)
    monkeypatch.setattr(config, "OUTREACH_FOLLOWUP_LAST_DAY", 5, raising=False)
    monkeypatch.setattr(config, "WEEKLY_SEND_CAP", 5, raising=False)
    monkeypatch.setattr(config, "DAILY_EMAIL_LIMIT", 50, raising=False)
    runner._reset_for_tests()
    yield tmp_path
    runner._reset_for_tests()


_n = [0]


def _sent_1(day1: datetime, status="sent_1", **extra):
    _n[0] += 1
    due = runner.touch2_due_at(day1.astimezone(timezone.utc))
    fields = {"company": f"Co {_n[0]}", "email": f"lead{_n[0]}@shop{_n[0]}.in",
              "instagram_handle": f"shop{_n[0]}", "industry": "d2c_ecommerce", "geography": "india",
              "status": status, "touch1_sent_at": _sql(day1), "touch2_due_at": due}
    fields.update(extra)
    return store.create_lead(fields)


def _queued(n=1):
    ids = []
    for _ in range(n):
        _n[0] += 1
        ids.append(store.create_lead({
            "company": f"Q {_n[0]}", "email": f"q{_n[0]}@queued{_n[0]}.in", "instagram_handle": f"queued{_n[0]}",
            "industry": "d2c_ecommerce", "geography": "india", "status": "queued"}))
    return ids


def test_reserve_counts_only_followups_that_can_still_go_this_week(env):
    a = _sent_1(_ist(16))                 # due Thu 19, last day Fri 20: counts
    g = _sent_1(_ist(17))                 # due Fri 20, last day Sat 21: counts (Friday)
    _sent_1(_ist(18))                     # due Sat 21, last day Sun 22: no weekday hours, never sent
    _sent_1(_ist(19))                     # due Sun 22, last day Mon 23: next week's cap
    _sent_1(_ist(16), status="inactive", touch2_sent_at=_sql(_ist(19, 11)))   # touch 2 sent
    archived = _sent_1(_ist(16))
    store.archive(archived, "it_services")
    _sent_1(_ist(16), touch2_sent_at=_sql(_ist(19, 11)))   # touch 2 on record
    assert sequence.followup_reserve(WED_NOON) == 2
    assert sorted(sequence.followup_reserve_ids(WED_NOON)) == sorted([a, g])


def test_reserve_drops_a_lead_whose_window_is_over(env):
    _sent_1(_ist(16))                     # last day Fri 20
    assert sequence.followup_reserve(_ist(20, 18, 59)) == 1
    assert sequence.followup_reserve(_ist(20, 19, 0)) == 0      # after 19:00 on the last day
    assert sequence.followup_reserve(_ist(21, 10, 0)) == 0      # Saturday


def test_reserve_before_the_window_opens_counts(env):
    _sent_1(_ist(16))
    assert sequence.followup_reserve(_ist(16, 11)) == 1          # Monday, due Thursday


def test_day1_capacity_numbers(env, monkeypatch):
    _sent_1(_ist(16))
    _sent_1(_ist(17))
    monkeypatch.setattr(sequence, "_utcnow", lambda: WED_NOON.astimezone(timezone.utc))
    cap = sequence.day1_capacity()
    assert cap["followup_reserve"] == 2
    assert cap["weekly_remaining"] == 5 and cap["daily_remaining"] == 50
    assert cap["day1_remaining"] == 3
    monkeypatch.setattr(config, "DAILY_EMAIL_LIMIT", 2, raising=False)
    assert sequence.day1_capacity()["day1_remaining"] == 0       # min(5, 2) - 2


class _Sender:
    from_email = FROM
    reply_to = FROM


def test_batch_refused_when_it_would_eat_the_followup_reserve(env, monkeypatch):
    _sent_1(_ist(16))
    _sent_1(_ist(17))
    monkeypatch.setattr(sequence, "_utcnow", lambda: WED_NOON.astimezone(timezone.utc))
    ids = _queued(4)
    with pytest.raises(service.FlowError) as raised:
        runner._validate(ids, _Sender())
    detail = raised.value.detail
    assert raised.value.status_code == 429 and detail["code"] == "followup_reserve"
    assert detail["followup_reserve"] == 2 and detail["day1_remaining"] == 3
    assert detail["weekly_remaining"] == 5 and detail["requested"] == 4
    assert "3" in detail["message"] and "2" in detail["message"]
    assert runner._validate(ids[:3], _Sender())[0] == ids[:3]


def test_the_weekly_cap_check_still_comes_first(env, monkeypatch):
    monkeypatch.setattr(sequence, "_utcnow", lambda: WED_NOON.astimezone(timezone.utc))
    with pytest.raises(service.FlowError) as raised:
        runner._validate(_queued(6), _Sender())
    assert raised.value.detail["code"] == "weekly_cap"


def test_status_route_reports_reserve_and_day1_remaining(env, monkeypatch):
    _sent_1(_ist(16))
    monkeypatch.setattr(sequence, "_utcnow", lambda: WED_NOON.astimezone(timezone.utc))
    client = client_with_key(monkeypatch)
    body = client.get("/api/sending/status").json()
    assert body["followup_reserve"] == 1
    assert body["day1_remaining"] == min(body["weekly"]["remaining"], body["daily"]["remaining"]) - 1


def test_followups_are_not_limited_by_the_reserve():
    import inspect
    src = inspect.getsource(sequence._followup_one) + inspect.getsource(sequence._run)
    assert "followup_reserve" not in src and "day1_remaining" not in src


def test_ui_and_prompt_use_day1_remaining():
    from pathlib import Path
    root = Path(__file__).parent
    view = (root / "frontend" / "src" / "OutreachView.jsx").read_text(encoding="utf-8")
    assert "day1_remaining" in view and "held back for follow-ups due this week" in view
    prompt = (root / "deploy" / "weekly-outreach-prompt.md").read_text(encoding="utf-8")
    assert "day1_remaining" in prompt
