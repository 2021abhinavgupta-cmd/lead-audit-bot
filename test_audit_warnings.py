"""A finding without its marked screenshot leaves a gap in the PDF: the lead screen warns."""
from outreach import service


def test_warns_for_each_finding_without_a_screenshot(monkeypatch):
    manual = {"findings": [{"label": "One"}, {"label": "Two"}, {"label": "Three"}],
              "screenshots": [{"file": "a.png", "finding": 1}, {"file": "b.png", "finding": None}]}
    monkeypatch.setattr(service, "_manual_audit", lambda lead_id: manual)
    warnings = service.audit_warnings(7)
    assert len(warnings) == 2
    assert "Finding 2 (Two)" in warnings[0] and "Finding 3 (Three)" in warnings[1]


def test_no_warning_when_every_finding_has_one_or_there_is_no_audit(monkeypatch):
    manual = {"findings": [{"label": "One"}], "screenshots": [{"file": "a.png", "finding": 1}]}
    monkeypatch.setattr(service, "_manual_audit", lambda lead_id: manual)
    assert service.audit_warnings(7) == []
    monkeypatch.setattr(service, "_manual_audit", lambda lead_id: None)
    assert service.audit_warnings(7) == []
