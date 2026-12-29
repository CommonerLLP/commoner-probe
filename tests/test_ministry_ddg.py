"""Tests for the ministry Detailed Demands for Grants (DDG) fetcher.

The "card" listing HTML mirrors the live dea.gov.in "documents/reports"
Bootstrap-card template (verified 2026-07-08): one ``documentRecordTitle``
div per fiscal year followed by a ``viewBtn`` anchor into
``/files/detail_demands_grants_documents/``. The "table" listing HTML
mirrors the live mha.gov.in / doe.gov.in classic Drupal Views table
(verified 2026-07-09); a second table fixture mirrors moef.gov.in's
Hindi-only title cells (verified 2026-07-09). The "list" listing HTML
mirrors the live tribal.nic.in flat anchor list and dst.gov.in's Drupal
Views ``<li>`` rows, including dst.gov.in's older editions that drop the
"Demand"/"Grant" wording entirely (verified 2026-07-09). No network.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from commoner_probe.ministry_pdf_index import (
    MINISTRY_DDG_PORTALS,
    MinistryDDGPortal,
    MinistryDDGProbe,
    get_portal,
    parse_ddg_listing_card,
    parse_ddg_listing_list,
    parse_ddg_listing_table,
    parse_ddg_wp_posts,
    wp_json_file_ids,
)

LISTING_HTML = """
<html><body>
<div class="customTable">
  <div class="mt-2 customTablebdr">
    <div class="row">
      <div class="col-lg-8 mb-2">
        <div class="documentRecordTitle">
Detailed Demands for Grants 2026-27</div>
      </div>
      <div class="col-md-3 col-lg-4 d-flex align-items-center">
        <div class="fileSize">12.49 MB</div>
        <div class="viewButton">
          <a href="http://dea.gov.in/files/detail_demands_grants_documents/Final%20DDG%20%282026-27%29%20MoF-1.pdf" class="viewBtn" id="document">View</a>
        </div>
      </div>
    </div>
  </div>
  <div class="mt-2 customTablebdr">
    <div class="row">
      <div class="col-lg-8 mb-2">
        <div class="documentRecordTitle">
Detailed Demand for Grants (2022-23) of Ministry of Finance</div>
      </div>
      <div class="col-md-3 col-lg-4 d-flex align-items-center">
        <div class="fileSize">18.56 MB</div>
        <div class="viewButton">
          <a href="http://dea.gov.in/files/detail_demands_grants_documents/DDG_2022_2023_Scanned_Copy.pdf" class="viewBtn" id="document">View</a>
        </div>
      </div>
    </div>
  </div>
