"""The Sent & follow-ups page: day 1, follow-up and reply state per lead."""
import sqlite3

import pytest

from storage import db


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    conn = sqlite3.connect(db.DB_PATH)
    hist = {}
    for key, subject in (("a1", "Alpha, one thing"), ("a2", "Re: Alpha, one thing"), ("b1", "Beta, one thing")):
        cur = conn.execute("INSERT INTO email_history (company, target_email, subject) VALUES (?,?,?)",
                           ("x", "x@x.com", subject))
        hist[key] = cur.lastrowid

    def lead(company, **kw):
        cols = {"company": company, "email": f"{company.lower()}@x.com", "status": "sent_1", **kw}
        conn.execute(f"INSERT INTO outreach_leads ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     list(cols.values()))

    lead("Alpha", touch1_sent_at="2026-11-22 10:00:00", touch1_history_id=hist["a1"],
         touch2_sent_at="2026-11-26 10:00:00", touch2_history_id=hist["a2"], status="inactive")
    lead("Beta", touch1_sent_at="2026-12-10 10:00:00", touch1_history_id=hist["b1"],
         touch2_due_at="2026-12-14 10:00:00")
    lead("Gamma", touch1_sent_at="2026-12-01 10:00:00", replied_at="2026-12-02 09:00:00")
    lead("Delta", status="ready")      # never sent: must not appear
    conn.commit()
    conn.close()


def test_all_lists_only_sent_newest_first_with_subjects(seeded):
    rows, total = db.list_sent_outreach("all")
    assert total == 3 and [r["company"] for r in rows] == ["Beta", "Gamma", "Alpha"]
    alpha = rows[2]
    assert alpha["subject_1"] == "Alpha, one thing" and alpha["subject_2"] == "Re: Alpha, one thing"
    assert rows[0]["subject_2"] is None


def test_filters(seeded):
    assert [r["company"] for r in db.list_sent_outreach("awaiting")[0]] == ["Beta"]
    assert [r["company"] for r in db.list_sent_outreach("followup_sent")[0]] == ["Alpha"]
    assert [r["company"] for r in db.list_sent_outreach("replied")[0]] == ["Gamma"]


def test_paging_and_bad_filter(seeded):
    rows, total = db.list_sent_outreach("all", limit=2, offset=2)
    assert total == 3 and [r["company"] for r in rows] == ["Alpha"]
    with pytest.raises(ValueError):
        db.list_sent_outreach("nope")
