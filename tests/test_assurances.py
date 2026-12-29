# SPDX-License-Identifier: MIT
"""Government Assurances, against fake Digital Sansad answers in the live shape."""

from __future__ import annotations

import hashlib
import json
from urllib.parse import parse_qs, urlparse

import pytest

from commoner_probe import assurances, cli, schemas
from commoner_probe.corpus import Corpus

jsonschema = pytest.importorskip("jsonschema")
PDF = b"%PDF-1.4\n" + b"x" * 2000 + b"\n%%EOF"


def ls_row(number="SQ-18/07/21", member="A Member", text="We will act.", status="PENDING", **extra):
    return {"assuNo": number, "loksabha": 18, "session": 7, "date": "02/04/2026",
            "ministry": "RAILWAYS   ", "member": member, "subject": "A road", "department": None,
            "category": "QUESTION            ", "status": status, "impRecordNo": "", "remarks": None,
            "textOfAssurance": text, "url": None, "qtype": "SQ", "qno": "21", **extra}


def rs_row(**extra):
    return {"session": "260", "date": "2023-08-11", "ministry": "COMMERCE", "member": "B Member",
            "subject": "Portal", "department": "Commerce", "source": "Question",
            "questionType": "Unstarred", "status": "FIMP", "extent": "(d): stated", "extNo": 6,
            "extUpto": "2026-05-10", "url": "", "irUrl": "https://sansad.in/getFile/x?source=dsp2rs",
            "qno": "2596", "oassuNo": "260/43", **extra}


class Site:
    def __init__(self, ls=(), rs=(), *, broken=(), short=0, body=PDF):
        self.rows = {"ls": list(ls), "rs": list(rs)}
        self.broken, self.short, self.body, self.files = broken, short, body, 0

    def get(self, url, **kwargs):
        parts = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path.endswith("AllLoksabhaAndSessionDates"):
            return Resp([{"loksabha": 18, "sessions": [{"sessionNo": 6}, {"sessionNo": 7}]}])
        if parts.path.endswith("sessionDates"):
            return Resp([{"session": "260"}, {"session": "259"}])
        if "getFile" in parts.path:
            self.files += 1
            return Resp(None, self.body)
        house = "ls" if "api_ls" in parts.path else "rs"
        session = int(query.get("session") or query["sessionFrom"])
        if session in self.broken:
            raise ConnectionError("no answer")
        rows = [r for r in self.rows[house] if int(r["session"]) == session]
        page, size = int(query["page"]), assurances.PAGE_SIZE
        shown = rows[:len(rows) - self.short][(page - 1) * size:page * size]
        return Resp({"_metadata": {"totalElements": len(rows)}, "records": shown})


class Resp:
    status_code = 200
    headers = {}

    def __init__(self, data, body=b""):
        self.data, self.body = data, body

    def raise_for_status(self):
        pass

    def json(self):
        return self.data

    def iter_content(self, chunk_size=1):
        yield self.body

    def close(self):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(site, *extra):
        monkeypatch.setattr(assurances, "make_session", lambda: site)
        monkeypatch.setattr("sys.argv", ["commoner-probe", "assurances", "--out", str(tmp_path / "out"),
                                         "--sleep", "0", *extra])
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()], code
    go.out = tmp_path / "out"
    return go


def test_records_carry_the_join_and_the_status(run):
    records, code = run(Site([ls_row()], [rs_row()]))
    assert not code
    ls, rs = records
    assert (ls["promise_date"], ls["recorded_status"], ls["ministry"], ls["qtype"]) == (
        "2026-04-02", "pending", "RAILWAYS", "Starred")
    assert ls["question_key"] == "LS|S|21|2026-04-02" and rs["question_key"] == "RS|U|2596|2023-08-11"
    assert (rs["recorded_status"], rs["status_as_published"]) == ("fully_implemented", "FIMP")
    assert rs["documents"][0]["role"] == "implementation_report"
    for record in records:
        jsonschema.validate(record, schemas.load("manifest_govt_assurance"))
    assert len(list(Corpus(run.out).manifest_govt_assurances())) == 2


def test_one_number_can_hold_several_promises(run):
    rows = [ls_row(), ls_row(text="We will study it."), ls_row(member="C Member"), ls_row()]
    records, _ = run(Site(rows), "--house", "ls")
    assert len({r["key"] for r in records}) == 4
    assert run(Site(rows), "--house", "ls")[0] == []


