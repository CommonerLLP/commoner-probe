# SPDX-License-Identifier: MIT
"""A web page that arrives in place of a file is never saved as the file."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from commoner_probe import http_client as hc
from commoner_probe import schemas
from commoner_probe.budget import probe as budget_probe
from commoner_probe.budget.probe import BudgetEndpoint, BudgetProbe
from commoner_probe.csr import dpe
from commoner_probe.dmft.mines import DmftEndpoint, MinesDmftProbe
from commoner_probe.dspace import LegacyDSpaceProbe
from commoner_probe.question_list_api import QuestionsListProbe
from commoner_probe.statute_dspace import IndiaCodeProbe
from commoner_probe.verbatim_pdf_api import DebateProbe
from commoner_probe.wayback import IndexUnavailable

jsonschema = pytest.importorskip("jsonschema")

F5 = b'<!DOCTYPE html>\r\n<html><head><script>window["bobcmn"] = "10/TSPD/30"</script>'
PAGE = b"\n <HTML><title>Page not found</title>"
PDF = b"%PDF-1.7 ... %%EOF"


@pytest.mark.parametrize("body, page", [
    (F5, True), (PAGE, True), (b"\xef\xbb\xbf<!doctype html>", True),
    (b'<?xml version="1.0"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0//EN">', True),
    (b"<!-- a --><!-- b -->\n<html>", True), (b"<!DOCTYPE\nhtml>", True),
    (b'<?xml version="1.0"?><rss></rss>', False), (b"<!-- never closed", False),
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


def _archive(monkeypatch, captures, bodies):
    """Fake the Internet Archive: a capture list, and a body for each timestamp."""
    def iter_captures(url, **kwargs):
        if isinstance(captures, Exception):
            raise captures
        for timestamp, mimetype in captures:
            yield {"timestamp": timestamp, "original": url, "mimetype": mimetype,
                   "snapshot_url": f"https://web.archive.org/web/{timestamp}/{url}"}

    asked = []

    def get_capped(session, url, **kwargs):
        timestamp = url.split("/web/")[1][:14]
        assert f"{timestamp}id_/" in url  # the stored bytes, not a rewritten page
        asked.append(timestamp)
        return bodies[timestamp]

    monkeypatch.setattr(budget_probe, "iter_captures", iter_captures)
    monkeypatch.setattr(budget_probe, "get_capped", get_capped)
    return asked


def _download(tmp_path):
    return BudgetProbe(tmp_path, sleep=0).download_endpoint(_Opener(F5), RBI, dry_run=False)


def test_a_refused_budget_file_comes_from_the_archive_and_says_so(tmp_path, monkeypatch):
    asked = _archive(monkeypatch, [
        ("20260101000000", "application/pdf"), ("20260124073831", "application/pdf"),
        ("20260213130559", "text/html")], {"20260124073831": PDF})
    record = _download(tmp_path)
    assert asked == ["20260124073831"]  # the newest file, and never the bot page
    assert record["status"] == "downloaded"
    assert record["url"] == RBI.url
    assert record["wayback_url"] == f"https://web.archive.org/web/20260124073831/{RBI.url}"
    assert record["wayback_timestamp"] == "20260124073831"
    assert (tmp_path / "rbi-state-finances" / "a.pdf").read_bytes() == PDF
    jsonschema.validate(record, schemas.load("manifest_budget"))


def test_a_cut_or_false_archive_copy_is_passed_over(tmp_path, monkeypatch):
    _archive(monkeypatch, [(t, "application/pdf") for t in (
        "20260101000000", "20260102000000", "20260103000000")], {
        "20260101000000": PDF, "20260102000000": b"%PDF-1.7 cut short", "20260103000000": F5})
    assert _download(tmp_path)["wayback_timestamp"] == "20260101000000"


def test_a_spreadsheet_cut_short_is_not_whole():
    whole = io.BytesIO()
    with zipfile.ZipFile(whole, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>" * 50)
    assert budget_probe._is_whole(whole.getvalue(), ".xlsx")
    assert not budget_probe._is_whole(whole.getvalue()[:-30], ".xlsx")
    assert not budget_probe._is_whole(F5, ".xls")
    assert not budget_probe._is_whole(b"", ".xls")


def test_a_second_run_still_says_the_file_came_from_the_archive(tmp_path, monkeypatch):
    _archive(monkeypatch, [("20260124073831", "application/pdf")], {"20260124073831": PDF})
    probe = BudgetProbe(tmp_path, sleep=0)
    first = probe.download_endpoint(_Opener(F5), RBI, dry_run=False)
    probe.append_manifest(first)
    second = probe.download_endpoint(_Opener(F5), RBI, dry_run=False)
    assert second["status"] == "skipped_exists"
    assert second["wayback_url"] == first["wayback_url"]


@pytest.mark.parametrize("captures, reason", [
    ([("20260213130559", "text/html")], "gave no whole copy"),
    (IndexUnavailable("the index could not be read"), "the index could not be read"),
])
def test_without_an_archive_copy_nothing_is_saved(tmp_path, monkeypatch, captures, reason):
    _archive(monkeypatch, captures, {})
    record = _download(tmp_path)
    assert record["status"] == "error"
    assert "bot filter" in record["error"] and reason in record["error"]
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
    probe.download_bitstreams(record)
    assert record["status"] == "error" and "not the file" in record["error"]
    assert not list(tmp_path.rglob("*.pdf"))
    del record["error"]
    record["bitstream_paths"] = ["/b/a.html"]  # an item can hold a real web page
    probe.download_bitstreams(record)
    assert len(record["downloads"]) == 1


def test_india_code_instruments(tmp_path):
    probe = IndiaCodeProbe.__new__(IndiaCodeProbe)
    probe.session, probe.out_dir, probe.sleep = _Session(PAGE), tmp_path, 0
    record = {"key": "INDIACODE|38|2|act|f", "item_handle": "2",
              "source_url": "https://x.gov.in/a.pdf", "state": "WB", "act_handle": "1",
              "instrument_type": "act", "lang": "en", "filename": "a.pdf"}
    probe.download_instrument(record)
    assert record["status"] == "fetch_error" and "sha256" not in record
    assert not list(tmp_path.rglob("*.pdf"))


def test_dpe_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(dpe.urllib.request, "urlopen", lambda req, timeout=None: _Body(PAGE))
    monkeypatch.setattr(dpe, "is_safe_url", lambda url: True, raising=False)
    item = {"id": 7, "source_url": "https://x.gov.in/a.pdf", "guid": {"rendered": "https://x.gov.in/a.pdf"},
            "title": {"rendered": "t"}, "date": "2026-01-01T00:00:00"}
    record = dpe.DpeCsrProbe(tmp_path, sleep=0).download_item(item, dry_run=False)
    assert record["status"] == "error" and "not the file" in record["error"]
    jsonschema.validate(record, schemas.load("manifest_dpe_csr"))
    assert not list(tmp_path.rglob("*.pdf"))


@pytest.mark.parametrize("media_type, refused", [
    ("text/csv", True), ("application/json", True), ("text/html", False)])
def test_mines_reports_may_be_pages_but_data_files_may_not(tmp_path, media_type, refused):
    endpoint = DmftEndpoint(source_name="odisha-dmf", publisher="p", endpoint_kind="static_csv",
                            filename="f", url="https://x.gov.in/f", media_type=media_type)
    probe = MinesDmftProbe(tmp_path, sleep=0)
    record = probe.download_endpoint(_Opener(PAGE), endpoint, dry_run=False)
    assert record["status"] == ("error" if refused else "downloaded")
    assert ("sha256" in record) is not refused
    jsonschema.validate(record, schemas.load("manifest_mines_dmft"))


@pytest.mark.parametrize("probe_class, row, retry", [
    (DebateProbe, {"fetch_status": "downloaded", "pdf_path": "a.pdf"}, "download_error"),
    (QuestionsListProbe, {"kind": "question_list", "fetch_status": "downloaded",
                          "pdf_path": "a.pdf"}, "download_error"),
    (IndiaCodeProbe, {"status": "downloaded", "dest": "a.pdf"}, "fetch_error"),
    (LegacyDSpaceProbe, {"status": "downloaded", "downloads": [{"dest": "a.pdf"}]}, "error"),
])
def test_a_page_an_earlier_version_saved_is_not_finished(tmp_path, probe_class, row, retry):
    probe = probe_class.__new__(probe_class)
    probe.out_dir, probe.manifest = tmp_path, tmp_path / "manifest.jsonl"
    probe.manifest.write_text(json.dumps({"key": "k", **row}) + "\n")
    terminal = getattr(probe, "_TERMINAL_STATUSES", None) or probe._ALWAYS_TERMINAL_STATUSES
    (tmp_path / "a.pdf").write_bytes(F5)
    assert probe.load_seen() == {"k": retry}
    assert retry not in terminal
    (tmp_path / "a.pdf").write_bytes(PDF)
    assert probe.load_seen() == {"k": "downloaded"}
    (tmp_path / "a.pdf").unlink()  # a corpus whose files moved is still finished
    assert probe.load_seen() == {"k": "downloaded"}
