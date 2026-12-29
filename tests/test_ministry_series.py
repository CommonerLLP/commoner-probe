# SPDX-License-Identifier: MIT
"""The ministry inventory, against pages cut from wcd.gov.in on 2026-12-29."""

from __future__ import annotations

import json

import pytest

from commoner_probe import cli, ministry_series, schemas
from commoner_probe.corpus import Corpus
from commoner_probe.ministry_pdf_index import MinistryDDGProbe, get_portal
from commoner_probe.ministry_series import read_dashboard

jsonschema = pytest.importorskip("jsonschema")
BASE = "https://wcd.gov.in"


def rows(*lines, tag="td"):
    return "".join("<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in line) + "</tr>" for line in lines)


# The first table is never closed, as on the live page.
ANGANWADI = """<h1>Anganwadi Services</h1><select name="selected_year"><option>2024-2025</option>
<option>2023-2024</option></select><table><tr><th colspan="9">Funds released during 2024-2025</th></tr>
<tr><th colspan="9">(Rupees in Lakhs)</th></tr>
<tr><th rowspan="2">Sl.No.</th><th rowspan="2">State/UTs</th><th colspan="2">SNP</th></tr>
<tr><th>APIP Approved</th><th>Funds Released </th></tr>
""" + rows(["1", "Goa", "10.5", "9"], ["", "Total", "10.5", "9"]) + "<table></table>"
HELPLINE = ('<h1>Women Help Line</h1><h2>Women assisted till 31.01.2025</h2><table>'
            '<tr><td rowspan="2">Sl. No</td><td rowspan="2">State / UT</td><td colspan="2">2015-16</td>'
            '<td colspan="2">2016-17</td></tr>' + rows(["Calls", "Women assisted"] * 2, ["1", "Goa", "5", "4", "3", "2"])
            + "</table><footer><h2>LINKS</h2><b>7</b></footer>")
OSC = ("<h1>One Stop Center</h1><h2>Women Assisted Till 30.06.2025</h2><table>"
       + rows(["Sl. No.", "State / Uts", "OSCs Approved", "2021-22", "( 2025-26 )"], ["1", "Goa", "2", "30", "4"], tag="th")
       + "</table>")
BBBP = "<h1>Beti Bachao Beti Padhao</h1><table>" + rows(
    ["Sr. No.", "State/UT Name", "District Name", "Sex Ratio at Birth"], ["1", "Goa", "North Goa", "918"]) + "</table>"
PALNA = ("<h1>PALNA</h1><table>" + rows(["Funds Released", "2016-17", "2017-18"], ["Amount (Rs.)", "468,279,465", "0"])
         + "</table>")
HOMES = ('<h1>CPS</h1><select name="sources"><option>ANDHRA PRADESH</option></select><span>01</span>'
         "<h2>Institutions</h2><h3>Homes</h3><span>Total Homes</span><b>1799</b><span>Total beneficiaries</span>"
         "<b>55657</b><!-- <h3>Old</h3><b>9</b> --><h3>Paid (in Crores)</h3><strong>5.04 Cr</strong><script>var a='<b>1</b>'</script>")


def read(page):
    return [(s["metric"], s["unit"], s["levels"], s["periods"]) for s in read_dashboard(page)[1]]


def test_tables_give_metrics_levels_and_periods():
    years = ["during 2024-2025", "2023-2024"]
    assert read(ANGANWADI) == [("SNP APIP Approved", "Rupees in Lakhs", ["national", "state"], years),
                               ("SNP Funds Released", "Rupees in Lakhs", ["national", "state"], years)]
    assert read(HELPLINE) == [("Calls", None, ["state"], ["2015-16", "2016-17"]),
                              ("Women assisted", None, ["state"], ["2015-16", "2016-17"])]
    assert read(OSC) == [("OSCs Approved", None, ["state"], ["Till 30.06.2025"]),
                         ("Women Assisted", None, ["state"], ["2021-22", "2025-26"])]
    assert read(BBBP) == [("Sex Ratio at Birth", None, ["district", "state"], [])]
    assert read(PALNA) == [("Funds Released Amount (Rs.)", "Rs.", ["national"], ["2016-17", "2017-18"])]


def test_cards_take_the_heading_above_them():
    title, series = read_dashboard(HOMES)
    assert title == "CPS"
    assert [(s["metric"], s["value_shown"]) for s in series] == [
        ("Homes: Total Homes", "1799"), ("Homes: Total beneficiaries", "55657"), ("Paid (in Crores)", "5.04 Cr")]
    assert series[0]["levels"] == ["national", "state"] and series[2]["unit"] == "in Crores"


def box(title, date, name):
    return (f'<div class="list_det_bx"><p><img src="/d.svg"/> {title}</p><small>{date}</small>'
            f'<a href="{BASE}/documents/uploaded/{name}.pdf">View</a></div>')


PAGES = {
    "/home-dashboard": ('<a href="/home-dashboard">Home</a><a href="/whc-dashboard">x</a><p>Updated on 30-June-2026</p>'
                        '<!-- <a href="/osc-dashboard"> --><a href="#">OSC</a>'),
    "/whc-dashboard": HELPLINE, "/osc-dashboard": OSC,
    "/documents/budget": box("DDG 2026-27", "17-04-2026", "a") + box("Transparency audit 2025-26", "16-07-2026", "b")
    + '<a href="/documents/budget-archives">Archive</a><a href="/documents/report">Reports</a>',
    "/documents/budget-archives": box("DDG 2014-15", "01-01-2014", "c"),
    "/documents/report": box("Annual Report 2025-26", "23-12-2026", "d")
    + '<a href="http://wcd.gov.in/documents/report?page=2">2</a>',
    "/documents/report?page=2": box("Annual Report 2024-25", "16-07-2025", "e"),
}


class Site:
    def __init__(self, **pages):
        self.pages = {**PAGES, **{"/" + k.replace("_", "-"): v for k, v in pages.items()}}

    def get(self, url, **kwargs):
        body, status = self.pages.get(url.removeprefix(BASE)), 200
        if "poshantracker" in url:
            body = "You need to enable JavaScript to run this app."
        elif "uploaded" in url:
            body = "%PDF-1.4 " + url
        elif url.startswith("https://cara"):
            body, status = "Forbidden", 403
        elif body is None:
            body = "<h1>Other</h1>"
        return type("R", (), {"text": body, "status_code": status, "headers": {}, "close": lambda self: None,
                              "iter_content": lambda self, chunk_size=1: iter([body.encode()]),
                              "raise_for_status": lambda self: None})()


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(*extra, site=None):
        monkeypatch.setattr(ministry_series, "make_session", lambda: site or Site())
        monkeypatch.setattr("sys.argv", ["commoner-probe", "ministry-series", "--out", str(tmp_path / "out"),
                                         "--sleep", "0", *extra])
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()], code
    go.out = tmp_path / "out"
    return go


