# SPDX-License-Identifier: MIT
"""The ``document-listing`` command, against the markup of dea.gov.in on 2026-12-29."""

from __future__ import annotations

import io
import json
import shutil
import zipfile

import pytest

from commoner_probe import cli, document_listing, schemas
from commoner_probe.corpus import Corpus
from commoner_probe.http_client import StdlibResponse

jsonschema = pytest.importorskip("jsonschema")
LISTING = "https://dea.gov.in/reports-external-debt"
FILES = "https://dea.gov.in/files/external_debt_documents/"
PDF = b"%PDF-1.7\nbody\n%%EOF\n"
_book = io.BytesIO()
with zipfile.ZipFile(_book, "w") as _zip:
    _zip.writestr("sheet.xml", "a workbook")
SHEET = _book.getvalue()


def card(title, date, *names):
    links = "".join(f'<div class="viewButton"><a href="{FILES}{n}" class="viewBtn" id="document">View</a></div>'
                    for n in names)
    return (f'<div class="mt-2 customTablebdr"><div class="documentRecordTitle"> \n{title} </div>'
            f'<div class="col-md-2 col-lg-2 docDate mb-2">\n{date}</div>{links}</div>')


def page(*cards, following=None):
    more = (f'<a href="{following}" title="Go to next page" rel="next" class="pager__link">Next</a>'
            if following else "")
    return f'<div class="view-content">{"".join(cards)}</div>{more}<a href="/files/footer.pdf">Policy</a>'


STATUS = card("India External Debt - A Status Report 2025-26", "28.09.2026", "IED.pdf")
SHEETS = card("Statement I of India&#039;s quarterly debt", "31.12.2024", "Statement%20I.xlsx")


class Site:
    """It answers with the client's smaller response, the one a plain install has."""

    def __init__(self, answers, moved=None, headers=None):
        self.answers, self.moved, self.headers, self.asked = answers, moved or {}, headers, []

    def get(self, url, **kwargs):
        self.asked.append(url)
        url = self.moved.get(url, url)
        body = self.answers.get(url)
        if body is None:
            return StdlibResponse(url, 404, b"gone")
        return StdlibResponse(url, 200, body if isinstance(body, bytes) else body.encode(), self.headers)


def site(**changes):
    return Site({LISTING: page(STATUS, following="?page=1"), LISTING + "?page=1": page(SHEETS),
                 FILES + "IED.pdf": PDF, FILES + "Statement%20I.xlsx": SHEET, **changes})


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(where, *extra):
        monkeypatch.setattr(document_listing, "make_session", lambda **_: where)
        monkeypatch.setattr("sys.argv", ["commoner-probe", "document-listing", "--out", str(tmp_path / "out"),
                                         "--url", LISTING, "--sleep", "0", *extra])
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code or 0
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()], code
    go.out = tmp_path / "out"
    return go


def test_every_page_is_listed_and_nothing_is_saved_by_default(run):
    where = site()
    rows, code = run(where)
    assert code == 0
    assert [(r["title"], r["published"], r["status"]) for r in rows] == [
        ("India External Debt - A Status Report 2025-26", "2026-09-28", "listed"),
        ("Statement I of India's quarterly debt", "2024-12-31", "listed")]
    assert where.asked == [LISTING, LISTING + "?page=1"]
    assert not (run.out / "files").exists()


def test_a_download_is_hashed_and_a_second_run_asks_for_no_file(run):
    rows, code = run(site(), "--download")
    assert code == 0
    assert [r["status"] for r in rows] == ["downloaded", "downloaded"]
    assert (run.out / rows[0]["path"]).read_bytes() == PDF
    for row in rows:
        jsonschema.validate(row, schemas.load("manifest_document_listing"))
    for line in (run.out / "_runs.jsonl").read_text().splitlines():
        jsonschema.validate(json.loads(line), schemas.load("runs"))
    assert [r.title for r in Corpus(run.out).manifest_document_listing()] == [r["title"] for r in rows]

    again = site()
    assert run(again, "--download") == ([], 0)
    assert not [url for url in again.asked if "/files/" in url]


def test_a_new_edition_at_the_same_address_does_not_replace_the_old_one(run):
    first, _ = run(site(), "--download")
    newer = PDF.replace(b"body", b"next year")
    changed = card("India External Debt - A Status Report 2026-27", "28.09.2027", "IED.pdf")
    second, code = run(site(**{LISTING: page(changed), FILES + "IED.pdf": newer}), "--download")
    assert code == 0
    assert (run.out / first[0]["path"]).read_bytes() == PDF
    assert (run.out / second[0]["path"]).read_bytes() == newer


def test_two_editions_at_one_address_on_one_page_are_both_listed(run):
    older = card("India External Debt - A Status Report 2024-25", "09.09.2025", "IED.pdf")
    rows, code = run(Site({LISTING: page(STATUS, older, older)}))
    assert code == 0
    assert [r["published"] for r in rows] == ["2026-09-28", "2025-09-09"]


@pytest.mark.parametrize("stated, encoding", [
    (None, "utf-8"), ("text/html", "utf-8"), ("text/html; charset=utf-16", "utf-16")])
