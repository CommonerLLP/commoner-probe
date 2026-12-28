from __future__ import annotations

import hashlib
import io
import json
import re
import urllib.error
import urllib.parse

import pytest

from commoner_probe.csr import mca
from commoner_probe.csr.mca import McaCsrProbe, parse_csrf_token
from commoner_probe.http_client import ChallengeDetected


@pytest.fixture(autouse=True)
def _no_dns_ssrf_guard(monkeypatch):
    """Keep unit tests DNS-free: the SSRF guard (Codex PR#11 fix) runs at
    each network-open site and the default mcacdm.nic.in URL would otherwise
    trigger a real DNS lookup. Guard behaviour itself is pinned with
    monkeypatched-guard tests below, which need no DNS."""
    monkeypatch.setattr(mca, "is_safe_url", lambda url: True)


def test_parse_csrf_token_reads_hidden_input() -> None:
    html = '<input type="hidden" name="csrf_test_name" value="token-123">'
    assert parse_csrf_token(html) == "token-123"


def test_parse_csrf_token_reads_live_cdm_field_name() -> None:
    html = '<input type="hidden" name="csrf_token" id="csrf_token" value="live-token">'
    assert parse_csrf_token(html) == "live-token"


def test_dry_run_does_not_open_network_or_write_manifest(tmp_path, monkeypatch) -> None:
    probe = McaCsrProbe(tmp_path, sleep=0)

    def fail_init_session():
        raise AssertionError("dry-run should not initialize a network session")

    monkeypatch.setattr(probe, "init_session", fail_init_session)

    records = probe.probe_years(["2022-23"], dry_run=True)

    assert records[0]["status"] == "dry_run"
    assert not (tmp_path / "manifest.jsonl").exists()


PAGE = """
<form id="exportFormia"><input type="hidden" name="csrf_token" value="tok">
  <img src="captcha.php?context=ia_master"></form>
<form id="exportForm" method="POST">
  <input type="hidden" name="csrf_token" value="tok">
  <input type='checkbox' name='financialyear[]' value='all'>
  <input type='checkbox' name='financialyear[]' value='FY 2021-22'>
  <input type='checkbox' name='financialyear[]' value='FY 2022-23'>
  <input type='checkbox' name='psu_non_psu[]' value='all'>
  <input type='checkbox' name='psu_non_psu[]' value='PSU'>
  <input type="hidden" name="captcha_context" value="dynamic_csr">
  <img src="captcha.php?context=dynamic_csr" class="captcha-img">
  <input type="text" name="captcha_input">
</form>
<form id="exportFormstate"><input type="checkbox" name="state[]" value="Goa"></form>
"""
BODY = (
    b'"Company Name","Financial Year",PSU/Non-PSU,"CSR State",'
    b'"CSR Development Sector","CSR Sub Development Sector",'
    b'"Project Amount Spent (In INR Cr.)"\n'
    b'"Example Ltd","FY 2022-23",Non-PSU,"Gujarat","Education","Education",1.25\n'
)


class _Portal:
    """MCA's page, captcha and export. Accepts only the answer "right"."""

    def __init__(self, page=PAGE, body=BODY):
        self.page, self.body = page, body
        self.captchas: list[str] = []
        self.posts: list[dict[str, list[str]]] = []

    def open(self, req, timeout):
        if req.full_url.endswith("/csr-data"):
            return io.BytesIO(self.page.encode())
        if "captcha.php" in req.full_url:
            self.captchas.append(req.full_url)
            return io.BytesIO(b"PNG")
        assert req.full_url == "https://mcacdm.nic.in/cdm/export.php"
        posted = urllib.parse.parse_qs(req.data.decode("utf-8"))
        self.posts.append(posted)
        if "captcha.php" in self.page and posted.get("captcha_input") != ["right"]:
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", {},
                io.BytesIO(b'{"status":"error","message":"Invalid CAPTCHA code. Please try again."}'))
        return io.BytesIO(self.body)


def _probe(tmp_path, monkeypatch, portal, answers=None):
    typed = iter(answers or ())
    probe = McaCsrProbe(
        tmp_path, sleep=0, ask_captcha=(lambda image: next(typed)) if answers else None)
    monkeypatch.setattr(probe, "_build_opener", lambda: portal)
    return probe