</div>
<a href="http://dea.gov.in/files/circulars_document/unrelated.pdf">Unrelated circular</a>
</body></html>
"""

DEA_PORTAL = get_portal("dea")

PDF_WITH_TEXT = b"%PDF-1.7 born digital " + b"x" * 2000
PDF_SCANNED = b"%PDF-1.5 flattened scan " + b"y" * 2000


class FakeResponse:
    def __init__(self, *, text=None, content=None, status=200, content_type=None):
        self.text = text
        self.content = content
        self.status_code = status
        self.headers = {"Content-Type": content_type} if content_type else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=16384):
        body = self.content or b""
        for i in range(0, len(body), chunk_size):
            yield body[i : i + chunk_size]


class FakeSession:
    def __init__(self, *, pdf_for_url=None, fail_listing=False):
        self.pdf_for_url = pdf_for_url or {}
        self.fail_listing = fail_listing
        self.calls: list[str] = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        if url == DEA_PORTAL.listing_url:
            if self.fail_listing:
                return FakeResponse(status=503)
            return FakeResponse(text=LISTING_HTML)
        if url in self.pdf_for_url:
            return FakeResponse(content=self.pdf_for_url[url], content_type="application/pdf")
        raise AssertionError(f"unrouted url: {url}")


URL_2627 = "http://dea.gov.in/files/detail_demands_grants_documents/Final%20DDG%20%282026-27%29%20MoF-1.pdf"
URL_2223 = "http://dea.gov.in/files/detail_demands_grants_documents/DDG_2022_2023_Scanned_Copy.pdf"


def _probe(tmp_path, **kw):
    probe = MinistryDDGProbe(tmp_path, portal=DEA_PORTAL, sleep=0)
    probe.session = FakeSession(**kw)
    return probe


def test_get_portal_known_code():
    assert get_portal("dea").ministry_name == "Department of Economic Affairs (Ministry of Finance)"


def test_registry_holds_only_live_verified_ministries():
    """Every code here was verified by a real fetch that parsed real rows.

    Grown one entry at a time, never a guessed batch — a listing that returns
    HTTP 200 is not evidence, parsed document rows are, and even those are not
    enough on their own. `mopsw` (17 docs, 2010-11..2026-27) is here because a
    document actually downloaded. `dae` parsed just as cleanly, was registered
    on 2026-07-26 on a discover() check alone, and was withdrawn hours later
    once download_document() turned out to fail against its separate,
    broken-TLS document host. Verify the whole path, not the half that is easy.
    """
    assert {p.ministry_code for p in MINISTRY_DDG_PORTALS} == {
        "dea", "mha", "doe", "dolr", "moefcc", "mopng", "dst", "mopsw",
        "culture", "steel", "wcd",
    }


def test_registry_codes_are_unique():
    codes = [p.ministry_code for p in MINISTRY_DDG_PORTALS]
    assert len(codes) == len(set(codes))


def test_every_registry_template_has_a_parser():
    from commoner_probe.ministry_pdf_index import _PARSERS

    # These two have no listing page, so discover() has a method for each.
    assert {p.template for p in MINISTRY_DDG_PORTALS} - {"wp_json", "drupal_search"} <= set(_PARSERS)


def test_get_portal_unknown_code_raises():
    import pytest

    with pytest.raises(KeyError):
        get_portal("not-a-real-ministry")


def test_parse_listing_enumerates_years_titles_and_urls(tmp_path):
    probe = _probe(tmp_path)
    docs = probe.discover()
    assert [(d["year"], d["url"]) for d in docs] == [
        ("2026-27", URL_2627),
        ("2022-23", URL_2223),
    ]
    assert docs[0]["title"] == "Detailed Demands for Grants 2026-27"
    # Non-DDG PDFs elsewhere on the page must not be enumerated.
    assert not any("circulars_document" in d["url"] for d in docs)


def test_probe_downloads_with_provenance_and_text_layer(tmp_path, monkeypatch):
    from commoner_probe import base as base_mod

    monkeypatch.setattr(
        base_mod, "extract_pdf_text",
        lambda p: "" if "2022-23" in str(p) else "extracted text " * 50,
    )
    probe = _probe(tmp_path, pdf_for_url={
        URL_2627: PDF_WITH_TEXT,
        URL_2223: PDF_SCANNED,
    })
    records = probe.probe(years=["2026-27", "2022-23"])
    assert [r["status"] for r in records] == ["downloaded", "downloaded"]
    by_year = {r["year"]: r for r in records}
    assert by_year["2026-27"]["text_layer"] is True
    assert by_year["2022-23"]["text_layer"] is False
    assert by_year["2022-23"]["sha256"] == hashlib.sha256(PDF_SCANNED).hexdigest()
    assert by_year["2022-23"]["key"].startswith("MINISTRY_DDG|dea|2022-23|")
    assert by_year["2022-23"]["kind"] == "ministry_ddg_document"
    assert by_year["2022-23"]["ministry_code"] == "dea"
    assert (tmp_path / "dea" / by_year["2022-23"]["filename"]).read_bytes() == PDF_SCANNED
    manifest = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
    assert len(manifest) == 2


def test_probe_skips_existing_file(tmp_path, monkeypatch):

    from commoner_probe import base as base_mod
    monkeypatch.setattr(base_mod, "extract_pdf_text", lambda p: "")
    probe = _probe(tmp_path, pdf_for_url={URL_2223: PDF_SCANNED})
    first = probe.probe(years=["2022-23"])
    second = probe.probe(years=["2022-23"])
    assert first[0]["status"] == "downloaded"
    assert second[0]["status"] == "skipped_exists"
    assert second[0]["sha256"] == first[0]["sha256"]
    assert probe.session.calls.count(URL_2223) == 1


def test_probe_dry_run_lists_without_downloading(tmp_path):
    probe = _probe(tmp_path)
    records = probe.probe(dry_run=True)
    assert [r["year"] for r in records] == ["2026-27", "2022-23"]
    assert all(r["status"] == "dry_run" for r in records)
    assert not (tmp_path / "manifest.jsonl").exists()
    assert probe.session.calls == [DEA_PORTAL.listing_url]


def test_non_pdf_body_is_recorded_as_error_not_written(tmp_path):
    probe = _probe(tmp_path, pdf_for_url={URL_2223: b"<html>WAF interstitial</html>"})
    records = probe.probe(years=["2022-23"])
    assert records[0]["status"] == "error"
    assert "sha256" not in records[0]
    assert not (tmp_path / records[0]["filename"]).exists()


def test_ad_hoc_portal_not_in_registry(tmp_path):
    """A ministry not yet in the seed registry can still be probed directly."""
    portal = MinistryDDGPortal(
        ministry_code="msde",
        ministry_name="Ministry of Skill Development and Entrepreneurship",
        listing_url="https://www.msde.gov.in/documents/reports/detailed-demand-for-grants",
    )
    probe = MinistryDDGProbe(tmp_path, portal=portal, sleep=0)

    class MsdeSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url == portal.listing_url:
                return FakeResponse(text="<html><body>no rows</body></html>")
            raise AssertionError(f"unrouted url: {url}")

    probe.session = MsdeSession()
    records = probe.probe(dry_run=True)
    assert records == []


MHA_LISTING_URL = "https://www.mha.gov.in/en/divisionofmha/finance-division"

TABLE_LISTING_HTML = """
<html><body><table><tbody>
<tr>
  <td class="views-field views-field-counter">1</td>
  <td class="views-field views-field-field-title">Detailed Demands for Grants (Vol-I)-2026-27</td>
  <td class="views-field views-field-id"><a href="/sites/default/files/2026-02/DDGVOL12026-27_11022026.pdf" class="ext">Download (8.56 MB)</a></td>
