# SPDX-License-Identifier: MIT
"""A web page that arrives in place of a file is never saved as the file."""

from __future__ import annotations

import io
import json

import pytest

from commoner_probe import http_client as hc
from commoner_probe.budget.probe import BudgetEndpoint, BudgetProbe
from commoner_probe.csr import dpe
from commoner_probe.dmft.mines import DmftEndpoint, MinesDmftProbe
from commoner_probe.dspace import LegacyDSpaceProbe
from commoner_probe.question_list_api import QuestionsListProbe
from commoner_probe.statute_dspace import IndiaCodeProbe
from commoner_probe.verbatim_pdf_api import DebateProbe

F5 = b'<!DOCTYPE html>\r\n<html><head><script>window["bobcmn"] = "10/TSPD/30"</script>'
PAGE = b"\n <HTML><title>Page not found</title>"
PDF = b"%PDF-1.7 ... %%EOF"


@pytest.mark.parametrize("body, page", [
    (F5, True), (PAGE, True), (b"\xef\xbb\xbf<!doctype html>", True),
    (PDF, False), (b"PK\x03\x04", False), (b"a,b\n<html>,2", False), (b"", False),
])
def test_is_web_page(body, page):
    assert hc.is_web_page(body) is page


def test_a_bot_filter_page_is_named_as_a_refusal():
    with pytest.raises(hc.ChallengeDetected, match="bot filter"):
        hc.refuse_web_page(F5, "https://x.gov.in/a.pdf")


def test_another_page_is_not_called_a_refusal():
    with pytest.raises(ValueError, match="a web page arrived, not the file"):
        hc.refuse_web_page(PAGE, "https://x.gov.in/a.pdf")
    hc.refuse_web_page(PDF, "https://x.gov.in/a.pdf")


class _Body(io.BytesIO):
    headers: dict = {}


class _Opener:
    def __init__(self, body):
        self.body = body

    def open(self, req, timeout=None):
        return _Body(self.body)


class _Session:
    def __init__(self, body):
        self.body = body

    def get(self, url, **kwargs):
        body = self.body

        class _Resp:
            status_code = 200
            headers: dict = {}
            text = ""

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=16384):
                yield body

        return _Resp()


RBI = BudgetEndpoint(
    source_name="rbi-state-finances", publisher="Reserve Bank of India", fiscal_year="2025-26",
    document_type="state_finances_study", section="Chapters", filename="a.pdf",
    url="https://rbidocs.rbi.org.in/a.pdf", media_type="application/pdf")


def test_budget_records_an_error_and_saves_nothing(tmp_path):
    record = BudgetProbe(tmp_path, sleep=0).download_endpoint(_Opener(F5), RBI, dry_run=False)
    assert record["status"] == "error"
    assert "bot filter" in record["error"]
    assert "sha256" not in record
    assert not list(tmp_path.rglob("*.pdf"))


def test_budget_replaces_a_page_that_an_earlier_version_saved(tmp_path):
    old = tmp_path / "rbi-state-finances" / "a.pdf"
    old.parent.mkdir()
    old.write_bytes(F5)
    record = BudgetProbe(tmp_path, sleep=0).download_endpoint(_Opener(PDF), RBI, dry_run=False)
    assert record["status"] == "downloaded"
    assert old.read_bytes() == PDF


@pytest.mark.parametrize("probe_class", [DebateProbe, QuestionsListProbe])
def test_parliament_pdfs(tmp_path, probe_class):
    probe = probe_class.__new__(probe_class)
    errors = []
    probe.out_dir = tmp_path
    probe.runlog = type("Log", (), {"record_error": lambda self, k, e: errors.append(str(e))})()
    probe.session = _Session(PAGE)
    dest = tmp_path / "a.pdf"
    assert probe._download_pdf("https://x.gov.in/a.pdf", dest) == (None, None)
    assert "not the file" in errors[0] and not dest.exists()

    dest.write_bytes(F5 + b" " * 2000)  # saved by an earlier version
    probe.session = _Session(PDF)
    assert probe._download_pdf("https://x.gov.in/a.pdf", dest)[0] == "a.pdf"
    assert dest.read_bytes() == PDF


def test_dspace_bitstreams(tmp_path):
    probe = LegacyDSpaceProbe.__new__(LegacyDSpaceProbe)
    probe.session, probe.base_url, probe.sleep, probe.pdf_dir, probe.out_dir = (
        _Session(PAGE), "https://x.gov.in", 0, tmp_path, tmp_path)
    record = {"handle_id": "1", "bitstream_paths": ["/b/a.pdf"], "downloads": []}
    with pytest.raises(ValueError, match="not the file"):
        probe.download_bitstreams(record)
    assert not list(tmp_path.rglob("*.pdf"))
    record["bitstream_paths"] = ["/b/a.html"]  # an item can hold a real web page
    probe.download_bitstreams(record)
    assert len(record["downloads"]) == 1


def test_india_code_instruments(tmp_path):
    probe = IndiaCodeProbe.__new__(IndiaCodeProbe)
    probe.session, probe.out_dir, probe.sleep = _Session(PAGE), tmp_path, 0
    record = {"source_url": "https://x.gov.in/a.pdf", "state": "WB", "act_handle": "1",
              "instrument_type": "act", "lang": "en", "filename": "a.pdf"}
    probe.download_instrument(record)
    assert record["status"] == "fetch_error" and "sha256" not in record
    assert not list(tmp_path.rglob("*.pdf"))


def test_dpe_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(dpe.urllib.request, "urlopen", lambda req, timeout=None: _Body(PAGE))
    monkeypatch.setattr(dpe, "is_safe_url", lambda url: True, raising=False)
    item = {"id": 7, "source_url": "https://x.gov.in/a.pdf", "guid": {"rendered": "https://x.gov.in/a.pdf"},
            "title": {"rendered": "t"}, "date": "2026-01-01T00:00:00"}
    with pytest.raises(ValueError, match="not the file"):
        dpe.DpeCsrProbe(tmp_path, sleep=0).download_item(item, dry_run=False)
    assert not list(tmp_path.rglob("*.pdf"))


@pytest.mark.parametrize("media_type, refused", [
    ("text/csv", True), ("application/json", True), ("text/html", False)])
def test_mines_reports_may_be_pages_but_data_files_may_not(tmp_path, media_type, refused):
    endpoint = DmftEndpoint(source_name="odisha", publisher="p", endpoint_kind="k",
                            filename="f", url="https://x.gov.in/f", media_type=media_type)
    probe = MinesDmftProbe(tmp_path, sleep=0)
    if refused:
        with pytest.raises(ValueError, match="not the file"):
            probe.download_endpoint(_Opener(PAGE), endpoint, dry_run=False)
    else:
        record = probe.download_endpoint(_Opener(PAGE), endpoint, dry_run=False)
        assert json.dumps(record) and record["status"] == "downloaded"
