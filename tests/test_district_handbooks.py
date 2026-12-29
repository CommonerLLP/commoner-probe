# SPDX-License-Identifier: MIT
"""The handbook catalogue, against pages cut from the live site on 2026-12-29."""

from __future__ import annotations

import json

import pytest

from commoner_probe import cli, district_handbooks, schemas
from commoner_probe.corpus import Corpus
from commoner_probe.district_handbooks import read_literal, same_book

jsonschema = pytest.importorskip("jsonschema")
SHA = "43ef138aee804b78a510386f737676e167204ba5d8be0a5e44f9c3232063af69"


def book(file_id, label="Handbook", also="[]", note="null"):
    return (f'{{file_id:"{file_id}",label:"{label}",cover_name:null,also:{also},'
            f'url:"https://cdn.example/objects/sha256/{SHA}",byte_size:19898815,note:{note}}}')


def dist(year, name, books="", missing="", enumerated="true", coverage='"complete"', note='""'):
    return (f'{{district_id:"{year}-{name.lower()}",name:"{name}",enumerated:{enumerated},note:{note},'
            f'books:[{books}],missing:[{missing}],coverage:{coverage}}}')


def counts(districts, held, missing=0, skipped=0, complete=0, partial=0, none=0):
    return (f"{{districts:{districts},held:{held},withMissing:{missing},notEnumerated:{skipped},"
            f"complete:{complete},partial:{partial},none:{none}}}")


def script(data):
    return ('<html><script>{ kit.start(app, element, {\n node_ids: [0, 3],\n data: [null,' + data
            + '],\n form: null }); }</script></html>')


GAP = '{what:"",kind:"missing",basis:"ISDED lists this district; no handbook is held."}'
FRONT = script('{type:"data",data:{years:[{year:1951,counts:' + counts(1, 1, skipped=1, complete=1) + '},{year:1961,counts:'
               + counts(2, 1, 1, complete=1, none=1) + '},{year:1971,counts:' + counts(2, 2, complete=2) + '}]},uses:{}}')
PAGES = {
    "": FRONT,
    "1951/": script('{type:"data",data:{census:{year:1951,states:[{state:"Madras",districts:['
                    + dist(1951, "Madras", book("pdf-1")) + ","
                    + dist(1951, "Karaikal", enumerated="false", coverage="null", note='"French territory."')
                    + "]}]}},uses:{}}"),
    "1961/": script('{type:"data",data:{census:{year:1961,states:[{state:"Gujarat",districts:['
                    + dist(1961, "Ahmedabad", book("pdf-59")) + ","
                    + dist(1961, "Dangs", missing=GAP, coverage='"none"') + "]}]}},uses:{}}"),
    # A value used twice becomes a function argument. This one also holds code characters.
    "1971/": script('(function(a,b){b.districts=2;b.held=2;return {type:"data",data:{census:{year:1971,states:['
                    '{state:"Andhra Pradesh",districts:['
                    + dist(1971, "Guntur", book("pdf-7", also='[{district_id:"1971-nellore",name:"Nellore"}]', note="a"))
                    + "," + dist(1971, "Nellore", book("pdf-7", note="a")) + '],counts:b}]}},uses:{}}}'
                    '("Book for Prakasam, {formed: 1970}; return }(x))] \\"a\\"",{}))'),
}


class Site:
    def __init__(self, **changed):
        self.pages = {**PAGES, **{k.strip("_") + "/" if k != "front" else "": v for k, v in changed.items()}}

    def get(self, url, **kwargs):
        body = self.pages[url.removeprefix(district_handbooks.BASE_URL)]
        return type("R", (), {"text": body, "raise_for_status": lambda self: None})()


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(*extra, site=None):
        monkeypatch.setattr(district_handbooks, "make_session", lambda: site or Site())
        monkeypatch.setattr("sys.argv", ["commoner-probe", "district-handbooks", "--out", str(tmp_path / "out"),
                                         "--sleep", "0", *extra])
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()], code
    go.out = tmp_path / "out"
    return go