def test_a_typed_captcha_downloads_the_year(tmp_path, monkeypatch) -> None:
    portal = _Portal()
    records = _probe(tmp_path, monkeypatch, portal, ["right"]).probe_years(["2022-23"])

    assert (tmp_path / "mca_csr_company_spend_2022-23.csv").read_bytes() == BODY
    assert portal.captchas == ["https://mcacdm.nic.in/captcha.php?context=dynamic_csr"]
    assert portal.posts == [{
        "csrf_token": ["tok"],
        "captcha_context": ["dynamic_csr"],
        "financialyear[]": ["FY 2022-23"],
        "psu_non_psu[]": ["all", "PSU"],
        "export": ["true"],
        "captcha_input": ["right"],
    }]
    lines = (tmp_path / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == records
    record = records[0]
    assert record["key"] == "MCA_CSR|FY 2022-23"
    assert record["status"] == "downloaded"
    assert record["sha256"] == hashlib.sha256(BODY).hexdigest()


def test_without_a_person_no_export_is_requested(tmp_path, monkeypatch) -> None:
    portal = _Portal()
    with pytest.raises(ChallengeDetected, match="a person must type it"):
        _probe(tmp_path, monkeypatch, portal).probe_years(["2022-23"])
    assert portal.captchas == portal.posts == []


def test_a_wrong_answer_gets_a_new_image(tmp_path, monkeypatch) -> None:
    portal = _Portal()
    _probe(tmp_path, monkeypatch, portal, ["wrong", " right "]).probe_years(["2022-23"])
    assert len(portal.captchas) == 2


def test_the_run_stops_after_three_wrong_answers(tmp_path, monkeypatch) -> None:
    portal = _Portal()
    with pytest.raises(ChallengeDetected, match="refused 3 captcha answers"):
        _probe(tmp_path, monkeypatch, portal, ["a", "b", "c", "right"]).probe_years(["2022-23"])
    assert len(portal.posts) == 3


def test_an_empty_answer_stops_the_run(tmp_path, monkeypatch) -> None:
    with pytest.raises(ChallengeDetected, match="no captcha answer"):
        _probe(tmp_path, monkeypatch, _Portal(), [" "]).probe_years(["2022-23"])


def test_a_finished_year_is_recorded_before_a_later_one_fails(tmp_path, monkeypatch) -> None:
    probe = _probe(tmp_path, monkeypatch, _Portal(), ["right", " "])
    with pytest.raises(ChallengeDetected):
        probe.probe_years(["2021-22", "2022-23"])
    lines = (tmp_path / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["year"] for line in lines] == ["2021-22"]


def test_a_file_saved_from_a_browser_is_recorded(tmp_path, monkeypatch) -> None:
    (tmp_path / "mca_csr_company_spend_2022-23.csv").write_bytes(BODY)
    records = _probe(tmp_path, monkeypatch, _Portal()).probe_years(["2022-23"])
    assert records[0]["status"] == "skipped_exists"
    assert records[0]["sha256"] == hashlib.sha256(BODY).hexdigest()


def test_a_changed_header_keeps_the_downloaded_file(tmp_path, monkeypatch) -> None:
    probe = _probe(tmp_path, monkeypatch, _Portal(body=b'"Company","District"\n1,2\n'), ["right"])
    with pytest.raises(ValueError, match='Its header is: "Company","District"'):
        probe.probe_years(["2022-23"])
    assert (tmp_path / "mca_csr_company_spend_2022-23.csv.rejected").exists()
    assert not (tmp_path / "mca_csr_company_spend_2022-23.csv").exists()


def test_a_year_that_mca_does_not_offer_names_the_years_it_does(tmp_path, monkeypatch) -> None:
    with pytest.raises(ValueError, match="does not offer FY 2030-31. It offers: FY 2021-22, FY 2022-23"):
        _probe(tmp_path, monkeypatch, _Portal(), ["right"]).probe_years(["2030-31"])


def test_a_page_without_a_captcha_needs_no_person(tmp_path, monkeypatch) -> None:
    page = re.sub(r'<img src="captcha[^>]*>', "", PAGE)
    portal = _Portal(page=page)
    assert _probe(tmp_path, monkeypatch, portal).probe_years(["2022-23"])[0]["status"] == "downloaded"
    assert "captcha_input" not in portal.posts[0]


def test_mca_csr_manifest_schema_is_bundled_and_validates_record(tmp_path) -> None:
    from commoner_probe import schemas
    from commoner_probe.validate import validate_corpus

    assert "manifest_mca_csr" in schemas.list_all()

    record = {
        "key": "MCA_CSR|FY 2022-23",
        "kind": "mca_csr_company_spend",
        "record_type": "mca_csr_company_spend",
        "year": "2022-23",
        "financial_year": "FY 2022-23",
        "filename": "mca_csr_company_spend_2022-23.csv",
        "dest": str(tmp_path / "mca_csr_company_spend_2022-23.csv"),
        "source_page": "https://mcacdm.nic.in/csr-data",
        "url": "https://mcacdm.nic.in/cdm/export.php",
        "status": "downloaded",
        "sha256": "a" * 64,
        "timestamp_utc": "2026-06-16T16:19:02+00:00",
        "probed_at": "2026-06-16T16:19:02+00:00",
    }
    (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    assert validate_corpus(tmp_path, log=lambda _: None)


def test_mca_csr_cli_dry_run_emits_records_without_manifest(tmp_path, capsys) -> None:
    from commoner_probe.cli import build_parser

    parser = build_parser()
    args = parser.parse_args([
        "mca-csr",
        "--out",
        str(tmp_path),
        "--years",
        "2022-23",
        "--dry-run",
    ])

    args.func(args)

    captured = capsys.readouterr()
    record = json.loads(captured.out.splitlines()[0])
    assert record["kind"] == "mca_csr_company_spend"
    assert record["financial_year"] == "FY 2022-23"
    assert record["status"] == "dry_run"
    assert not (tmp_path / "manifest.jsonl").exists()


def test_corpus_streams_mca_csr_manifest_records(tmp_path) -> None:
    from commoner_probe import Corpus

    record = {
        "key": "MCA_CSR|FY 2022-23",
        "kind": "mca_csr_company_spend",
        "record_type": "mca_csr_company_spend",
        "year": "2022-23",
        "financial_year": "FY 2022-23",
        "filename": "mca_csr_company_spend_2022-23.csv",
        "dest": str(tmp_path / "mca_csr_company_spend_2022-23.csv"),
        "source_page": "https://mcacdm.nic.in/csr-data",
        "url": "https://mcacdm.nic.in/cdm/export.php",
        "status": "downloaded",
        "sha256": "a" * 64,
        "timestamp_utc": "2026-06-16T16:19:02+00:00",
        "probed_at": "2026-06-16T16:19:02+00:00",
    }
    (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    records = list(Corpus(tmp_path).manifest_mca_csr())

    assert len(records) == 1
    assert records[0].key == "MCA_CSR|FY 2022-23"
    assert records[0].financial_year == "FY 2022-23"
    assert records[0].sha256 == "a" * 64


# SSRF-guard regression (Codex PR#11): the configurable source_page/export_url
# constructor params are opened via raw urllib, bypassing RetrySession's
# guard. The guard runs at each network-open site (not construction — Codex
# PR#49). These use the REAL guard with IP literals — no DNS needed.


class _NoNetworkOpener:
    def open(self, req, timeout):
        raise AssertionError("must not reach the network past the SSRF guard")


def test_download_rejects_link_local_export_url(tmp_path, monkeypatch) -> None:
    from commoner_probe.url_safety import is_safe_url as real_guard

    monkeypatch.setattr(mca, "is_safe_url", real_guard)  # undo the autouse stub
    probe = McaCsrProbe(tmp_path, sleep=0, export_url="http://169.254.169.254/latest/meta-data")
    with pytest.raises(ValueError, match="SSRF"):
        probe.download_year(_NoNetworkOpener(), "tok", "2022-23", dry_run=False)


def test_init_session_rejects_loopback_source_page(tmp_path, monkeypatch) -> None:
    from commoner_probe.url_safety import is_safe_url as real_guard

    monkeypatch.setattr(mca, "is_safe_url", real_guard)  # undo the autouse stub
    probe = McaCsrProbe(tmp_path, sleep=0, source_page="http://127.0.0.1:8080/internal")
    with pytest.raises(ValueError, match="SSRF"):
        probe.init_session()


def test_init_session_rejects_private_base_url(tmp_path, monkeypatch) -> None:
    from commoner_probe.url_safety import is_safe_url as real_guard

    monkeypatch.setattr(mca, "is_safe_url", real_guard)  # undo the autouse stub
    probe = McaCsrProbe(tmp_path, sleep=0, base_url="http://10.0.0.5")
    with pytest.raises(ValueError, match="SSRF"):
        probe.init_session()


def test_dry_run_never_invokes_the_ssrf_guard(tmp_path, monkeypatch) -> None:
    # Codex PR#49: guard-at-construction forced DNS resolution during
    # --dry-run. The guard must only run at network-open sites.
    def explode(url):
        raise AssertionError("SSRF guard must not run on a dry run")

    monkeypatch.setattr(mca, "is_safe_url", explode)
    probe = McaCsrProbe(tmp_path, sleep=0)
    records = probe.probe_years(["2022-23"], dry_run=True)
    assert records[0]["status"] == "dry_run"


def test_redirect_targets_are_validated(monkeypatch) -> None:
    # Codex PR#49: the initial URL was validated but the default redirect
    # handler followed any Location — including loopback/internal space.
    import urllib.request

    handler = mca._GuardedRedirectHandler()
    req = urllib.request.Request("https://mcacdm.nic.in/csr-data")

    monkeypatch.setattr(mca, "is_safe_url", lambda url: False)
    with pytest.raises(ValueError, match="Redirect target rejected"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/loot")

    monkeypatch.setattr(mca, "is_safe_url", lambda url: True)
    followed = handler.redirect_request(
        req, None, 302, "Found", {"Location": "https://mcacdm.nic.in/next"}, "https://mcacdm.nic.in/next"
    )
    assert followed.full_url == "https://mcacdm.nic.in/next"
