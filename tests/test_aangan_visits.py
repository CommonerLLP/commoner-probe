# SPDX-License-Identifier: MIT
"""Bihar's visit register: a failed page must never read as an empty report.

Every value below is invented.
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime

import pytest

from commoner_probe import aangan_visits as av
from commoner_probe import bihar_aangan, schemas

ASK = ("2526", "209", "1020902")
PHOTO = '<table><tr><td><input type="image" name="g$p1" src="1.png" /></td></tr></table>'
CELLS = ["1.", "AAA BBB S01", "1 Test Centre (10)_10209020101", "Yes", "No", "40", "Yes", "Good",
         "", "31", "invented", "01/05/2025 10:00 AM", "01/05/2025 10:01 AM", "2025-2026",
         "02/05/2025 09:00 AM", "xx0000", "25.0000001", "85.0000001", PHOTO,
         '<input type="image" name="g$m" />']


def row(cells):
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


HEADER = "<tr>" + "".join(f"<th>{text}</th>" for _, text in av.COLUMNS) + "</tr>"
VISIT = row(CELLS)
BLANK = '<tr><td colspan="20">No Record Available</td></tr>'


def page(body=VISIT, *, project="1020902", start="01-Apr-2025", end="31-Mar-2026",
         header=HEADER, grid=True, tail="</html>"):
    table = f'<table id="{av.TABLE_ID}">{header}{body}</table>' if grid else ""
    return f"""<html><input type="hidden" name="__VIEWSTATE" value="s" />
