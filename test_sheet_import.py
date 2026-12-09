"""Add leads from a spreadsheet (outreach/sheet_import.py). Adds leads only:
nothing is audited, queued or sent."""
import io

import openpyxl
import pytest

from import_test_support import client_with_key, use_temp_db
from outreach import sheet_import, store


@pytest.fixture
def env(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    return tmp_path


def _xlsx(rows):
    book = openpyxl.Workbook()
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


OWNER_SHEET = [
    ["Nos", "Company", "Website"],
    [None, None, None],
    [6, "Eureka Forbes", "eurekaforbes.com"],
    [8, "My Day One", "mydayone.com"],
    [34, "Regenti Media Pvt Ltd", "This is a parent company for Brandniti"],
    [25, "Cupshup (Outlier Innovations Pvt Ltd)", "Cupshup.co.in"],
]


def test_owner_sheet_adds_each_company_and_drops_a_note_in_the_website_column(env):
    result = sheet_import.import_sheet(_xlsx(OWNER_SHEET), "list.xlsx")
    assert [a["company"] for a in result["added"]] == [
        "Eureka Forbes", "My Day One", "Regenti Media Pvt Ltd", "Cupshup (Outlier Innovations Pvt Ltd)"]
    by_name = {l["company"]: l for l in store.list_leads()}
    assert by_name["My Day One"]["website"] == "https://mydayone.com"
    assert by_name["Cupshup (Outlier Innovations Pvt Ltd)"]["website"] == "https://cupshup.co.in"
    assert not by_name["Regenti Media Pvt Ltd"].get("website")
    assert all(l["geography"] == "india" and l["status"] == "needs_research" for l in by_name.values())


def test_importing_the_same_sheet_twice_adds_nothing_new(env):
    data = _xlsx(OWNER_SHEET)
    sheet_import.import_sheet(data, "list.xlsx")
    again = sheet_import.import_sheet(data, "list.xlsx")
    assert again["added"] == [] and len(again["skipped"]) == 4
    assert len(store.list_leads()) == 4


def test_csv_with_email_and_instagram_columns(env):
    csv_bytes = b"Company,Email,Instagram,Country\nGlow Co,hello@glow.in,https://instagram.com/glowco,UAE\n"
    result = sheet_import.import_sheet(csv_bytes, "x.csv")
    lead = store.get_lead(result["added"][0]["id"])
    assert (lead["email"], lead["instagram_handle"], lead["geography"]) == ("hello@glow.in", "glowco", "uae")


@pytest.mark.parametrize("data,name,fragment", [
    (b"", "a.csv", "empty"),
    (b"Foo,Bar\n1,2\n", "a.csv", "Company"),
    (b"x", "a.xls", "Excel file"),
    (b"not a zip", "a.xlsx", "Could not open"),
])
def test_bad_files_give_a_plain_message(env, data, name, fragment):
    with pytest.raises(sheet_import.SheetError, match=fragment):
        sheet_import.import_sheet(data, name)


def test_endpoint_takes_the_raw_file(env, monkeypatch):
    client = client_with_key(monkeypatch)
    res = client.post("/api/outreach/leads/import-sheet?filename=list.xlsx&geography=india",
                      content=_xlsx(OWNER_SHEET))
    assert res.status_code == 200 and len(res.json()["added"]) == 4
    bad = client.post("/api/outreach/leads/import-sheet?filename=list.pdf", content=b"x")
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "sheet_invalid"