def test_a_later_run_records_only_what_changed(run):
    run(Site([ls_row(), ls_row("SQ-18/07/22")]))
    changed, _ = run(Site([ls_row(status="FULLY IMPLEMENTED"), ls_row("SQ-18/07/22")]))
    assert [(r["assurance_no"], r["recorded_status"]) for r in changed] == [("SQ-18/07/21", "fully_implemented")]
    history = [json.loads(line) for line in (run.out / "manifest.jsonl").read_text().splitlines()]
    assert [r["recorded_status"] for r in history if r["key"] == changed[0]["key"]] == [
        "pending", "fully_implemented"]


def test_an_unknown_status_is_null_and_kept_as_published(run):
    (record,), _ = run(Site([ls_row(status="UNDER REVIEW")]))
    assert (record["recorded_status"], record["status_as_published"]) == (None, "UNDER REVIEW")


def test_every_page_is_read(run, monkeypatch):
    monkeypatch.setattr(assurances, "PAGE_SIZE", 2)
    assert len(run(Site([ls_row(f"SQ-18/07/{n}") for n in range(5)]))[0]) == 5


def test_a_session_that_fails_or_lists_short_is_not_an_empty_one(run):
    records, code = run(Site([ls_row()], [rs_row()], broken={7}))
    assert [r["house"] for r in records] == ["Rajya Sabha"] and "did not answer" in code
    assert json.loads((run.out / "_runs.jsonl").read_text())["status"] == "partial"
    records, code = run(Site([ls_row(), ls_row("SQ-18/07/22")], short=1), "--house", "ls", "--sessions", "7")
    assert records == [] and "did not answer" in code


def test_files_are_saved_once_and_a_bad_one_is_asked_for_again(run):
    records, code = run(Site(rs=[rs_row()], body=b"<html>no"), "--house", "rs", "--download")
    assert "error" in records[0] and "did not arrive" in code
    assert json.loads((run.out / "_runs.jsonl").read_text())["status"] == "partial"
    site = Site(rs=[rs_row()])
    (record,), code = run(site, "--house", "rs", "--download")
    assert not code and (run.out / record["documents"][0]["path"]).read_bytes() == PDF
    assert run(site, "--house", "rs", "--download")[0] == [] and site.files == 1
    # A changed status keeps the file that is already on disk.
    (record,), _ = run(site := Site(rs=[rs_row(extNo=7)]), "--house", "rs", "--download")
    assert record["documents"][0]["sha256"] and site.files == 0


def test_a_dry_run_writes_nothing(run):
    assert len(run(Site([ls_row()]), "--dry-run")[0]) == 1
    assert not run.out.exists()


def test_a_wrong_lok_sabha_is_refused(run):
    assert "no such Lok Sabha" in run(Site(), "--loksabhas", "99")[1]


def test_a_replaced_report_keeps_the_first_one(run):
    (first,), _ = run(Site(rs=[rs_row(irUrl="https://sansad.in/getFile/v1")]), "--house", "rs", "--download")
    (second,), _ = run(Site(rs=[rs_row(irUrl="https://sansad.in/getFile/v2")], body=PDF.replace(b"x", b"y")),
                       "--house", "rs", "--download")
    assert first["key"] == second["key"]
    for record in (first, second):
        (document,) = record["documents"]
        assert hashlib.sha256((run.out / document["path"]).read_bytes()).hexdigest() == document["sha256"]


def test_a_change_recorded_without_download_still_names_the_saved_file(run):
    (first,), _ = run(Site(rs=[rs_row()]), "--house", "rs", "--download")
    (second,), _ = run(Site(rs=[rs_row(status="DROPPED")]), "--house", "rs")
    assert second["documents"] == first["documents"] and second["documents"][0]["sha256"]


def test_twin_rows_keep_their_keys_when_the_site_reorders_them(run):
    a, b, c = (rs_row(extent=text) for text in ("(a) one", "(b) two", "(c) three"))
    first, _ = run(Site(rs=[a, b]), "--house", "rs")
    keys = {r["text"]: r["key"] for r in first}
    assert len(set(keys.values())) == 2
    assert run(Site(rs=[b, a]), "--house", "rs")[0] == []
    assert run(Site(rs=[b]), "--house", "rs")[0] == []  # the first row went away
    (changed,), _ = run(Site(rs=[{**b, "status": "DROPPED"}, a]), "--house", "rs")
    assert changed["key"] == keys["(b) two"]
    (new,), _ = run(Site(rs=[c, {**b, "status": "DROPPED"}, a]), "--house", "rs")
    assert new["text"] == "(c) three" and new["key"] not in keys.values()