def test_the_whole_inventory(run):
    records, code = run("--vantage", "India", "--download")
    assert not code
    for record in records:
        jsonschema.validate(record, schemas.load("manifest_ministry_series"))
    assert len({r["key"] for r in records}) == len(records) == len(list(Corpus(run.out).manifest_ministry_series()))
    helpline = [r for r in records if r["surface"] == "Women Help Line"]
    assert {(r["updated"], r["linked"], r["vantage"]) for r in helpline} == {("30-June-2026", True, "India")}
    # The front page hides this one, and it still answers.
    assert {(r["linked"], r["updated"]) for r in records if r["surface"] == "One Stop Center"} == {(False, None)}
    documents = [r for r in records if r["found_in"] == "document"]
    assert sorted(r["metric"] for r in documents) == ["Annual Report 2024-25", "Annual Report 2025-26", "DDG 2014-15",
                                                      "DDG 2026-27", "Transparency audit 2025-26"]
    assert all(r["sha256"] and (run.out / r["path"]).is_file() for r in documents)
    assert {r["surface"]: r["access"] for r in records if r["found_in"] == "portal"} == {
        "Poshan Tracker": "script_only", "Central Adoption Resource Authority": "refused", "Mission Shakti": "open",
        "Mission Vatsalya": "open", "Pradhan Mantri Matru Vandana Yojana": "open", "SHe-Box": "open",
        "data.gov.in": "open"}


def test_a_dashboard_that_cannot_be_read_is_a_gap_and_not_an_absence(run):
    records, _ = run("--dry-run", site=Site(whc_dashboard="<h1>Women Help Line</h1>Coming soon"))
    (gap,) = [r for r in records if r["surface"] == "Women Help Line"]
    assert (gap["found_in"], gap["metric"], gap["error"]) == ("dashboard", None, "no table or card was read")
    assert not run.out.exists()


def test_a_front_page_with_no_dashboards_fails(run):
    records, code = run(site=Site(home_dashboard="<html>Under maintenance</html>"))
    assert records == [] and "links no dashboard" in code