def test_every_census_gives_districts_and_books_apart(run):
    records, code = run()
    assert not code
    for record in records:
        jsonschema.validate(record, schemas.load("manifest_census_handbook"))
    districts = [r for r in records if r["kind"] == "census_handbook_district"]
    books = [r for r in records if r["kind"] == "census_handbook_book"]
    assert (len(districts), len(books), len({b["file_id"] for b in books})) == (6, 4, 3)
    ahmedabad = next(b for b in books if b["district_id"] == "1961-ahmedabad")
    assert (ahmedabad["expected_sha256"], ahmedabad["expected_bytes"]) == (SHA, 19898815)
    assert next(b for b in books if b["district"] == "Guntur")["also_covers"] == ["1971-nellore"]
    assert {b["note"] for b in books if b["census_year"] == 1971} == {
        'Book for Prakasam, {formed: 1970}; return }(x))] "a"'}
    karaikal = next(d for d in districts if d["district"] == "Karaikal")
    assert (karaikal["enumerated"], karaikal["coverage"], karaikal["note"]) == (False, None, "French territory.")
    assert len(list(Corpus(run.out).manifest_census_handbooks())) == 10
    assert run() == ([], 0)


def test_filters_and_the_book_limit(run):
    assert [r["district"] for r in run("--years", "1961", "--state", "gujarat", "--district", "dangs")[0]] == ["Dangs"]
    assert sum("file_id" in r for r in run("--max-books", "2", "--dry-run")[0]) == 2
    assert "keep the spelling" in run("--years", "1961", "--district", "Ahmadabad")[1]
    assert "no census of 1931" in run("--years", "1931")[1]


def test_a_run_without_the_known_book_fails(run):
    gone = PAGES["1961/"].replace(book("pdf-59"), "").replace('coverage:"complete"', 'coverage:"none"')
    front = FRONT.replace(counts(2, 1, 1, complete=1, none=1), counts(2, 0, 1, none=2))
    records, code = run("--years", "1971", site=Site(_1961=gone, front=front))
    assert records == [] and "1961-ahmedabad has no book" in code


def test_a_page_that_disagrees_with_the_totals_fails(run):
    short = PAGES["1971/"].replace("," + dist(1971, "Nellore", book("pdf-7", note="a")), "")
    records, code = run("--years", "1971", site=Site(_1971=short))
    assert records == [] and "1 listed, 2 counted" in code


@pytest.mark.parametrize("page", ["<html>Down for maintenance</html>", script("{type:1}"),
                                  script('{states:[{state:zz}]}'),
                                  script('(function(a){return {states:[{state:zz}]}}("x"))')])
def test_a_changed_page_is_an_error(page):
    with pytest.raises(LookupError):
        read_literal(page, "states")


def test_the_census_office_catalogue_is_compared_by_name_year_and_state(run, monkeypatch):
    titles = {"A": "District Census Handbook, 11 Ahmedabad - Census 1961",
              "B": "District Census Handbook, Ahmedabad, Part X-A & B, Series-5 - Census 1971",
              "C": "Census of India 1961 - Dangs"}

    def search(self, *, query, max_studies):
        assert query == "District Census Handbook Ahmedabad"
        return [{"idno": k, "title": v} for k, v in titles.items()], len(titles)

    monkeypatch.setattr(district_handbooks.NadaClient, "search", search)
    records, _ = run("--years", "1961", "--district", "Ahmedabad", "--compare-orgi")
    assert records[0]["orgi_studies"] == [{"idno": "A", "title": titles["A"]}]
    # A later run that does not compare keeps the earlier answer.
    assert run("--years", "1961", "--district", "Ahmedabad") == ([], 0)
    monkeypatch.setattr(district_handbooks.NadaClient, "search", lambda self, **kw: ([], 9))
    assert "found 9 studies and gave 0" in run("--district", "Ahmedabad", "--compare-orgi")[1]


def test_two_states_can_share_a_district_name():
    title = "Census of India 2011 - Himachal Pradesh - Series 03 - Part XII A - District Census Handbook, Bilaspur"
    states = ["Chhattisgarh", "Himachal Pradesh"]
    assert same_book(title, year=2011, district="Bilaspur", state="Himachal Pradesh", states=states)
    assert not same_book(title, year=2011, district="Bilaspur", state="Chhattisgarh", states=states)
    assert not same_book(title, year=2001, district="Bilaspur", state="Himachal Pradesh", states=states)
