# SPDX-License-Identifier: MIT
"""The ``dspace`` command, against a fake DSpace 7 server."""

from __future__ import annotations

import json
import sys

import pytest

from commoner_probe import cli, dspace_rest, schemas
from commoner_probe.corpus import Corpus
from tests.test_indiacode import ACT, AMENDMENT, ORPHAN, PDF, FakeSite

jsonschema = pytest.importorskip("jsonschema")
SECTIONS_OUT = "-dc.identifier.collection:SECTION"


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(site, *extra):
        monkeypatch.setattr(dspace_rest, "make_session", lambda: site)
        argv = ["commoner-probe", "dspace", "--out", str(tmp_path / "out"), "--base-url", "https://x.gov.in/",
                "--portal-name", "x", "--sleep", "0", *extra]
        code = None
        try:
            monkeypatch.setattr(sys, "argv", argv)
            cli.main()
        except SystemExit as exc:
            code = exc.code
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()], code
    go.out = tmp_path / "out"
    return go


def site(**kwargs):
    return FakeSite([ACT, AMENDMENT, ORPHAN], **kwargs)


def test_records_carry_all_metadata_and_files(run):
    records, code = run(site(), f"--query={SECTIONS_OUT}")
    assert code in (None, 0)
    assert [r["status"] for r in records] == ["metadata_only", "metadata_only", "no_files"]
    assert records[0]["key"] == "DSPACE_REST|x|123456789/614915"
    assert records[0]["metadata"]["dc.identifier.givenid"] == ["197939"]
    assert records[0]["files"][0]["name"] == "1979-39.pdf"
    for r in records:
        jsonschema.validate(r, schemas.load("manifest_dspace_rest"))
    assert [r.handle for r in Corpus(run.out).manifest_dspace_rest()] == [r["handle"] for r in records]


def test_a_second_run_downloads_what_the_first_only_listed(run):
    run(site(), f"--query={SECTIONS_OUT}")
    records, code = run(site(), f"--query={SECTIONS_OUT}", "--download")
    assert code in (None, 0)
    assert [r["status"] for r in records] == ["downloaded", "downloaded"]  # no_files is done
    for r in records:
        assert (run.out / r["downloads"][0]["dest"]).read_bytes() == PDF
        jsonschema.validate(r, schemas.load("manifest_dspace_rest"))
    assert run(site(), f"--query={SECTIONS_OUT}", "--download")[0] == []


@pytest.mark.parametrize("body", [b"", b"%PDF-1.7 cut", b"<!DOCTYPE html><html>no"])
def test_a_file_that_is_not_whole_is_an_error_and_is_asked_for_again(run, body):
    records, code = run(site(body=body), f"--query={SECTIONS_OUT}", "--download", "--max-records", "1")
    assert records[0]["status"] == "error" and "did not arrive" in code
    assert not list(run.out.rglob("*.pdf"))
    assert run(site(), f"--query={SECTIONS_OUT}", "--download", "--max-records", "1")[0][0]["status"] == "downloaded"


def test_a_short_listing_keeps_its_records_and_fails(run):
    records, code = run(site(short=2), f"--query={SECTIONS_OUT}")
    assert len(records) == 3 and "counted 5 items and listed 3" in code


def test_a_query_or_a_scope_is_required(run):
    records, code = run(site())
    assert records == [] and "a million items" in code


def test_a_handle_scope_is_looked_up(run):
    fake = site()
    run(fake, f"--query={SECTIONS_OUT}", "--scope", "123456789/38")
    assert fake.calls[0][1] == {"id": "123456789/38"}
    assert fake.calls[1][1]["scope"] == "u-state"


def test_a_dry_run_writes_nothing(run):
    records, _ = run(site(), f"--query={SECTIONS_OUT}", "--dry-run")
    assert {r["status"] for r in records} == {"dry_run"} and not run.out.exists()


def test_a_portal_name_is_a_slug(run):
    assert "lowercase" in run(site(), "--query", "x", "--portal-name", "../x")[1]


def test_an_item_with_more_files_than_one_page_gives_them_all():
    def stream(n):
        return {"uuid": f"s{n}", "name": f"{n}.pdf", "_links": {"content": {"href": f"https://x.gov.in/{n}"}}}

    class Paged:
        def get(self, url, *, params, **kwargs):
            if url.endswith("/core/bundles/b1/bitstreams"):
                start = params["page"] * 100
                body = {"_embedded": {"bitstreams": [stream(n) for n in range(start, min(start + 100, 230))]},
                        "page": {"totalPages": 3}}
            else:
                assert params["embed.size"] == "bundles/bitstreams=100"
                listing = {"_embedded": {"bitstreams": [stream(n) for n in range(100)]}, "page": {"totalElements": 230}}
                item = {"uuid": "i1", "_embedded": {"bundles": {"_embedded": {"bundles": [
                    {"uuid": "b1", "name": "ORIGINAL", "_embedded": {"bitstreams": listing}}]}}}}
                body = {"_embedded": {"searchResult": {"page": {"totalElements": 1}, "_embedded": {
                    "objects": [{"_embedded": {"indexableObject": item}}]}}}}
            return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: body})()

    (item,) = dspace_rest.DSpaceRest("https://x.gov.in/server/api", session=Paged(), sleep=0).search(with_files=True)
    assert [f["name"] for f in dspace_rest.files(item)] == [f"{n}.pdf" for n in range(230)]
    item["_embedded"]["bundles"]["_embedded"]["bundles"][0]["_embedded"]["bitstreams"]["_embedded"]["bitstreams"].pop()
    with pytest.raises(dspace_rest.IncompleteListing, match="counted 230 bitstreams and listed 229"):
        dspace_rest.files(item)