</tr>
<tr>
  <td class="views-field views-field-counter">2</td>
  <td class="views-field views-field-field-title">Detailed Demands for Grants (Vol-II A)- 2026-27</td>
  <td class="views-field views-field-id"><a href="/sites/default/files/2026-02/DDGVol2A2026-27_11022026.pdf" class="ext">Download (3.1 MB)</a></td>
</tr>
<tr>
  <td class="views-field views-field-counter">3</td>
  <td class="views-field views-field-title">Annual Report 2025-26</td>
  <td class="views-field views-field-id"><a href="/sites/default/files/2025-08/AnnualReport2025-26.pdf" class="ext">Download</a></td>
</tr>
</tbody></table></body></html>
"""


def test_parse_listing_table_matches_title_cell_and_skips_non_ddg_rows():
    docs = parse_ddg_listing_table(TABLE_LISTING_HTML, MHA_LISTING_URL)
    assert [d["year"] for d in docs] == ["2026-27", "2026-27"]
    assert docs[0]["title"] == "Detailed Demands for Grants (Vol-I)-2026-27"
    # The Annual Report row has no "demand"/"grant" title cell match — excluded.
    assert not any("AnnualReport" in d["url"] for d in docs)


MHA_FIXTURE = Path(__file__).parent / "fixtures" / "mha" / "budget_division_trimmed.html"
MHA_CARD_LISTING_URL = "https://www.mha.gov.in/finance-division-inner"
MHA_FILES = "https://www.mha.gov.in/files/documents/"
MHA_OOMF_URL = MHA_FILES + "OOMF2026-27_11022026.pdf"
# The Budget Division page lists only DDG volumes. The old finance-division page
# also listed an Output Outcome Monitoring Framework card, so the tests inject
# one to keep exercising the demand_grant_titles_only filter.
MHA_OOMF_CARD = (
    '<div class="documentRecordTitle">\n\t\tBudget Division\n\t</div>\n'
    '<a href="/files/documents/OOMF2026-27_11022026.pdf" class="viewBtn">VIEW</a>\n'
)


def _mha_html_with_oomf_card() -> str:
    html = MHA_FIXTURE.read_text(encoding="utf-8")
    marker = '<div class="documentRecordTitle">'
    assert marker in html
    return html.replace(marker, MHA_OOMF_CARD + marker, 1)


def test_mha_portal_uses_the_card_template_on_the_budget_division_page():
    portal = get_portal("mha")
    assert portal.listing_url == MHA_CARD_LISTING_URL
    assert portal.template == "card"
    assert portal.demand_grant_titles_only


def test_parse_listing_card_reads_the_saved_mha_page():
    """The saved page has no <table>; its commented-out <tr> markup must not
    leak into the result. The page lists 14 DDG volumes and no other document."""

    docs = parse_ddg_listing_card(MHA_FIXTURE.read_text(encoding="utf-8"), MHA_CARD_LISTING_URL)
    assert len(docs) == 14
    assert all(d["title"].startswith("Detailed Demands for Grants") for d in docs)
    assert MHA_OOMF_URL not in {d["url"] for d in docs}
    assert {d["year"] for d in docs} == {
        "2021-22", "2022-23", "2023-24", "2024-25", "2025-26", "2026-27"}


def test_parse_listing_card_returns_an_injected_oomf_card_before_filtering():
    """The card parser alone returns every card; the portal filter drops the OOMF."""

    docs = parse_ddg_listing_card(_mha_html_with_oomf_card(), MHA_CARD_LISTING_URL)
    assert len(docs) == 15
    assert docs[0] == {"title": "Budget Division", "year": "2026-27", "url": MHA_OOMF_URL}


def test_mha_discover_drops_the_oomf_card_and_keeps_every_ddg_volume(tmp_path):
    portal = get_portal("mha")
    probe = MinistryDDGProbe(tmp_path, portal=portal, sleep=0)

    class MhaSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url == portal.listing_url:
                return FakeResponse(text=_mha_html_with_oomf_card())
            raise AssertionError(f"unrouted url: {url}")

    probe.session = MhaSession()
    docs = probe.discover()
    assert len(docs) == 14
    assert MHA_OOMF_URL not in {d["url"] for d in docs}
    assert all("demand" in d["title"].lower() for d in docs)
    # The first document is what the freshness check fetches when a portal has
    # no record date: it must be a DDG volume, not the OOMF.
    assert "DDG" in docs[0]["url"]


def test_title_filter_is_off_for_portals_that_do_not_ask_for_it(tmp_path):
    """dea parsing is unchanged: an untitled-as-DDG card still comes through."""

    html = LISTING_HTML.replace("Detailed Demands for Grants 2026-27", "Budget Division 2026-27")
    probe = _probe(tmp_path)
    probe.session = type("S", (FakeSession,), {
        "get": lambda self, url, **kw: FakeResponse(text=html)})()
    assert not DEA_PORTAL.demand_grant_titles_only
    assert [d["title"] for d in probe.discover()][0] == "Budget Division 2026-27"


def test_multi_volume_per_year_does_not_collide(tmp_path, monkeypatch):
    """mha.gov.in publishes two volumes for the same fiscal year — the
    fixed key must disambiguate them instead of colliding (2026-07-09 bug
    caught while expanding the registry beyond dea.gov.in's one-doc-per-year
    shape). Fed from the saved copy of the Budget Division page (3 November 2026)."""

    from commoner_probe import base as base_mod
    monkeypatch.setattr(base_mod, "extract_pdf_text", lambda p: "")
    mha_portal = get_portal("mha")
    probe = MinistryDDGProbe(tmp_path, portal=mha_portal, sleep=0)

    vol1_url = MHA_FILES + "DDGVOL12026-27_11022026.pdf"
    vol2_url = MHA_FILES + "DDGVol2A2026-27_11022026.pdf"
    vol2b_url = MHA_FILES + "DDGVol2B2026-27_11022026.pdf"

    class MhaSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url == mha_portal.listing_url:
                return FakeResponse(text=_mha_html_with_oomf_card())
            if url in (vol1_url, vol2_url, vol2b_url):
                return FakeResponse(content=PDF_WITH_TEXT, content_type="application/pdf")
            raise AssertionError(f"unrouted url: {url}")

    probe.session = MhaSession()
    records = probe.probe(years=["2026-27"])
    assert [r["status"] for r in records] == ["downloaded"] * 3
    keys = [r["key"] for r in records]
    assert len(keys) == len(set(keys)), f"colliding keys: {keys}"
    filenames = [r["filename"] for r in records]
    assert len(filenames) == len(set(filenames)), f"colliding filenames: {filenames}"
    assert MHA_OOMF_URL not in probe.session.calls


# moef.gov.in publishes Hindi-only title cells ("विस्तृत मांगें" = "detailed
# demands") in an otherwise identical tr/td Drupal table — the English-only
# _DEMAND_GRANT_RE regex used to miss these entirely (2026-07-09 bug caught
# while expanding the registry; see the bilingual pattern in ddg.py).
HINDI_TABLE_HTML = """
<html><body><table><tbody>
<tr>
  <td>1.</td>
  <td><a href="/uploads/2023/11/DDG-2023-24.pdf">विस्तृत मांगें 2023-2024।</a></td>
