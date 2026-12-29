# SPDX-License-Identifier: MIT
"""One HTTP 429 from the Wayback Machine ends this process's requests to it."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from commoner_probe import cli, wayback, wayback_recover
from commoner_probe import http_client as hc

SITE = "https://x.gov.in"
INDEX = [["original", "timestamp", "statuscode", "length"]] + [
    [f"{SITE}/{n}.pdf", stamp, "200", "100"] for n in range(5) for stamp in ("20200101000000", "20210101000000")]


@pytest.fixture
def archive(monkeypatch):
    """A real session whose transport is replaced. ``asked`` holds what was sent."""
    pytest.importorskip("requests")
    asked, waits = [], []

    class Base:
        def __init__(self):
            self.headers, self.verify = {}, True

        def mount(self, *_):
            pass

        def request(self, method, url, **kwargs):
            asked.append(url)
            response = hc.requests.Response()
            listing = "/cdx/" in url and archive_state["index"]
            response.status_code = 200 if listing else archive_state["status"]
            response.raw = io.BytesIO(json.dumps(INDEX).encode() if listing else b"no")
            return response

    archive_state = {"index": True, "status": 429, "asked": asked, "waits": waits}
    monkeypatch.setattr(hc, "_make_base_session", Base)
    monkeypatch.setattr(hc, "_refused_by", set())
    monkeypatch.setattr(hc, "_last_request_by_domain", {})
    monkeypatch.setattr(hc, "is_safe_url", lambda url: True)
    monkeypatch.setattr(hc, "_get_robot_parser", lambda *a, **k: type("R", (), {"can_fetch": lambda *_: True})())
    monkeypatch.setattr(hc.time, "sleep", waits.append)
    return archive_state


def test_one_refused_file_ends_the_run_and_every_file_says_throttled(archive, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["commoner-probe", "wayback-recover", "--out", str(tmp_path), "--host", "x.gov.in"])
    with pytest.raises(SystemExit, match="refused 5 file"):
        cli.main()
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["status"] for r in rows] == ["throttled"] * 5
    assert len(archive["asked"]) == 2  # the index, and one file


def test_a_refused_index_is_asked_once_and_is_never_read_as_empty(archive):
    archive["index"] = False
    with pytest.raises(wayback_recover.IndexUnavailable, match="fewer requests"):
        list(wayback_recover.recover("unused", host="x.gov.in"))
    with pytest.raises(wayback.IndexUnavailable, match="fewer requests"):
        list(wayback.iter_captures(SITE))
    assert wayback.recheck(SITE, "digest")["reason"] == "index-unavailable"
    assert len(archive["asked"]) == 1


def test_requests_to_the_archive_are_five_seconds_apart_and_others_are_not(archive):
    archive["status"] = 200
    session = hc.make_session(rate_limit_sec=0)
    for url in ("https://web.archive.org/web/1/a", "https://web.archive.org/web/1/b", SITE, SITE):
        session.get(url)
    assert len(archive["waits"]) == 1
    assert archive["waits"][0] == pytest.approx(5, abs=0.5)


def test_an_outage_is_one_request_for_each_try_of_the_caller(archive):
    archive["status"] = 503
    with pytest.raises(RuntimeError, match="503"):
        hc.make_session(rate_limit_sec=0).get("https://web.archive.org/web/1/a")
    assert len(archive["asked"]) == 1


def test_the_client_without_the_extra_stops_too(archive, monkeypatch):
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url, 429, "slow down", {}, io.BytesIO(b""))

    monkeypatch.setattr(hc.urllib.request, "build_opener", lambda *_: Opener())
    session = hc.StdlibSession()
    for _ in range(3):
        with pytest.raises(hc.ArchiveRefused):
            session.get("https://web.archive.org/web/1/a")
    assert len(calls) == 1
    assert session.get(SITE).status_code == 429  # another site keeps the caller's own handling