<select name="{av.FORM}ddlProject"><option value="1">a</option>
<option selected="selected" value="{project}">b</option></select>
<input name="{av.FORM}txtFromDate" type="text" value="{start}" />
<input name="{av.FORM}txtToDate" type="text" value="{end}" />{table}{tail}"""


def test_visits_keep_every_column_under_its_name():
    visits = av.parse_report(page(VISIT * 3), *ASK)
    assert len(visits) == 3
    assert visits[0]["awc_code"] == "10209020101"
    assert (visits[0]["fy"], visits[0]["district_code"], visits[0]["project_code"]) == ASK
    kept = [(field, cell) for (field, _), cell in zip(av.COLUMNS, CELLS) if field]
    assert len(kept) == 17
    assert {field: visits[0][field] for field, _ in kept} == dict(kept)


@pytest.mark.parametrize("header", [HEADER, ""])
def test_a_stated_blank_is_an_empty_list(header):
    assert av.parse_report(page(BLANK, header=header), *ASK) == []


@pytest.mark.parametrize("html, reason", [
    (page(grid=False), "no report table"),
    (page(""), "does not say that it is blank"),
    (page(tail=""), "cut short"),
    (page(project="1020901"), "page answers"),
    (page(BLANK, project="1020901"), "page answers"),
    (page(BLANK, start="01-Apr-2024", end="31-Mar-2025"), "page answers"),
    (page(VISIT + row(["2.", "x"])), "wrong width"),
    (page(header=HEADER.replace("Latitude", "x").replace("Longitude", "Latitude")), "columns changed"),
    ("<html>Server Error</html>", "page answers"),
])
def test_a_page_that_cannot_be_trusted_raises(html, reason):
    with pytest.raises(av.ReportPageError, match=reason):
        av.parse_report(html, *ASK)


def test_financial_years():
    assert av.fy_dates("2526") == ("01-Apr-2025", "31-Mar-2026")
    for bad in ("2527", "2025", "25-26", ""):
        with pytest.raises(ValueError, match="financial year"):
            av.fy_dates(bad)


class _Resp:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=16384):
        yield self.body.encode("utf-8")


class _Portal:
    """Answers the four requests of one report, and records what it was sent."""

    def __init__(self, *reports):
        self.reports, self.posts, self.gets = list(reports), [], 0

    def get(self, url, **kwargs):
        self.gets += 1
        return _Resp(page(grid=False))

    def post(self, url, *, data, timeout, **kwargs):
        self.posts.append((data, timeout))
        asked = av.FORM + "btnShowReport" in data
        return _Resp(self.reports.pop(0) if asked else page(grid=False))


def harvest(out, portal, fys=("2526",)):
    return av.harvest_visits(out, [("209", "1020902")], fys, session=portal, sleep_fn=lambda s: None)


@pytest.mark.parametrize("pair", [("209", "../../x"), ("/tmp", "1"), ("209", ""), ("209", "१२")])
def test_a_code_that_is_not_a_number_never_reaches_a_file_name(tmp_path, pair):
    portal = _Portal(page())
    with pytest.raises(ValueError, match="not a district or project code"):
        av.harvest_visits(tmp_path / "out", [pair], ["2526"], session=portal)
    assert portal.gets == 0 and not (tmp_path / "out").exists()


def test_an_unset_gps_clock_is_kept_as_published():
    cells = CELLS.copy()
    cells[12] = "01/01/1970 05:30 AM"
    assert av.parse_report(page(row(cells)), *ASK)[0]["inspected_at_gps"] == cells[12]


def test_the_form_is_walked_in_order(tmp_path):
    portal = _Portal(page())
    harvest(tmp_path, portal)
    (district, _), (project, _), (report, timeout) = portal.posts
    assert district["__EVENTTARGET"] == av.FORM + "ddlDistrict"
    assert district[av.FORM + "ddlDistrict"] == "209"
    assert project["__EVENTTARGET"] == av.FORM + "ddlProject"
    assert report["__EVENTTARGET"] == "" and timeout == 300
    assert report[av.FORM + "txtFromDate"] == "01-Apr-2025"
    assert report["__VIEWSTATE"] == "s"
    assert "__EVENTVALIDATION" not in report  # the page does not render one


def test_visits_and_blanks_are_saved_and_not_asked_for_again(tmp_path):
    counts = harvest(tmp_path, _Portal(page(VISIT * 2), page(BLANK, start="01-Apr-2020", end="31-Mar-2021")),
                     fys=("2526", "2021"))
    assert counts == {"saved": 1, "blank": 1, "skipped": 0, "errors": 0, "visits": 2}
    with gzip.open(tmp_path / "slices/2526/209_1020902.jsonl.gz", "rt", encoding="utf-8") as f:
        assert len(f.readlines()) == 2
    manifest = [json.loads(x) for x in (tmp_path / "manifest.jsonl").read_text().splitlines()]
    assert [(m["rows"], m["stated_blank"]) for m in manifest] == [(2, False), (0, True)]
    import jsonschema
    for m in manifest:
        jsonschema.validate(m, schemas.load("manifest_bihar_aangan"))
    silent = _Portal()
    assert harvest(tmp_path, silent, fys=("2526", "2021"))["skipped"] == 2
    assert silent.gets == 0


def test_a_failed_page_writes_no_file_and_is_asked_for_again(tmp_path):
    failed = page(grid=False)
    assert harvest(tmp_path, _Portal(*[failed] * av.ATTEMPTS))["errors"] == 1
    assert not (tmp_path / "slices").exists()
    assert "no report table" in (tmp_path / "errors.jsonl").read_text()
    assert harvest(tmp_path, _Portal(page()))["saved"] == 1


def test_an_empty_file_that_the_portal_did_not_call_blank_is_fetched_again(tmp_path):
    av._write_visits(tmp_path / "slices/2526/209_1020902.jsonl.gz", [])
    assert harvest(tmp_path, _Portal(page()))["visits"] == 1


@pytest.mark.parametrize("report, code", [(page(), 0), (page(grid=False), 1)])
def test_the_command_exits_1_when_a_report_fails(tmp_path, monkeypatch, capsys, report, code):
    monkeypatch.setattr(bihar_aangan, "make_session", lambda **k: _Portal(*[report] * av.ATTEMPTS))
    monkeypatch.setattr(av, "find_projects", lambda session, districts: [("209", "1020902")])
    monkeypatch.setattr(av.time, "sleep", lambda s: None)
    monkeypatch.setattr(av.harvest_visits, "__kwdefaults__",
                        {**av.harvest_visits.__kwdefaults__, "sleep_fn": lambda s: None})
    assert bihar_aangan.main(["visits", "--out", str(tmp_path), "--fys", "2526", "--districts", "209"]) == code
    assert json.loads(capsys.readouterr().out)["errors"] == code


@pytest.mark.parametrize("args", [[], ["--fys", "2526"], ["--all-districts"]])
def test_the_scope_must_be_stated(tmp_path, args):
    with pytest.raises(SystemExit):
        bihar_aangan.main(["visits", "--out", str(tmp_path), *args])


def test_a_silent_report_is_asked_for_twice_and_no_more(tmp_path, monkeypatch):
    requests = pytest.importorskip("requests")
    session = av.make_session(rate_limit_sec=0)
    reports = []

    def answer(method, url, *, data=None, **kwargs):
        if av.FORM + "btnShowReport" in (data or {}):
            reports.append(url)
            raise requests.exceptions.ReadTimeout("silent")
        resp = _Resp(page(grid=False))
        resp.status_code = 200
        return resp

    monkeypatch.setattr(session._session, "request", answer)
    monkeypatch.setattr("commoner_probe.http_client.is_safe_url", lambda url: True)
    monkeypatch.setattr("commoner_probe.http_client._get_robot_parser",
                        lambda url, user_agent: type("R", (), {"can_fetch": lambda *a: True})())
    monkeypatch.setattr("commoner_probe.http_client.time.sleep", lambda s: None)
    assert harvest(tmp_path, session)["errors"] == 1
    assert len(reports) == av.ATTEMPTS == 2


def test_a_year_that_was_not_over_is_fetched_again(tmp_path):
    def at(day, *reports):
        portal = _Portal(*reports)
        now = datetime.fromisoformat(day + "T12:00:00+05:30")
        return av.harvest_visits(tmp_path, [("209", "1020902")], ["2526"], session=portal,
                                 sleep_fn=lambda s: None, now_fn=lambda: now)

    def saved_on(day):
        rows = [json.loads(x) for x in (tmp_path / "manifest.jsonl").read_text().splitlines()]
        rows[-1]["fetched_at"] = day + "T06:30:00Z"
        (tmp_path / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    at("2025-12-01", page(BLANK))
    saved_on("2025-12-01")
    assert at("2025-12-05")["skipped"] == 1  # a run over the state can take days
    assert at("2026-02-01", page(VISIT))["saved"] == 1
    assert (tmp_path / "confirmed_blank.jsonl").read_text() == ""
    saved_on("2026-03-30")
    # The year ended. A blank now cannot replace visits that are on disk.
    refused = at("2026-04-02", *[page(BLANK)] * av.ATTEMPTS)
    assert refused["errors"] == 1 and av._holds_visits(tmp_path / "slices/2526/209_1020902.jsonl.gz")
    assert at("2026-04-02", page(VISIT * 2))["visits"] == 2
    saved_on("2026-04-02")
    assert at("2027-01-01")["skipped"] == 1


def test_a_manifest_line_cut_short_does_not_stop_the_next_run(tmp_path):
    harvest(tmp_path, _Portal(page()))
    with (tmp_path / "manifest.jsonl").open("a") as handle:
        handle.write('{"kind": "bihar')
    assert harvest(tmp_path, _Portal())["skipped"] == 1
    harvest(tmp_path, _Portal(page(start="01-Apr-2020", end="31-Mar-2021")), fys=("2021",))
    assert [r["fy"] for r in av._rows(tmp_path / "manifest.jsonl")] == ["2526", "2021"]


def test_other_bihar_files_in_the_folder_do_not_stop_the_run(tmp_path):
    (tmp_path / "manifest.jsonl").write_text('{"kind": "bihar_aangan_report_page"}\n')
    assert harvest(tmp_path, _Portal(page()))["saved"] == 1