</tr>
<tr>
  <td>2.</td>
  <td><a href="/uploads/2022/02/annual-report.pdf">वार्षिक रिपोर्ट 2022-2023</a></td>
</tr>
</tbody></table></body></html>
"""


def test_parse_listing_table_matches_hindi_title_cells():
    docs = parse_ddg_listing_table(HINDI_TABLE_HTML, "https://moef.gov.in/detailed-demand-for-grants")
    assert [d["year"] for d in docs] == ["2023-24"]
    # The unrelated "annual report" row (no demand/grant keyword, Hindi or
    # English) must not be picked up.
    assert not any("annual-report" in d["url"] for d in docs)


TRIBAL_LIST_HTML = """
<html><body>
<span class="far fa-file-pdf"></span><a href="downloads/FINANCE/DDG 2024-25.pdf" target="_blank"> Detailed Demand for Grants 2024-25 (3.15 MB)</a><br>
<span class="far fa-file-pdf"></span><a href="downloads/FINANCE/circular.pdf" target="_blank"> Recruitment Circular 2024 (1.2 MB)</a><br>
</body></html>
"""

# dst.gov.in drops the "Demand"/"Grant" wording for older editions — the
# anchor text is bare "<year> (<size>)". The filename still says "DDG",
# which is the fallback signal parse_ddg_listing_list uses.
DST_LIST_HTML = """
<html><body><ul>
<li class="views-row"><div class="views-field-php"><span class="field-content">
  <a href="https://dst.gov.in/sites/default/files/DDG%202024-25.pdf" target="_BLANK" title="pdf">Detailed Demands For Grants 2024-2025 (179.95 KB)</a>
</span></div></li>
<li class="views-row"><div class="views-field-php"><span class="field-content">
  <a href="https://dst.gov.in/sites/default/files/DDG%202017-18.pdf" target="_BLANK" title="pdf">2017-18 (3.37 MB)</a>
</span></div></li>
</ul></body></html>
"""


def test_parse_listing_list_flat_anchor_shape():
    docs = parse_ddg_listing_list(TRIBAL_LIST_HTML, "https://tribal.nic.in/Finance.aspx")
    assert [d["year"] for d in docs] == ["2024-25"]
    assert not any("circular" in d["url"] for d in docs)


def test_parse_listing_list_falls_back_to_ddg_filename_token():
    docs = parse_ddg_listing_list(DST_LIST_HTML, "https://dst.gov.in/documents/budget")
    assert sorted(d["year"] for d in docs) == ["2017-18", "2024-25"]
    by_year = {d["year"]: d for d in docs}
    # The un-keyworded 2017-18 anchor was caught via the "ddg" filename token.
    assert by_year["2017-18"]["title"] == "2017-18 (3.37 MB)"


def test_probe_dispatches_list_template(tmp_path):
    """MinistryDDGProbe.discover() must route template='list' portals
    through parse_ddg_listing_list, not the card/table parsers."""
    portal = MinistryDDGPortal(
        ministry_code="dst",
        ministry_name="Department of Science and Technology",
        listing_url="https://dst.gov.in/documents/budget",
        template="list",
    )
    probe = MinistryDDGProbe(tmp_path, portal=portal, sleep=0)

    class DstSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url == portal.listing_url:
                return FakeResponse(text=DST_LIST_HTML)
            raise AssertionError(f"unrouted url: {url}")

    probe.session = DstSession()
    docs = probe.discover()
    assert sorted(d["year"] for d in docs) == ["2017-18", "2024-25"]


def test_records_validate_against_schema(tmp_path, monkeypatch):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        import pytest
        pytest.skip("jsonschema not installed")
    from commoner_probe import base as base_mod
    from commoner_probe import schemas
    monkeypatch.setattr(base_mod, "extract_pdf_text", lambda p: "")
    schema = schemas.load("manifest_ministry_ddg")
    probe = _probe(tmp_path, pdf_for_url={URL_2223: PDF_SCANNED})
    for record in probe.probe(years=["2022-23"]):
        Draft202012Validator(schema).validate(record)


# dolr.gov.in is a WordPress "document-category" listing: the DDG series
# spills onto a page 2 (Codex review, PR #42 — page 1 alone silently dropped
# the older editions). discover() must follow same-listing /page/<N>/ links.
DOLR_LISTING_URL = "https://dolr.gov.in/document-category/detailed-demand-for-grants/"

DOLR_PAGE1_HTML = """
<html><body><table><tbody>
<tr>
  <td>1</td>
  <td>Detailed Demand for Grants 2025-26</td>
  <td><a href="/wp-content/uploads/2025/03/DDG-2025-26.pdf">View</a></td>