def test_the_archive_that_does_not_answer_is_not_an_absence(run, monkeypatch):
    def captures(url, **kwargs):
        if url.endswith("whc-dashboard"):
            return iter([{"timestamp": "20240101000000"}])
        if url.endswith("osc-dashboard"):
            raise RuntimeError("HTTP 503")
        return iter([])

    monkeypatch.setattr(ministry_series, "iter_captures", captures)
    monkeypatch.setattr(ministry_series, "latest_capture", lambda url, **kw: {"timestamp": "20261201000000"})
    records, _ = run("--wayback", "--dry-run")
    status = {r["surface"]: (r["wayback_status"], r["wayback_first"], r["wayback_latest"]) for r in records}
    assert status["Women Help Line"] == ("archived", "20240101000000", "20261201000000")
    assert status["One Stop Center"] == ("unavailable", None, None)
    assert status["SHe-Box"] == ("not_archived", None, None)


def test_the_budget_series_reads_the_archive_page_too(tmp_path):
    probe = MinistryDDGProbe(tmp_path, portal=get_portal("wcd"), sleep=0)
    probe.session = Site()
    assert [(d["year"], d["url"][-5:]) for d in probe.discover()] == [("2026-27", "a.pdf"), ("2014-15", "c.pdf")]


def test_a_relative_page_link_in_an_archive_stays_in_the_archive(run, tmp_path):
    site = Site()
    site.pages["/documents/budget-archives"] += '<a href="?page=2">2</a>'
    site.pages["/documents/budget-archives?page=2"] = box("DDG 2013-14", "01-01-2013", "old")
    records, _ = run("--dry-run", site=site)
    assert "DDG 2013-14" in {r["metric"] for r in records}
    probe = MinistryDDGProbe(tmp_path, portal=get_portal("wcd"), sleep=0)
    probe.session = site
    assert [d["year"] for d in probe.discover()] == ["2026-27", "2014-15", "2013-14"]


def test_latest_capture_can_skip_redirects():
    from commoner_probe.wayback import latest_capture

    class Archive:
        def get(self, url, *, params, timeout):
            self.params = params
            return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: [
                ["timestamp", "original", "statuscode", "digest"], ["20250101000000", "https://x/", "200", "A"]]})()

    archive = Archive()
    assert latest_capture("https://x/", session=archive, only_ok=True)["timestamp"] == "20250101000000"
    assert archive.params["filter"] == "statuscode:200"
    latest_capture("https://x/", session=archive)
    assert "filter" not in archive.params


def test_a_hostile_table_stays_small():
    wide = '<h1>T</h1><table><tr><td colspan="999999999">A</td><td colspan="\u00b2">B</td></tr>'
    _, series = read_dashboard(wide + rows(["x", "5", "6"]) + "</table>")
    assert len(ministry_series._grid([[("A", 1000, 1), ("B", 1000, 1)]])[0]) == ministry_series.MAX_COLUMNS
    assert isinstance(series, list)


def test_only_the_same_list_on_the_same_host_is_followed():
    page = "".join(f'<a href="{h}">' for h in (
        "https://evil.example/documents/report?page=2", "/documents/report-induction-material",
        "/x/documents/report", "http://wcd.gov.in/documents/report?page=2#top", "/documents/report-archives",
        "/documents/report?page=2&next=x"))
    assert ministry_series.more_document_pages(page, f"{BASE}/documents/report") == [
        f"{BASE}/documents/report?page=2", f"{BASE}/documents/report-archives"]


def test_an_endless_list_stops_and_says_so(run, monkeypatch):
    monkeypatch.setattr(ministry_series, "MAX_LIST_PAGES", 1)
    records, _ = run("--dry-run")
    stopped = [r["url"] for r in records if "not complete" in (r["error"] or "")]
    assert f"{BASE}/documents/report" in stopped and f"{BASE}/documents/budget" in stopped


def test_two_documents_with_one_name_keep_their_own_hash(run):
    twin = box("Other report", "01-01-2020", "e").replace("/documents/uploaded/", "/images/uploaded/")
    site = Site()
    site.pages["/documents/budget"] += twin
    records, _ = run("--download", site=site)
    pair = [r for r in records if r["url"].endswith("/uploaded/e.pdf")]
    assert len({r["path"] for r in pair}) == len({r["sha256"] for r in pair}) == 2


def test_a_table_in_the_page_header_hides_nothing():
    page = "<header><table><tr><td>Menu</td></tr></table></header>" + HOMES
    assert read_dashboard(page) == read_dashboard(HOMES)