def test_a_hindi_title_is_read_in_the_encoding_the_site_states(run, stated, encoding):
    title = "भारत का विदेशी ऋण"
    body = page(card(title, "28.09.2026", "IED.pdf")).encode(encoding)
    rows, _ = run(Site({LISTING: body}, headers={"content-type": stated} if stated else None))
    assert rows[0]["title"] == title


def test_links_are_read_against_the_address_that_answered(run):
    """A site can send the page's old address to a new host and folder."""
    home = "https://www.dea.gov.in/reports/"
    first = page(STATUS.replace(FILES, ""), following=home + "?page=1")
    where = Site({home: first, home + "?page=1": page(SHEETS)}, moved={LISTING: home})
    rows, code = run(where)
    assert code == 0
    assert where.asked == [LISTING, home + "?page=1"]
    assert [(r["url"], r["page"]) for r in rows] == [
        (home + "IED.pdf", home), (FILES + "Statement%20I.xlsx", home + "?page=1")]
    assert {r["source"] for r in rows} == {LISTING}


@pytest.mark.parametrize("body, reason", [
    (b"<!doctype html><html>Error</html>", "web page"), (PDF[:-7], "cut short"), (None, "404")])
def test_a_file_that_does_not_arrive_whole_is_an_error_and_the_rest_go_on(run, body, reason):
    where = site(**{FILES + "IED.pdf": body})
    rows, code = run(where, "--download")
    assert [r["status"] for r in rows] == ["error", "downloaded"]
    assert reason in rows[0]["error"]
    assert "did not arrive" in str(code)
    assert len(list((run.out / "files").iterdir())) == 1
    assert run(site(), "--download")[0][0]["status"] == "downloaded"


@pytest.mark.parametrize("answers", [
    {LISTING: "<html><p>Under maintenance</p></html>"}, {LISTING + "?page=1": None}])
def test_a_page_with_no_list_and_a_page_that_fails_are_errors(run, answers):
    _, code = run(site(**answers))
    assert "document-listing:" in str(code)
    last = json.loads((run.out / "_runs.jsonl").read_text().splitlines()[-1])
    assert last["status"] != "complete"


@pytest.mark.parametrize("stated, body, status", [
    (None, PDF, "downloaded"), (None, PDF[:-7], "error"), (None, SHEET, "downloaded"), (None, SHEET[:-7], "error"),
    ("application/pdf", b"No such file", "error"), ("application/pdf", PDF, "downloaded")])
def test_a_file_is_checked_by_what_it_is_when_its_address_does_not_say(run, stated, body, status):
    link = "https://dea.gov.in/download?id=1"
    where = Site({LISTING: page(STATUS.replace(FILES + "IED.pdf", link)), link: body},
                 headers={"Content-Type": stated} if stated else None)
    rows, _ = run(where, "--download")
    assert rows[0]["status"] == status


OFFICE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
OLD_OFFICE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 a workbook"


@pytest.mark.parametrize("name, stated, body, whole", [
    ("r.xlsx", None, SHEET, True), ("r.xlsx", None, b"upstream failed", False), ("r.DOCX", None, SHEET[:-7], False),
    ("download", OFFICE, b"upstream failed", False), ("download", "application/zip", b"upstream failed", False),
    ("r.xlsx", OFFICE, OLD_OFFICE, True),  # Excel keeps a workbook with a password in the old format
    ("r.pdf", OFFICE, PDF, True), ("r.xls", "application/vnd.ms-excel", OLD_OFFICE, True),
    ("r.csv.gz", "application/x-gzip", b"\x1f\x8b rows", True), ("r.csv", "text/csv", b"a,b", True)])
def test_what_counts_as_a_whole_file(name, stated, body, whole):
    assert document_listing.is_whole(body, name, stated or "") is whole


def test_a_card_with_no_link_says_so_and_match_filters_titles(run):
    where = Site({LISTING: page(card("Report with no file", "01.01.2020"), STATUS)})
    rows, code = run(where, "--dry-run")
    assert (rows[0]["url"], rows[0]["status"], code) == (None, "dry_run", 0)
    assert run(where)[0][0]["status"] == "no_file"
    shutil.rmtree(run.out)
    rows, _ = run(where, "--match", "status report", "--dry-run")
    assert [r["title"] for r in rows] == ["India External Debt - A Status Report 2025-26"]
    assert not run.out.exists()


def test_the_older_table_layout_is_read_too():
    html = '<table><tr><td>Final Report 2023-24</td><td><a href="/a/1.pdf">View</a></td></tr></table>'
    assert document_listing.documents(html, "https://x.gov.in/reports/") == [
        {"title": "Final Report 2023-24", "url": "https://x.gov.in/a/1.pdf", "published": None}]


@pytest.mark.parametrize("href, expected", [
    ("?page=1", LISTING + "?page=1"), ("https://other.example/reports-external-debt?page=1", None),
    ("/archive?page=1", None)])
def test_the_next_page_stays_inside_the_listing(href, expected):
    assert document_listing.next_page(page(STATUS, following=href), LISTING, LISTING) == expected