</tr>
</tbody></table>
<nav class="pagination">
  <a class="page-numbers" href="https://dolr.gov.in/document-category/detailed-demand-for-grants/page/1/">1</a>
  <a class="page-numbers" href="https://dolr.gov.in/document-category/detailed-demand-for-grants/page/2/">2</a>
  <a class="page-numbers" href="https://dolr.gov.in/document-category/other-category/page/2/">Other section</a>
</nav>
</body></html>
"""

DOLR_PAGE2_HTML = """
<html><body><table><tbody>
<tr>
  <td>2</td>
  <td>Detailed Demand for Grants 2024-25</td>
  <td><a href="/wp-content/uploads/2024/03/DDG-2024-25.pdf">View</a></td>
</tr>
</tbody></table>
</body></html>
"""


def test_discover_follows_wordpress_pagination(tmp_path):
    """Page 2 of a paginated listing must be fetched; the page-1 self-link
    must not be re-requested; a paginated link to a *different* section of
    the site must not be followed."""
    portal = get_portal("dolr")
    probe = MinistryDDGProbe(tmp_path, portal=portal, sleep=0)
    page2_url = DOLR_LISTING_URL + "page/2/"

    class DolrSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url == portal.listing_url:
                return FakeResponse(text=DOLR_PAGE1_HTML)
            if url == page2_url:
                return FakeResponse(text=DOLR_PAGE2_HTML)
            raise AssertionError(f"unrouted url: {url}")

    probe.session = DolrSession()
    docs = probe.discover()
    assert [d["year"] for d in docs] == ["2025-26", "2024-25"]
    assert docs[0]["url"].endswith("/wp-content/uploads/2025/03/DDG-2025-26.pdf")
    assert docs[1]["url"].endswith("/wp-content/uploads/2024/03/DDG-2024-25.pdf")
    assert probe.session.calls == [portal.listing_url, page2_url]


def test_discover_single_page_listing_unchanged(tmp_path):
    """A listing with no /page/<N>/ links makes exactly one request."""
    portal = get_portal("dolr")
    probe = MinistryDDGProbe(tmp_path, portal=portal, sleep=0)

    class SinglePageSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url == portal.listing_url:
                return FakeResponse(text=DOLR_PAGE2_HTML)  # no pagination nav
            raise AssertionError(f"unrouted url: {url}")

    probe.session = SinglePageSession()
    docs = probe.discover()
    assert [d["year"] for d in docs] == ["2024-25"]
    assert probe.session.calls == [portal.listing_url]


def test_four_digit_end_year_title_normalises_to_short_form():
    """MoPSW's 2026 edition titles the year in full: "2026-2027".

    Observed live 2026-07-26 alongside sibling rows using the short "2025-26"
    form on the same page, so both must land on the same key.
    """
    html = (
        "<table><tr><td>Detailed Demand for Grants 2026-2027</td>"
        '<td><a href="/sites/default/files/Final%20DDG%202026-27.pdf">PDF</a></td></tr>'
        "<tr><td>Detailed Demands for Grants 2025-26</td>"
        '<td><a href="/sites/default/files/DDG%202025-26.pdf">PDF</a></td></tr></table>'
    )
    docs = parse_ddg_listing_table(html, "https://shipmin.gov.in/en/division/budgets")
    assert [d["year"] for d in docs] == ["2026-27", "2025-26"]


def test_year_comes_from_the_filename_when_the_anchor_text_is_just_a_size():
    """DAE's listing labels every link "View (24.1MB)" — no year, no wording.

    The year and the DDG signal both have to come from the URL. Observed live
    2026-07-26.
    """
    html = (
        '<li class="views-row"><a href="https://data.dae.gov.in/Accounts/'
        'Detailed_Demand_for_Grants/DDG2021-22.pdf">View (24.1MB)</a></li>'
    )
    docs = parse_ddg_listing_list(html, "https://dae.gov.in/detailed-demand-for-grants/")
    assert len(docs) == 1
    assert docs[0]["year"] == "2021-22"


# --- Wayback provenance wiring (acceptance 2) ---

def _wayback_probe(tmp_path, monkeypatch, **kwargs):
    from commoner_probe import ministry_pdf_index as ddg_mod

    calls = []

    def fake_attach(record, *, save=False, **kw):
        calls.append({"url": record.get("url"), "save": save})
        record.update(
            wayback_url="https://web.archive.org/web/20260101000000/" + record["url"],
            wayback_timestamp="20260101000000",
            wayback_digest="DIGEST",
            wayback_status="captured" if save else "existing",
        )
        return record

    monkeypatch.setattr(ddg_mod, "attach_snapshot", fake_attach)
    portal = MinistryDDGPortal(
        ministry_code="dae",
        ministry_name="Department of Atomic Energy",
        listing_url="https://dae.gov.in/detailed-demand-for-grants/",
        template="list",
    )
    probe = MinistryDDGProbe(tmp_path, portal=portal, sleep=0, **kwargs)
    monkeypatch.setattr(probe, "discover", lambda: [
        {"title": "View (24.1MB)", "year": "2021-22",
         "url": "https://data.dae.gov.in/Accounts/Detailed_Demand_for_Grants/DDG2021-22.pdf"}
    ])
    monkeypatch.setattr(probe.session, "get", lambda *a, **k: _PdfResponse(b"%PDF-1.4 body"))
    from commoner_probe import base as base_mod
    monkeypatch.setattr(base_mod, "extract_pdf_text", lambda p: "x" * 500)
    return probe, calls


class _PdfResponse:
    def __init__(self, body):
        self.content = body
        self.headers = {"Content-Type": "application/pdf"}

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=16384):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i : i + chunk_size]


def test_wayback_is_off_by_default(tmp_path, monkeypatch):
    probe, calls = _wayback_probe(tmp_path, monkeypatch)
    record = probe.probe()[0]
    assert calls == []
    assert "wayback_status" not in record


def test_wayback_flag_records_provenance_without_saving(tmp_path, monkeypatch):
    probe, calls = _wayback_probe(tmp_path, monkeypatch, wayback=True)
    record = probe.probe()[0]
    assert len(calls) == 1
    # --wayback alone must never write to the public archive.
    assert calls[0]["save"] is False
    assert record["wayback_status"] == "existing"
    assert record["wayback_digest"] == "DIGEST"


def test_wayback_save_is_a_separate_explicit_opt_in(tmp_path, monkeypatch):
    probe, calls = _wayback_probe(tmp_path, monkeypatch, wayback_save=True)
    record = probe.probe()[0]
    assert calls[0]["save"] is True
    assert record["wayback_status"] == "captured"


def test_dry_run_never_contacts_the_internet_archive(tmp_path, monkeypatch):
    """A dry run makes no requests of its own and must not make one of IA."""
    probe, calls = _wayback_probe(tmp_path, monkeypatch, wayback_save=True)
    records = probe.probe(dry_run=True)
    assert records[0]["status"] == "dry_run"
    assert calls == []


def test_wayback_fields_validate_against_the_ddg_schema(tmp_path, monkeypatch):
    import pytest

    jsonschema = pytest.importorskip("jsonschema")
    from commoner_probe import schemas as sc

    probe, _ = _wayback_probe(tmp_path, monkeypatch, wayback=True)
    record = probe.probe()[0]
    validator = jsonschema.Draft202012Validator(sc.load("manifest_ministry_ddg"))
    assert list(validator.iter_errors(record)) == []
    bad = dict(record, wayback_status="maybe")
    assert list(validator.iter_errors(bad)) != []


DST_FIXTURES = Path(__file__).parent / "fixtures" / "dst"
DST_PORTAL = get_portal("dst")
DST_WP_POST_URL = "https://www.dst.gov.in/cms/wp-json/post-page/post"


def _dst_listing() -> dict:
    return json.loads((DST_FIXTURES / "orders_and_notices_trimmed.json").read_text(encoding="utf-8"))


def _dst_files() -> dict:
    return json.loads((DST_FIXTURES / "budget_files.json").read_text(encoding="utf-8"))


class DstApiSession(FakeSession):
    """Routes the two DST API requests to the saved responses."""

    def __init__(self, *, listing_pages=None, files=None):
        super().__init__()
        self.listing_pages = listing_pages or [_dst_listing()]
        self.files = files or _dst_files()

    def get(self, url, **kwargs):
        self.calls.append(url)
        if url.startswith(DST_PORTAL.listing_url + "&page="):
            page = int(url.rsplit("=", 1)[1])
            return FakeResponse(text=json.dumps(self.listing_pages[page - 1]))
        if url.startswith(DST_WP_POST_URL + "?id="):
            return FakeResponse(text=json.dumps(self.files))
        raise AssertionError(f"unrouted url: {url}")


def test_dst_portal_reads_the_wordpress_json_api_on_the_www_host():
    assert DST_PORTAL.template == "wp_json"
    assert DST_PORTAL.wp_json_post_name == "budget"
    assert DST_PORTAL.listing_url.startswith("https://www.dst.gov.in/cms/wp-json/")


def test_wp_json_file_ids_finds_the_budget_post_and_skips_link_entries():
    ids = wp_json_file_ids(_dst_listing(), "budget")
    assert ids is not None and len(ids) == 18
    assert ids[:3] == [38255, 10757, 10760]
    assert wp_json_file_ids(_dst_listing(), "no-such-post") is None


def test_parse_ddg_wp_posts_reads_every_edition_back_to_2009_10():
    docs = parse_ddg_wp_posts(_dst_files())
    assert [d["year"] for d in docs] == [
        "2026-27", "2025-26", "2024-25", "2023-24", "2022-23", "2021-22", "2020-21",
        "2019-20", "2018-19", "2017-18", "2016-17", "2015-16", "2014-15", "2013-14",
        "2012-13", "2011-12", "2010-11", "2009-10",
    ]
    assert docs[0] == {
        "title": "Detailed Demands for Grants 2026-27",
        "year": "2026-27",
        "url": "https://www.dst.gov.in/static/uploads/2026/04/8377f334e91ca001cc519e0bdd972670.pdf",
    }
    # Older titles are only the year; they are still editions.
    assert docs[3]["title"] == "2023-2024"


def test_parse_ddg_wp_posts_skips_entries_without_a_year_or_a_pdf_and_accepts_one_post():
    pdf = {"url": "https://www.dst.gov.in/static/uploads/x.pdf"}
    assert parse_ddg_wp_posts({"posts": [
        {"post_title": "List of Grantee Institutions", "acf_data": {"pdf": pdf}},
        {"post_title": "2022-23", "acf_data": {"pdf": None}},
    ]}) == []
    # A single ID comes back as an object, not a list.
    one = parse_ddg_wp_posts({"posts": {"post_title": "2022-23", "acf_data": {"pdf": pdf}}})
    assert [d["year"] for d in one] == ["2022-23"]


def test_dst_discover_makes_the_two_requests_and_returns_the_series(tmp_path):
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    probe.session = DstApiSession()
    docs = probe.discover()
    assert len(docs) == 18
    assert probe.session.calls[0] == DST_PORTAL.listing_url + "&page=1"
    assert probe.session.calls[1].startswith(DST_WP_POST_URL + "?id=38255,10757,10760,")
    assert len(probe.session.calls) == 2


def test_dst_discover_follows_list_pages_until_it_finds_the_budget_post(tmp_path):
    other_page = {"posts": [], "total_items": 0, "total_pages": 2, "current_page": 1}
    page_two = dict(_dst_listing(), total_pages=2, current_page=2)
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    probe.session = DstApiSession(listing_pages=[other_page, page_two])
    assert len(probe.discover()) == 18
    assert probe.session.calls[1] == DST_PORTAL.listing_url + "&page=2"


def test_dst_discover_returns_nothing_when_the_budget_post_is_gone(tmp_path):
    empty = {"posts": [], "total_items": 0, "total_pages": 1, "current_page": 1}
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    probe.session = DstApiSession(listing_pages=[empty])
    assert probe.discover() == []
    assert len(probe.session.calls) == 1


def test_dst_records_carry_a_normalised_year_and_a_unique_key(tmp_path):
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    probe.session = DstApiSession()
    records = probe.probe(dry_run=True)
    assert len({r["key"] for r in records}) == 18
    assert records[0]["year"] == "2026-27"
    assert records[0]["key"].startswith("MINISTRY_DDG|dst|2026-27|")


def test_dst_key_and_filename_do_not_depend_on_the_hashed_url(tmp_path):
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    doc = {
        "title": "Detailed Demands for Grants 2026-27",
        "year": "2026-27",
        "url": "https://www.dst.gov.in/static/uploads/2026/04/8377f334e91ca001cc519e0bdd972670.pdf",
    }
    reuploaded = dict(doc, url="https://www.dst.gov.in/static/uploads/2026/06/0123456789abcdef0123456789abcdef.pdf")
    first, second = probe._record(doc, status="dry_run"), probe._record(reuploaded, status="dry_run")
    assert first["key"] == second["key"] == "MINISTRY_DDG|dst|2026-27|detailed-demands-for-grants-2026-27"
    assert first["filename"] == second["filename"] == "dst_2026-27_detailed-demands-for-grants-2026-27.pdf"
    assert first["dest"] == str(tmp_path / "dst" / first["filename"])
    assert "8377f334" not in first["key"] + first["filename"]


def test_dst_documents_sharing_a_year_keep_distinct_keys_and_filenames(tmp_path):
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    base = "https://www.dst.gov.in/static/uploads/2026/04/"
    a = probe._record({"title": "Detailed Demands for Grants 2026-27", "year": "2026-27", "url": base + "a.pdf"}, status="dry_run")
    b = probe._record({"title": "Detailed Demands for Grants 2026-27 (Revised)", "year": "2026-27", "url": base + "b.pdf"}, status="dry_run")
    assert a["key"] != b["key"]
    assert a["filename"] != b["filename"]


def test_dst_fixture_keys_and_filenames_are_unique_and_hash_free(tmp_path):
    probe = MinistryDDGProbe(tmp_path, portal=DST_PORTAL, sleep=0)
    probe.session = DstApiSession()
    records = probe.probe(dry_run=True)
    assert len({r["key"] for r in records}) == len({r["filename"] for r in records}) == 18
    assert all(not re.search(r"[0-9a-f]{32}", r["key"] + r["filename"]) for r in records)


def test_card_template_portal_key_and_filename_still_use_the_url_basename(tmp_path):
    probe = _probe(tmp_path)
    doc = {"title": "Detailed Demands for Grants 2026-27", "year": "2026-27", "url": URL_2627}
    record = probe._record(doc, status="dry_run")
    assert record["key"] == "MINISTRY_DDG|dea|2026-27|final-ddg-2026-27-mof-1"
    assert record["filename"] == "dea_2026-27_Final_DDG__2026-27__MoF-1.pdf"


def test_document_table_reads_any_subject_and_reports_a_missing_title():
    """aishe.gov.in: every link says "View", and the file name carries the upload date."""
    from commoner_probe.ministry_pdf_index import parse_document_table

    html = """<tr><th>Title</th><th>View</th></tr>
    <tr><td>1</td><td>AISHE Final Report 2023-24</td>
      <td>Accessible Version : <a href="https://cdn.example/2026/07/202607.pdf">View</a> (4 MB)</td></tr>
    <tr><td>2</td><td><a href="/b.pdf">Pilot Report of 2011</a></td></tr>
    <tr><td>3</td><td><a href="/c.pdf">View (24.1MB)</a></td></tr>
    <tr><td>4</td><td>Again</td><td><a href="/b.pdf">View</a></td></tr>
    <tr><td>5</td><td>No file here</td></tr>"""
    rows = parse_document_table(html, "https://x.example/list/")
    assert [(r["title"], r["url"]) for r in rows] == [
        ("AISHE Final Report 2023-24", "https://cdn.example/2026/07/202607.pdf"),
        ("Pilot Report of 2011", "https://x.example/b.pdf"),
        (None, "https://x.example/c.pdf")]
    assert [bool(r["error"]) for r in rows] == [False, False, True]


def test_drupal_search_reads_each_result_page_once(tmp_path):
    from commoner_probe.ministry_pdf_index import MinistryDDGProbe, get_portal

    def results(*rows):
        return "".join(f'<h3 class="t"><a href="{u}">{t}</a></h3>' for u, t in rows)
    pages = {
        "&page=0": results(("/ddg-1", "Detailed Demand for Grants 2013-2014"), ("/budget", "Budget")),
        "&page=1": results(("/ddg-2", "Detailed Demand for Grants 2024-25"),
                           ("/framework", "Output Outcome Monitoring Framework 2024-25")),
        "&page=2": results(("/ddg-2", "Detailed Demand for Grants 2024-25")),
        "/ddg-1": '<p>/files/budget_document/DDG%202013-14_1.pdf</p>',
        "/ddg-2": '<a data-x="/files/budget_document/DDG_2024-25.PDF">',
    }

    class Session:
        calls = []

        def get(self, url, **kwargs):
            self.calls.append(url)
            body = next(v for k, v in pages.items() if url.endswith(k))
            return type("R", (), {"text": body, "raise_for_status": lambda self: None})()

    probe = MinistryDDGProbe(tmp_path, portal=get_portal("culture"), sleep=0)
    probe.session = Session()
    assert [(d["year"], d["url"]) for d in probe.discover()] == [
        ("2013-14", "https://culture.gov.in/files/budget_document/DDG%202013-14_1.pdf"),
        ("2024-25", "https://culture.gov.in/files/budget_document/DDG_2024-25.PDF")]
    assert len(Session.calls) == 5
    pages["/ddg-2"] = "<p>no file</p>"
    with pytest.raises(ValueError, match="names no PDF"):
        probe.discover()


def test_one_broken_download_keeps_the_rest_and_twins_get_their_own_key(tmp_path):
    """culture.gov.in, 2026-12-29: file 10 of 19 broke off, and nine saved files had no record."""
    from commoner_probe.ministry_pdf_index import MinistryDDGProbe, get_portal

    probe = MinistryDDGProbe(tmp_path, portal=get_portal("culture"), sleep=0)
    base = "https://culture.gov.in/files/budget_document/"
    probe.discover = lambda: [
        {"title": "Detailed Demand for Grants", "year": year, "url": base + name}
        for year, name in (("2014-15", "DDG-2014-15.pdf"), ("2017-18", "broken.pdf"),
                           ("2014-15", "DDG_2014_15.pdf"))]

    class Session:
        def get(self, url, **kwargs):
            if "broken" in url:
                raise ConnectionError("Connection broken: 830744 more expected")
            return type("R", (), {
                "status_code": 200, "headers": {}, "raise_for_status": lambda self: None,
                "iter_content": lambda self, chunk_size=1: iter([b"%PDF-1.4" + url.encode() * 40]),
                "close": lambda self: None})()

    probe.session = Session()
    records = probe.probe()
    assert [r["status"] for r in records] == ["downloaded", "error", "downloaded"]
    assert "830744" in records[1]["error"]
    assert len({r["key"] for r in records}) == 3 and records[2]["key"].endswith("ddg-2014-15-2")
    assert len({r["dest"] for r in records}) == 3
    saved = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
    assert [r["key"] for r in saved] == [r["key"] for r in records]
