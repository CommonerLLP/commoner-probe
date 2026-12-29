# SPDX-License-Identifier: MIT
"""The ``dataverse`` command, against answers in the shape of Harvard's on 2026-12-29."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager

import pytest

from commoner_probe import cli, dataverse, schemas
from commoner_probe.corpus import Corpus

jsonschema = pytest.importorskip("jsonschema")
DOI = "doi:10.7910/DVN/VCIN8G"
PLAIN, UPLOAD, SERVED = b"a,b\n1,2\n", b"x,y\n3,4\n", b"x\ty\n3\t4\n\n"


def md5(body):
    return hashlib.md5(body).hexdigest()


def entry(number, name, body, **extra):
    data = {"id": number, "filename": name, "contentType": "text/csv", "filesize": len(body),
            "checksum": {"type": "MD5", "value": md5(body)}, "tabularData": False, **extra.pop("data", {})}
    return {"label": name, "restricted": False, "dataFile": data, **extra}


TABLE = entry(2, "2. teachers.tab", UPLOAD, data={
    "filesize": len(SERVED), "tabularData": True, "originalFileName": "2. teachers.csv",
    "originalFileFormat": "text/comma-separated-values", "originalFileSize": len(UPLOAD)})


class Site:
    def __init__(self, entries=None, *, bodies=None, status=200, headers=None, meta=None):
        self.entries = entries or [entry(1, "1a. dictionary.csv", PLAIN), TABLE]
        self.bodies = {"1": PLAIN, "2": SERVED, "2?format=original": UPLOAD, **(bodies or {})}
        self.status, self.headers, self.meta, self.asked = status, headers or {}, meta, []

    def get(self, url, **kwargs):
        if "/api/datasets/" in url:
            answer = {"status": "OK", "data": {"latestVersion": {
                "versionNumber": 1, "versionMinorNumber": 0, "releaseTime": "2026-11-18T22:21:50Z",
                "license": {"name": "CC0 1.0", "uri": "http://creativecommons.org/publicdomain/zero/1.0"},
                "metadataBlocks": {"citation": {"fields": [{"typeName": "title", "value": "School data"}]}},
                "files": self.entries}}}
            body = json.dumps(answer).encode() if self.meta is None else self.meta
            return Resp(body, self.status, self.headers)
        name = url.rsplit("/", 1)[-1]
        self.asked.append(name)
        return Resp(self.bodies[name])


class Resp:
    def __init__(self, body, status=200, headers=None):
        self.body, self.status_code, self.headers = body, status, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1):
        for start in range(0, len(self.body), 3):
            yield self.body[start:start + 3]

    def close(self):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(site, *extra):
        monkeypatch.setattr(dataverse, "make_session", lambda: site)
        monkeypatch.setattr("sys.argv", ["commoner-probe", "dataverse", "--out", str(tmp_path / "out"),
                                         "--doi", DOI, "--sleep", "0", *extra])
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()], code
    go.out = tmp_path / "out"
    go.log = lambda: [json.loads(x)["status"] for x in (go.out / "_runs.jsonl").read_text().splitlines()]
    return go


def test_every_file_is_checked_and_a_table_comes_as_uploaded(run):
    site = Site()
    records, code = run(site, "--all")
    assert not code and site.asked == ["1", "2?format=original"]
    assert [r["name"] for r in records] == ["1a. dictionary.csv", "2. teachers.csv"]
    for r, body in zip(records, (PLAIN, UPLOAD), strict=True):
        jsonschema.validate(r, schemas.load("manifest_dataverse"))
        assert (run.out / r["path"]).read_bytes() == body
        assert (r["sha256"], r["verified_by"]) == (hashlib.sha256(body).hexdigest(), "MD5")
    assert records[0]["license"] == "CC0 1.0" and records[0]["dataset_version"] == "1.0"
    assert [r.file_id for r in Corpus(run.out).manifest_dataverse()] == [1, 2]
    for row in (run.out / "_runs.jsonl").read_text().splitlines():
        jsonschema.validate(json.loads(row), schemas.load("runs"))


def test_without_a_choice_the_run_only_lists(run):
    site = Site()
    assert [r["status"] for r in run(site)[0]] == ["listed", "listed"] and site.asked == []
    assert run(Site())[0] == []  # nothing changed


def test_a_file_that_is_still_right_is_not_fetched_again(run):
    records, _ = run(Site(), "--all")
    assert run(site := Site(), "--all")[0] == [] and site.asked == []
    assert run(Site())[0] == []  # a later listing keeps the saved file's row
    (run.out / records[0]["path"]).write_bytes(b"a,b\n1,3\n")  # same size
    assert run(site := Site(), "--all") == ([], 0) and site.asked == ["1"]
    assert (run.out / records[0]["path"]).read_bytes() == PLAIN
    assert len(run(site := Site(), "--files", "1", "--force")[0]) == 1 and site.asked == ["1"]


@pytest.mark.parametrize("body, reason", [
    (b"a,b\n1,9\n", "the MD5 is"), (b"a,b\n", "4 bytes arrived"), (b"", "0 bytes arrived")])
def test_a_wrong_file_is_deleted_and_the_others_still_arrive(run, body, reason):
    records, code = run(Site(bodies={"1": body}), "--all")
    assert [r["status"] for r in records] == ["error", "downloaded"]
    assert reason in records[0]["error"] and "did not arrive" in code
    jsonschema.validate(records[0], schemas.load("manifest_dataverse"))
    assert [p.name for p in (run.out / "files").rglob("*") if p.is_file()] == ["2_2._teachers.csv"]
    assert run.log() == ["partial"]
    assert run(Site(), "--all")[0][0]["status"] == "downloaded"


@pytest.mark.parametrize("site", [
    Site(status=202, headers={"x-amzn-waf-action": "challenge"}, meta=b""), Site(status=202, meta=b"")])
def test_a_bot_check_is_not_an_empty_dataset(run, site):
    records, code = run(site, "--all")
    assert records == [] and "dataverse:" in code and run.log() == ["failed"]


def test_a_dataset_that_does_not_exist_is_an_error(run):
    records, code = run(Site(status=404), "--all")
    assert records == [] and "HTTP 404" in code


def test_a_large_file_needs_a_higher_limit(run):
    records, code = run(site := Site(), "--files", "1a. dictionary.csv", "--max-bytes", "7")
    assert "--max-bytes" in records[0]["error"] and site.asked == [] and code
    assert run(Site(), "--files", "1", "--max-bytes", "8")[1] == 0


def test_a_stream_longer_than_the_limit_stops(run):
    unknown = entry(1, "x.csv", PLAIN, data={"filesize": None})
    records, _ = run(Site([unknown]), "--all", "--max-bytes", "5")
    assert "ResponseTooLarge" in records[0]["error"] and not list(run.out.rglob("*.part"))


def test_a_restricted_file_is_named_and_not_asked_for(run):
    records, code = run(site := Site([entry(1, "secret.csv", PLAIN, restricted=True)]), "--all")
    assert records[0]["status"] == "restricted" and site.asked == [] and not code


def test_an_unknown_file_names_the_ones_that_exist(run):
    records, code = run(Site(), "--files", "nope.csv")
    assert records == [] and "nope.csv" in code and "2. teachers.csv" in code


def test_a_dry_run_writes_nothing(run):
    assert len(run(Site(), "--all", "--dry-run")[0]) == 2 and not run.out.exists()


def test_another_checksum_and_a_name_that_climbs_out(run):
    body = b"z"
    odd = entry(1, "../../x.csv", body, data={"checksum": {"type": "SHA-1", "value": hashlib.sha1(body).hexdigest()}})
    (record,), code = run(Site([odd], bodies={"1": body}), "--all")
    assert not code and record["verified_by"] == "SHA-1"
    assert (run.out / record["path"]).resolve().is_relative_to((run.out / "files").resolve())


@pytest.mark.parametrize("value", ["10.7910/DVN/VCIN8G", "https://doi.org/10.7910/DVN/VCIN8G", f" {DOI} "])
def test_a_doi_in_any_usual_form(value):
    assert dataverse.normal_doi(value) == DOI


@pytest.mark.parametrize("value", ["", "VCIN8G", "https://dataverse.harvard.edu/dataset.xhtml", "10.7910/a&b=c?d"])
def test_what_is_not_a_doi(value):
    with pytest.raises(ValueError, match="is not a DOI"):
        dataverse.normal_doi(value)


def test_a_host_must_be_a_host_name(tmp_path):
    with pytest.raises(ValueError, match="not a host name"):
        dataverse.DataverseProbe(tmp_path, DOI, host="x.org/evil?")


def test_no_request_goes_through_the_http_cache(run):
    """A cache reads the whole body first, so the size limit would come too late."""
    class Cached(Site):
        off = False

        @contextmanager
        def cache_disabled(self):
            self.off = True
            yield
            self.off = False

        def get(self, url, **kwargs):
            assert self.off
            response = super().get(url, **kwargs)
            chunks = response.iter_content

            def streamed(chunk_size=1):
                for chunk in chunks(chunk_size):
                    assert self.off
                    yield chunk
            response.iter_content = streamed
            return response

    records, code = run(Cached(), "--all")
    assert not code and [r["status"] for r in records] == ["downloaded", "downloaded"]
