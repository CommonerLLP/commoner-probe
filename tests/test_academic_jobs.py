from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

# --------------------------------------------------------------------------- #
# Fake HTTP session (requests-style: .text + .raise_for_status)               #
# --------------------------------------------------------------------------- #


class FakeResp:
    def __init__(self, text: str = "", status: int = 200) -> None:
        self.text = text
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, routes: dict[str, FakeResp], *, forbid_calls: bool = False) -> None:
        self.routes = routes
        self.forbid_calls = forbid_calls
        self.calls: list[str] = []

    def get(self, url: str, **kwargs) -> FakeResp:
        self.calls.append(url)
        if self.forbid_calls:
            raise AssertionError(f"network should not be called (got {url})")
        for needle, resp in self.routes.items():
            if needle in url:
                return resp
        return FakeResp("", 404)


def _registry(tmp_path, entries):
    p = tmp_path / "reg.json"
    p.write_text(json.dumps(entries), encoding="utf-8")
    return p


_INST_GENERIC = {
    "id": "demo-univ", "name": "Demo University", "short_name": "DemoU",
    "type": "StateUniversity", "state": "Goa",
    "career_page_url_guess": "https://demo.example.ac.in/careers", "parser": "generic",
}
_INST_IIM = {
    "id": "iim-demo", "name": "IIM Demo", "short_name": "IIM-D",
    "type": "IIM", "state": "Kerala",
    "career_page_url_guess": "https://iimdemo.example.ac.in/faculty", "parser": "iim_recruit",
}


# --------------------------------------------------------------------------- #
# Parser registry / dispatch                                                  #
# --------------------------------------------------------------------------- #


def test_get_parser_dispatch_and_fallback():
    from commoner_probe.academia.parsers import UNMIGRATED_PARSERS, generic, get_parser, iim_recruit

    assert get_parser("iim_recruit") is iim_recruit.parse
    assert get_parser("generic") is generic.parse
    # Still-unmigrated specialised parsers fall back to generic, not error.
    assert "iit_delhi" in UNMIGRATED_PARSERS
    assert get_parser("iit_delhi") is generic.parse
    assert get_parser(None) is generic.parse


# --------------------------------------------------------------------------- #
# generic parser                                                              #
# --------------------------------------------------------------------------- #


def test_generic_parser_extracts_recruitment_links():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic

    html = """
    <ul>
      <li><a href="/about">About Us</a></li>
      <li><a href="/careers/faculty-recruitment-advt-2026.pdf">Faculty Recruitment Advertisement</a>
          (Last date: 30/06/2026)</li>
    </ul>
    """
    ads = generic.parse(html, "https://demo.example.ac.in/careers", datetime(2026, 6, 1))
    assert len(ads) == 1
    ad = ads[0]
    assert ad["institution_id"] == "__placeholder__"
    assert ad["post_type"] == "Faculty"
    assert ad["original_url"].endswith("faculty-recruitment-advt-2026.pdf")
    assert ad["closing_date"] == "2026-06-30"
    assert ad["pdf_parsed"] is False  # generic never fetches PDFs


# --------------------------------------------------------------------------- #
# iim_recruit parser (with injected pdf callable)                             #
# --------------------------------------------------------------------------- #


def test_iim_recruit_parses_pdf_fields():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    html = '<a href="/files/faculty-positions-strategy.pdf">Faculty Recruitment in Strategy Area</a>'
    pdf_text = (
        "Applications are invited. Last date: April 30, 2026. "
        "Reservation roster: UR-2 SC-1 ST-1 OBC-3 EWS-1. "
        "Candidates must have a minimum of FIVE publications in reputed journals."
    )

    class FakeFetcher:
        def pdf_text(self, pdf_url):
            return ("pdfs/strategy.pdf", pdf_text)

    ads = iim_recruit.parse(html, "https://iimdemo.example.ac.in/faculty", datetime(2026, 6, 1), FakeFetcher())
    assert len(ads) == 1
    ad = ads[0]
    assert ad["pdf_parsed"] is True
    assert ad["pdf_path"] == "pdfs/strategy.pdf"
    assert ad["closing_date"] == "2026-04-30"
    assert ad["category_breakdown"] == {"UR": 2, "SC": 1, "ST": 1, "OBC": 3, "EWS": 1}
    assert ad["number_of_posts"] == 8
    assert "publications" in (ad["publications_required"] or "").lower()
    assert ad["apply_url"] == "https://iimdemo.example.ac.in/files/faculty-positions-strategy.pdf"


def test_iim_recruit_emits_rolling_stub_when_no_pdfs():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    html = '<a href="/about">About</a>'
    ads = iim_recruit.parse(html, "https://iimdemo.example.ac.in/faculty", datetime(2026, 6, 1), None)
    assert len(ads) == 1
    assert ads[0]["rolling_stub"] is True
    assert ads[0]["pdf_parsed"] is False
    assert ads[0]["apply_url"] == "https://iimdemo.example.ac.in/faculty"


def test_iim_recruit_reads_faculty_ads_on_html_detail_pages():
    """IIM Indore links each advertisement to an HTML page, never a PDF.

    Both anchors are verbatim from iimidr.ac.in/careers on 2026-10-31. The
    parser read only `.pdf` links, emitted the rolling stub, and missed a
    special recruitment drive for reserved categories.
    """
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    html = (
        '<a href="https://iimidr.ac.in/careers/advertisement-for-faculty-positions-special-'
        'recruitment-drive-for-nc-obc-sc-st-ews-pwd-2/">Advertisement for Faculty Positions '
        '\u2013 Special Recruitment Drive For NC-OBC/SC/ST/EWS/PWD</a>'
        '<a href="https://iimidr.ac.in/careers/faculty-positions-at-indian-institute-of-'
        'management-indore/">Faculty Positions at Indian Institute of Management Indore</a>'
    )
    ads = iim_recruit.parse(html, "https://www.iimidr.ac.in/careers", datetime(2026, 10, 31), None)

    assert [a["title"] for a in ads] == [
        "Advertisement for Faculty Positions \u2013 Special Recruitment Drive For NC-OBC/SC/ST/EWS/PWD",
        "Faculty Positions at Indian Institute of Management Indore",
    ]
    assert not any(a.get("rolling_stub") for a in ads)
    assert all(a["document_class"] == "advertisement" for a in ads)
    assert ads[0]["original_url"].endswith("-pwd-2/")


def test_iim_recruit_dates_an_html_ad_from_its_row():
    """IIM Ranchi's table prints the posting date beside each link.

    Rows are from iimranchi.ac.in/careers on 2026-10-31. Undated, a 2024 drive
    read as open for good. A date with no deadline wording is a posting date,
    because "7 Sep 2026" sits beside a link still marked New.
    """
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    html = (
        "<table>"
        '<tr><td><a href="/career/2024/12/13037/">Special Recruitment Drive for '
        "SC/ST/NC-OBC/EWS/PWD for Faculty Positions</a></td><td>19 Dec 2024</td><td>Close</td></tr>"
        '<tr><td><a href="/career/2026/09/21871/">Notice for Faculty Recruitment</a></td>'
        "<td>7 Sep 2026</td><td>New</td></tr>"
        '<tr><td><a href="/career/2026/10/1/">Faculty Positions in Finance</a></td>'
        "<td>Last date: 30 Nov 2026</td></tr>"
        "</table>"
    )
    ads = iim_recruit.parse(html, "https://iimranchi.ac.in/careers", datetime(2026, 10, 31), None)
    dates = {a["title"]: (a["publication_date"], a["closing_date"]) for a in ads}

    assert dates["Special Recruitment Drive for SC/ST/NC-OBC/EWS/PWD for Faculty Positions"] == ("2024-12-19", None)
    assert dates["Notice for Faculty Recruitment"] == ("2026-09-07", None)
    assert dates["Faculty Positions in Finance"] == (None, "2026-11-30")


def test_iim_recruit_ignores_menu_links_and_href_only_matches():
    """Every IIM menu carries "Faculty Recruitment". That is not an advertisement.

    IIM Bangalore links the word "online" to a faculty-recruitment URL. Only
    the link's text decides, so a bare href never makes an ad.
    """
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    html = (
        '<nav><a href="/faculty-recruitment">Faculty Recruitment</a></nav>'
        '<p>Apply <a href="/faculty-recruitment/apply">online</a></p>'
    )
    ads = iim_recruit.parse(html, "https://iimdemo.example.ac.in/careers", datetime(2026, 10, 31), None)
    assert len(ads) == 1
    assert ads[0]["rolling_stub"] is True


def test_iim_recruit_skips_html_links_to_other_sites():
    """A careers page links job boards and partner institutes."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    html = '<a href="https://jobs.example.com/x">Call for Faculty Positions at Another Institute</a>'
    ads = iim_recruit.parse(html, "https://iimdemo.example.ac.in/careers", datetime(2026, 10, 31), None)
    assert ads[0]["rolling_stub"] is True


# --------------------------------------------------------------------------- #
# AcademicJobsProbe                                                           #
# --------------------------------------------------------------------------- #


def test_probe_dry_run_lists_institutions_without_fetching(tmp_path):
    from commoner_probe.academia import AcademicJobsProbe

    reg = _registry(tmp_path, [_INST_GENERIC, _INST_IIM])
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=reg)
    probe.session = FakeSession({}, forbid_calls=True)  # dry-run must not hit network

    records = probe.probe(dry_run=True)

    assert len(records) == 2
    assert {r["institution_id"] for r in records} == {"demo-univ", "iim-demo"}
    assert all(r["fetch_status"] == "dry_run" for r in records)
    assert all(r["kind"] == "academic_job_posting" for r in records)
    assert probe.session.calls == []  # dry-run made no network calls
    assert not (tmp_path / "manifest.jsonl").exists()


def test_probe_end_to_end_writes_manifest(tmp_path):
    pytest.importorskip("bs4")
    from commoner_probe.academia import AcademicJobsProbe

    html = '<a href="/careers/advt-2026.pdf">Faculty Recruitment Advertisement</a> last date 30/06/2026'
    reg = _registry(tmp_path, [_INST_GENERIC])
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=reg)
    probe.session = FakeSession({"demo.example.ac.in/careers": FakeResp(html)})

    records = probe.probe(download=False)

    assert len(records) == 1
    rec = records[0]
    assert rec["kind"] == "academic_job_posting"
    assert rec["institution_id"] == "demo-univ"
    assert rec["institution_name"] == "Demo University"
    assert rec["parser"] == "generic"
    assert rec["fetch_status"] == "ok"
    assert rec["key"].startswith("ACAD|demo-univ|")

    manifest = [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]
    assert manifest == records

    # Dedup on rerun: same key, nothing added.
    probe2 = AcademicJobsProbe(tmp_path, sleep=0, registry_path=reg)
    probe2.session = FakeSession({"demo.example.ac.in/careers": FakeResp(html)})
    assert probe2.probe(download=False) == []


def test_probe_records_fetch_error(tmp_path):
    from commoner_probe.academia import AcademicJobsProbe

    reg = _registry(tmp_path, [_INST_GENERIC])
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=reg)
    probe.session = FakeSession({"demo.example.ac.in/careers": FakeResp("", 503)})

    records = probe.probe(download=False)
    assert len(records) == 1
    assert records[0]["fetch_status"] == "fetch_error"
    assert records[0]["institution_id"] == "demo-univ"


# --------------------------------------------------------------------------- #
# CLI + schema + corpus wiring                                                #
# --------------------------------------------------------------------------- #


def test_academic_jobs_cli_dry_run(tmp_path, capsys):
    from commoner_probe.cli import build_parser

    reg = _registry(tmp_path, [_INST_GENERIC])
    parser = build_parser()
    args = parser.parse_args([
        "academic-jobs", "--out", str(tmp_path), "--registry", str(reg), "--dry-run",
    ])
    args.func(args)

    lines = capsys.readouterr().out.splitlines()
    assert lines
    rec = json.loads(lines[0])
    assert rec["kind"] == "academic_job_posting"
    assert rec["fetch_status"] == "dry_run"
    assert not (tmp_path / "manifest.jsonl").exists()


def test_academic_job_schema_is_bundled_and_validates(tmp_path):
    pytest.importorskip("jsonschema")
    from commoner_probe import schemas
    from commoner_probe.validate import validate_corpus

    assert "manifest_academic_job" in schemas.list_all()

    record = {
        "key": "ACAD|demo-univ|abc123",
        "kind": "academic_job_posting",
        "record_type": "academic_job_posting",
        "source_family": "academia-india",
        "institution_id": "demo-univ",
        "institution_name": "Demo University",
        "parser": "generic",
        "title": "Faculty Recruitment Advertisement",
        "post_type": "Faculty",
        "contract_status": "Unknown",
        "category_breakdown": None,
        "number_of_posts": None,
        "original_url": "https://demo.example.ac.in/careers/advt.pdf",
        "pdf_parsed": False,
        "fetch_status": "ok",
        "parse_confidence": 0.5,
        "snapshot_fetched_at": datetime(2026, 6, 1, tzinfo=timezone.utc).isoformat(),
        "probed_at": "2026-06-24T10:00:00Z",
    }
    (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    assert validate_corpus(tmp_path, log=lambda _: None)


def test_corpus_streams_academic_jobs(tmp_path):
    from commoner_probe import Corpus

    record = {
        "key": "ACAD|iim-demo|stub",
        "kind": "academic_job_posting",
        "record_type": "academic_job_posting",
        "source_family": "academia-india",
        "institution_id": "iim-demo",
        "title": "Rolling faculty recruitment",
        "original_url": "https://iimdemo.example.ac.in/faculty",
        "fetch_status": "ok",
        "pdf_parsed": False,
        "probed_at": "2026-06-24T10:00:00Z",
    }
    (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    records = list(Corpus(tmp_path).manifest_academic_jobs())
    assert len(records) == 1
    assert records[0].institution_id == "iim-demo"
    assert records[0].fetch_status == "ok"


# --------------------------------------------------------------------------- #
# Fetch resilience (served-body 4xx, robots override, fallback PDF)           #
# --------------------------------------------------------------------------- #

_AD_HTML = '<a href="/careers/advt-2026.pdf">Faculty Recruitment Advertisement</a> last date 30/06/2026'


def test_probe_institution_accepts_served_body_4xx(tmp_path):
    """A 4xx that still serves a substantial listing body is parsed (e.g. iimcal 404)."""
    pytest.importorskip("bs4")
    from commoner_probe.academia import AcademicJobsProbe

    inst = {"id": "demo-univ", "career_page_url_guess": "https://demo.example.ac.in/careers",
            "parser": "generic"}
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))
    big_body = _AD_HTML + ("padding " * 400)  # > 2000 chars
    probe.session = FakeSession({"demo.example.ac.in/careers": FakeResp(big_body, 404)})

    records = probe.probe_institution(inst, pdf=None, dry_run=False)
    assert len(records) == 1
    assert records[0]["fetch_status"] == "ok"
    assert records[0]["source_method"] == "official scrape"


def test_probe_institution_robots_override(tmp_path):
    """robots_override=True retries past a robots block and tags provenance."""
    pytest.importorskip("bs4")
    from commoner_probe.academia import AcademicJobsProbe

    inst = {"id": "iit-x", "career_page_url_guess": "https://iitx.ac.in/jobs",
            "parser": "generic", "robots_override": True}
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))

    class RobotsSession:
        def get(self, url, *, respect_robots=True, **kwargs):
            if respect_robots:
                raise PermissionError("Disallowed by robots.txt")
            return FakeResp(_AD_HTML)

    probe.session = RobotsSession()
    records = probe.probe_institution(inst, pdf=None, dry_run=False)
    assert len(records) == 1
    assert records[0]["fetch_status"] == "ok"
    assert records[0]["source_method"] == "public-interest override"


def test_probe_institution_robots_blocked_without_override(tmp_path):
    from commoner_probe.academia import AcademicJobsProbe

    inst = {"id": "iit-x", "career_page_url_guess": "https://iitx.ac.in/jobs", "parser": "generic"}
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))

    class RobotsSession:
        def get(self, url, *, respect_robots=True, **kwargs):
            raise PermissionError("Disallowed by robots.txt")

    probe.session = RobotsSession()
    records = probe.probe_institution(inst, pdf=None, dry_run=False)
    assert records[0]["fetch_status"] == "robots_blocked"  # no override -> recorded, not parsed


def test_probe_institution_falls_back_to_pdf_on_fetch_failure(tmp_path, monkeypatch):
    """When the listing fetch fails, a registry fallback_pdf_url keeps the institution visible."""
    from commoner_probe.academia import AcademicJobsProbe
    from commoner_probe.academia import probe as probe_mod

    inst = {"id": "iit-madras", "career_page_url_guess": "https://iitm.ac.in/jobs",
            "parser": "iit_rolling", "fallback_pdf_url": "https://iitm.ac.in/cached/ad.pdf"}
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))

    class FailSession:
        def get(self, url, **kwargs):
            raise RuntimeError("listing down")

    probe.session = FailSession()

    def fake_parser(html, url, fetched_at, pdf):
        assert html == "" and url == "https://iitm.ac.in/cached/ad.pdf"
        return [{"id": "a1", "title": "Faculty — Aerospace", "original_url": url, "post_type": "Faculty"}]

    monkeypatch.setattr(probe_mod, "get_parser", lambda name: fake_parser)
    records = probe.probe_institution(inst, pdf=None, dry_run=False)
    assert len(records) == 1
    assert records[0]["fetch_status"] == "ok"
    assert records[0]["source_method"] == "fallback PDF"


# --------------------------------------------------------------------------- #
# Per-institution User-Agent                                                 #
# --------------------------------------------------------------------------- #

_BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/126.0.0.0"


def test_session_for_returns_the_default_session_without_a_user_agent(tmp_path):
    """An entry naming no user_agent keeps the shared default session."""
    from commoner_probe.academia import AcademicJobsProbe

    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [_INST_GENERIC]))
    assert probe._session_for(_INST_GENERIC) is probe.session
    assert probe._sessions == {}


def test_session_for_builds_a_session_carrying_the_requested_user_agent(tmp_path):
    """The registry string reaches the session, and the default is untouched."""
    from commoner_probe.academia import AcademicJobsProbe
    from commoner_probe.http_client import USER_AGENT

    inst = dict(_INST_IIM, user_agent=_BROWSER_UA)
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))
    session = probe._session_for(inst)

    assert session is not probe.session
    assert session._user_agent == _BROWSER_UA
    assert probe.session._user_agent == USER_AGENT


def test_session_for_caches_by_user_agent_string(tmp_path):
    """Two institutions naming one string share one session; a third gets its own."""
    from commoner_probe.academia import AcademicJobsProbe

    a = dict(_INST_IIM, id="iim-a", user_agent=_BROWSER_UA)
    b = dict(_INST_IIM, id="iim-b", user_agent=_BROWSER_UA)
    c = dict(_INST_IIM, id="iim-c", user_agent="curl/8.7.1")
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [a, b, c]))

    assert probe._session_for(a) is probe._session_for(b)
    assert probe._session_for(c) is not probe._session_for(a)
    assert len(probe._sessions) == 2


def test_probe_institution_fetches_the_listing_with_the_institution_session(tmp_path):
    """The WAF-blocked listing goes out on the registry User-Agent, not the default."""
    from commoner_probe.academia import AcademicJobsProbe

    html = "<html><body><a href='/ad.pdf'>Assistant Professor</a></body></html>"
    inst = dict(_INST_GENERIC, user_agent=_BROWSER_UA)
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))
    probe.session = FakeSession({}, forbid_calls=True)
    ua_session = FakeSession({"demo.example.ac.in/careers": FakeResp(html)})
    probe._sessions[_BROWSER_UA] = ua_session

    probe.probe_institution(inst, pdf=None, dry_run=False)

    assert ua_session.calls == ["https://demo.example.ac.in/careers"]


def test_probe_institution_retries_the_robots_override_on_the_same_session(tmp_path):
    """The override retry must not fall back to the default User-Agent."""
    pytest.importorskip("bs4")
    from commoner_probe.academia import AcademicJobsProbe

    inst = dict(_INST_GENERIC, user_agent=_BROWSER_UA, robots_override=True)
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))
    probe.session = FakeSession({}, forbid_calls=True)

    class RobotsSession:
        def __init__(self) -> None:
            self.calls: list[bool] = []

        def get(self, url, **kwargs):
            respect = kwargs.get("respect_robots", True)
            self.calls.append(respect)
            if respect:
                raise PermissionError("robots.txt disallows")
            return FakeResp(_AD_HTML)

    ua_session = RobotsSession()
    probe._sessions[_BROWSER_UA] = ua_session

    records = probe.probe_institution(inst, pdf=None, dry_run=False)

    assert ua_session.calls == [True, False]
    assert records[0]["source_method"] == "public-interest override"


def test_probe_hands_the_fetcher_the_institution_session(tmp_path):
    """A WAF refusing the listing refuses the PDF behind it for the same reason."""
    from commoner_probe.academia import AcademicJobsProbe

    inst = dict(_INST_GENERIC, user_agent=_BROWSER_UA)
    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [inst]))
    probe.session = FakeSession({}, forbid_calls=True)
    ua_session = FakeSession({"demo.example.ac.in/careers": FakeResp("<html>no ads</html>")})
    probe._sessions[_BROWSER_UA] = ua_session

    seen: list[object] = []
    original = probe._fetcher

    def record_fetcher(enabled, session=None, inst=None):
        seen.append(session)
        return original(enabled, session, inst)

    probe._fetcher = record_fetcher
    probe.probe(download=True)

    assert seen == [ua_session]


def test_probe_hands_the_fetcher_the_default_session_without_a_user_agent(tmp_path):
    """The default path is unchanged: no user_agent field, no extra session."""
    from commoner_probe.academia import AcademicJobsProbe

    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [_INST_GENERIC]))
    probe.session = FakeSession({"demo.example.ac.in/careers": FakeResp("<html>no ads</html>")})

    seen: list[object] = []
    original = probe._fetcher

    def record_fetcher(enabled, session=None, inst=None):
        seen.append(session)
        return original(enabled, session, inst)

    probe._fetcher = record_fetcher
    probe.probe(download=True)

    assert seen == [probe.session]
    assert probe._sessions == {}


def test_bundled_registry_names_a_user_agent_where_a_waf_needs_one():
    """The `user_agent` field must reach the BUNDLED registry, not only `--registry`.

    The field shipped in 0.17.0 with no bundled row using it, so a default CLI
    run kept the 403 the field exists to clear. Both institutions below answer
    403 to every commoner-probe User-Agent, measured 2026-08-23.
    """
    from commoner_probe.academia.registry import load_registry

    by_id = {inst["id"]: inst for inst in load_registry()}
    for inst_id in ("iim-bangalore", "iim-bodhgaya"):
        assert by_id[inst_id].get("user_agent"), inst_id


def test_bundled_registry_states_a_reason_for_every_override():
    """A `user_agent` or a `robots_override` departs from the default. Say why."""
    from commoner_probe.academia.registry import load_registry

    for inst in load_registry():
        if inst.get("user_agent"):
            assert inst.get("user_agent_reason"), inst["id"]
        if inst.get("robots_override") is True:
            assert inst.get("robots_override_reason"), inst["id"]


class RecordingSession:
    """Records the kwargs of every request, so a test can read `respect_robots`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResp("<html>ok</html>")


def test_fetcher_carries_the_robots_override_to_the_institution_s_own_documents(tmp_path):
    """A registry override must reach the PDF, not stop at the listing page.

    A host that refuses `/robots.txt` to every User-Agent reads as disallow-all.
    The listing retry alone leaves ads with `pdf_path: null` and no error.
    """
    from commoner_probe.academia.pdf_text import Fetcher

    session = RecordingSession()
    fetcher = Fetcher(session, tmp_path / "pdfs", tmp_path,
                      "https://www.demo.example.ac.in/careers")

    fetcher.get_html("https://demo.example.ac.in/ad/1")

    assert session.calls[0][1].get("respect_robots") is False


def test_fetcher_leaves_a_third_party_link_under_robots(tmp_path):
    """The override covers the institution's own site. It covers nothing else."""
    from commoner_probe.academia.pdf_text import Fetcher

    session = RecordingSession()
    fetcher = Fetcher(session, tmp_path / "pdfs", tmp_path,
                      "https://www.demo.example.ac.in/careers")

    fetcher.get_html("https://cdn.other.example.com/ad.pdf")

    assert "respect_robots" not in session.calls[0][1]


def test_fetcher_without_an_override_sends_no_robots_kwarg(tmp_path):
    """The default path is unchanged: no override field, no extra kwarg."""
    from commoner_probe.academia.pdf_text import Fetcher

    session = RecordingSession()
    Fetcher(session, tmp_path / "pdfs", tmp_path).get_html("https://demo.example.ac.in/ad/1")

    assert "respect_robots" not in session.calls[0][1]


def test_probe_gives_the_fetcher_the_override_only_when_the_registry_asks(tmp_path):
    """`_fetcher` reads `robots_override` from the institution row."""
    from commoner_probe.academia import AcademicJobsProbe

    probe = AcademicJobsProbe(tmp_path, sleep=0, registry_path=_registry(tmp_path, [_INST_GENERIC]))

    plain = probe._fetcher(True, probe.session, _INST_GENERIC)
    opted_in = probe._fetcher(True, probe.session, dict(_INST_GENERIC, robots_override=True))

    assert plain.robots_override_for is None
    assert opted_in.robots_override_for == _INST_GENERIC["career_page_url_guess"]


# --------------------------------------------------------------------------- #
# Deadline coverage, and what a null closing_date means                        #
# --------------------------------------------------------------------------- #


def test_read_deadline_separates_never_looked_from_found_nothing():
    """The four states must stay four. A boolean collapses the last two.

    academiaindia cannot tell an expired posting from an unread one while a
    null `closing_date` carries both meanings.
    """
    from commoner_probe.academia.pdf_text import read_deadline

    assert read_deadline(None) == (None, "not_examined")
    assert read_deadline("   ") == (None, "not_examined")
    assert read_deadline("Last date: April 30, 2026")[1] == "read"
    assert read_deadline("This is a rolling advertisement; the PI will shortlist")[1] == "rolling"
    assert read_deadline("How to Apply: send a CV by email to hr@example.ac.in")[1] == "not_found"


def test_find_deadline_reads_a_numeric_date_after_the_word_deadline():
    """IITH, verbatim. `deadline` reached a month-name date and never a numeric one."""
    from commoner_probe.academia.pdf_text import find_deadline

    assert find_deadline("The deadline for applications is 5:00 pm, 22/04/2026") == "22/04/2026"


def test_find_deadline_survives_the_dropped_ti_ligature():
    """IITH renders `Applica ons`. A regex anchored on the correct spelling
    returns a plausible, quiet nothing on a document that states a date."""
    from commoner_probe.academia.pdf_text import find_deadline

    assert find_deadline("Applica ons must be submitted on or before September 15, 2026")
    assert find_deadline("Applica on Last Date : 15/09/2026") == "15/09/2026"
    assert find_deadline("Applications must be submitted on or before September 15, 2026")


def test_the_ligature_helper_has_one_home_and_stays_importable_from_dopo():
    """It is a property of PDF extraction, not of BPRD. Two copies would drift."""
    from commoner_probe.dopo_catalogue import term_pattern as from_dopo
    from commoner_probe.textparse import term_pattern as from_textparse

    assert from_dopo is from_textparse
    assert from_textparse("Sanctioned").search("Sanc oned")


def test_iit_hyderabad_reads_the_deadline_out_of_the_advertisement_pdf():
    """It read link text only and never opened the document behind the link."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_hyderabad

    html = '<a href="/ads/chy_akm_lab.pdf">Advertisement for Research Associate</a>'

    class FakeFetcher:
        def pdf_text(self, pdf_url):
            return ("pdfs/chy_akm_lab.pdf", "The deadline for applications is 5:00 pm, 22/04/2026")

    ads = iit_hyderabad.parse(html, "https://iith.ac.in/careers/", datetime(2026, 6, 1), FakeFetcher())

    assert len(ads) == 1
    assert ads[0]["closing_date"] == "2026-04-22"
    assert ads[0]["closing_date_status"] == "read"
    assert ads[0]["pdf_parsed"] is True


def test_iit_hyderabad_marks_a_rolling_call_rather_than_leaving_it_null():
    """A rolling call has no deadline by design. That is not a parser miss."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_hyderabad

    html = '<a href="/ads/mae_ra1.pdf">Advertisement for Research Associate-I</a>'

    class FakeFetcher:
        def pdf_text(self, pdf_url):
            return ("pdfs/mae_ra1.pdf",
                    "This is a rolling advertisement; the PI will evaluate and shortlist")

    ads = iit_hyderabad.parse(html, "https://iith.ac.in/careers/", datetime(2026, 6, 1), FakeFetcher())

    assert ads[0]["closing_date"] is None
    assert ads[0]["closing_date_status"] == "rolling"


def test_iit_hyderabad_says_not_examined_when_no_document_was_opened():
    """`--no-download` must not look like a failed read."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_hyderabad

    html = '<a href="/ads/x.pdf">Advertisement for Research Associate</a>'
    ads = iit_hyderabad.parse(html, "https://iith.ac.in/careers/", datetime(2026, 6, 1), None)

    assert ads[0]["closing_date_status"] == "not_examined"


def test_a_record_written_before_closing_date_status_still_validates():
    """The field is new. Rows on disk carry no value and must not start failing."""
    import json
    from importlib import resources

    schema = json.loads(
        resources.files("commoner_probe.schemas")
        .joinpath("manifest_academic_job.schema.json").read_text(encoding="utf-8")
    )
    assert "closing_date_status" not in schema.get("required", [])
    assert schema["properties"]["closing_date_status"]["enum"] == [
        "read", "rolling", "not_found", "not_examined"
    ]


def test_find_deadline_reads_apply_by_without_swallowing_a_start_date():
    """`should apply by email to <address> by 25-08-2026` (IITH, verbatim).

    Anchored on `apply by`, never on a bare `by`. A bare `by` also introduces a
    start date, and a wrong date sold as a deadline is worse than a null.
    """
    from commoner_probe.academia.pdf_text import find_deadline

    assert find_deadline(
        "candidates should apply by email to a@phy.iith.ac.in by 25-08-2026"
    ) == "25-08-2026"
    assert find_deadline("Eligible candidates should apply by 01-09-2026") == "01-09-2026"
    assert find_deadline("Eligible persons should apply by filling out the form") is None
    assert find_deadline("The position starts by 01-06-2026. Contact hr@x.ac.in") is None


def test_parse_deadline_iso_reads_a_day_first_ordinal_date():
    """`24th August 2026`. strptime has no directive for the ordinal suffix."""
    from commoner_probe.academia.pdf_text import parse_deadline_iso

    assert parse_deadline_iso("24th August 2026") == "2026-08-24"
    assert parse_deadline_iso("8th July 2026") == "2026-07-08"
    assert parse_deadline_iso("August 24, 2026") == "2026-08-24"


def test_a_record_with_a_date_never_reports_that_nobody_looked():
    """Seven parsers extract a closing date and only one names the status.

    A bare default stamps `not_examined` beside a real date, and a consumer
    filtering on `read` then drops known deadlines.
    """
    from commoner_probe.academia.probe import _closing_status

    assert _closing_status({"closing_date": "2026-04-22"}) == "read"
    assert _closing_status({"closing_date": "2026-04-22",
                            "closing_date_status": "not_examined"}) == "read"
    assert _closing_status({"closing_date": None}) == "not_examined"
    assert _closing_status({"closing_date": None,
                            "closing_date_status": "rolling"}) == "rolling"


def test_a_rolling_review_does_not_deny_a_printed_deadline():
    """`rolling basis` describes the review cadence, not the closing date.

    Reading it as rolling asserts that no deadline exists, on a document that
    prints one. That is worse than reading none.
    """
    from commoner_probe.academia.pdf_text import read_deadline

    assert read_deadline(
        "Applications are reviewed on a rolling basis and accepted until 31 December 2026"
    ) == ("31 December 2026", "read")
    assert read_deadline(
        "Reviewed on a rolling basis. Accepted until December 31, 2026"
    )[1] == "read"
    # No date anywhere. `rolling basis` alone must not assert one does not exist.
    assert read_deadline("Applications are reviewed on a rolling basis.")[1] == "not_found"
    # An explicitly deadline-free call still reads as rolling.
    assert read_deadline("This is a rolling advertisement; the PI will shortlist")[1] == "rolling"


def test_iit_hyderabad_publishes_no_date_it_cannot_normalise():
    """The numeric patterns accept a two-digit year and the ISO coercion does not.

    `22/04/26` would otherwise reach the corpus verbatim beside every other
    parser's ISO value, carrying status `read`.
    """
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_hyderabad

    html = '<a href="/ads/x.pdf">Advertisement for Research Associate</a>'

    class FakeFetcher:
        def pdf_text(self, pdf_url):
            return ("pdfs/x.pdf", "Application deadline: 22/04/26")

    ads = iit_hyderabad.parse(html, "https://iith.ac.in/careers/", datetime(2026, 6, 1), FakeFetcher())

    assert ads[0]["closing_date"] is None
    assert ads[0]["closing_date_status"] == "not_found"


def test_classify_document_labels_every_shape_the_requester_measured():
    """The eight non-advertisements found in a live 364-record corpus.

    A career page serves the advertisement and its paperwork. 38 of 79 registry
    institutions use the generic parser, and it read every recruitment link as
    an ad.
    """
    from commoner_probe.academia.parsers.parser_utils import classify_document

    cases = {
        "Result of the recruitment for the post of Deputy Registrar": "results_notice",
        "Provisionally selected candidates for the position of Technical Officer": "results_notice",
        "Corrigendum": "corrigendum",
        "Faculty Recruitment Manual": "policy_document",
        "Sanctioned Faculty Positions": "sanctioned_posts",
        "Previous Question Papers (Permanent Non-Teaching Staff)": "exam_material",
        "Instructions for Online Recruitment Application Form": "application_form",
        "Click here to fill Online Recruitment Application Form": "application_form",
    }
    for title, expected in cases.items():
        assert classify_document(title) == expected, title


def test_classify_document_defaults_to_advertisement():
    """Only a positive match reclassifies. Everything else is offered as an ad."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    for title in (
        "Advertisement for the post of Assistant Professor",
        "Recruitment of Junior Research Fellow under a DST project",
        "Walk-in interview for Project Scientist",
    ):
        assert classify_document(title) == "advertisement", title


def test_classify_document_survives_the_dropped_ti_ligature():
    """These titles are often the PDF filename, or text lifted out of one."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    assert classify_document("Sanc oned Faculty Posi ons") == "sanctioned_posts"
    assert classify_document("No fica on of Results") == "results_notice"
    assert classify_document("Applica on Form") == "application_form"


def test_generic_parser_labels_a_non_advertisement():
    """It had no filter of any kind. `grep -nE '_SKIP|skip'` returned nothing."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic

    html = (
        '<p><a href="/recruitment/manual.pdf">Faculty Recruitment Manual</a></p>'
        '<p><a href="/recruitment/advt-01.pdf">Advertisement for Assistant Professor</a></p>'
    )
    ads = generic.parse(html, "https://demo.example.ac.in/careers", datetime(2026, 6, 1))

    by_title = {a["title"]: a["document_class"] for a in ads}
    assert by_title["Faculty Recruitment Manual"] == "policy_document"
    assert by_title["Advertisement for Assistant Professor"] == "advertisement"


def test_a_record_written_before_document_class_still_validates():
    """The field is new. Rows on disk carry no value and must not start failing."""
    import json
    from importlib import resources

    schema = json.loads(
        resources.files("commoner_probe.schemas")
        .joinpath("manifest_academic_job.schema.json").read_text(encoding="utf-8")
    )
    assert "document_class" not in schema.get("required", [])
    assert schema["properties"]["document_class"]["default"] == "advertisement"


def test_a_sibling_link_never_decides_a_document_class():
    """A career page groups an advertisement with its corrigendum in one cell.

    Shared context labelled the real advertisement `corrigendum`, and a
    consumer filtering out non-advertisements then hid a genuine opening. The
    classifier reads the link's own text and URL, never its neighbours'.
    """
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic

    html = (
        '<td><a href="/advt-01.pdf">Advertisement for Assistant Professor</a> '
        '<a href="/corr-01.pdf">Corrigendum</a></td>'
    )
    ads = generic.parse(html, "https://demo.example.ac.in/careers", datetime(2026, 6, 1))

    by_title = {a["title"]: a["document_class"] for a in ads}
    assert by_title["Advertisement for Assistant Professor"] == "advertisement"
    assert by_title["Corrigendum"] == "corrigendum"


def test_classify_document_reads_the_links_own_url():
    """A link reading only "English Version" points at Corrigendum-English-Version.pdf."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    assert classify_document(
        "English Version",
        "https://iisc.ac.in/wp-content/uploads/2023/01/Corrigendum-English-Version.pdf",
    ) == "corrigendum"


def test_classify_document_ignores_a_query_string():
    """A query string can name another document entirely."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    assert classify_document("Advertisement for Professor", "/apply?doc=corrigendum") == "advertisement"


def test_generic_parser_labels_site_chrome_as_navigation():
    """Menus, headers and footers repeat the careers links on every page.

    BITS, Plaksha, UoH, TISS and ISB each produced menu items as ads on
    2026-10-31: "Jobs", "Research Positions", "Teaching Positions". They are
    labelled, never dropped, so a wrong label stays visible.
    """
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic

    html = (
        '<header><a href="/careers">Careers @ UoH Job Postings & Recruitment</a></header>'
        '<nav><ul class="dropdown-menu"><li><a href="/jobs/teaching/">Teaching Positions</a></li></ul></nav>'
        '<div class="main-menu"><a href="/recruitment/research">Research Positions</a></div>'
        '<div role="navigation"><a href="/jobs">Jobs</a></div>'
        '<footer><a href="/careers/jobs/non-faculty">Non-Faculty Roles</a></footer>'
        '<main><a href="/advt/2026-02.pdf">Faculty Positions: Professors, Associate &amp; '
        'Assistant Professors (37 posts)</a></main>'
    )
    ads = generic.parse(html, "https://demo.example.ac.in/careers", FETCHED_GENERIC)

    by_title = {a["title"]: a["document_class"] for a in ads}
    assert by_title["Careers @ UoH Job Postings & Recruitment"] == "navigation"
    assert by_title["Teaching Positions"] == "navigation"
    assert by_title["Research Positions"] == "navigation"
    assert by_title["Jobs"] == "navigation"
    assert by_title["Non-Faculty Roles"] == "navigation"
    assert by_title[
        "Faculty Positions: Professors, Associate & Assistant Professors (37 posts)"
    ] == "advertisement"


def test_a_header_css_class_does_not_mark_navigation():
    """BITS wraps its real advertisements in `class="header-…"`. Only the tag counts."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic

    html = (
        '<div class="page-header"><a href="/lead-pop">Inviting Applications For LEAD '
        'Centre - Professor of Practice - Hyderabad Campus</a></div>'
    )
    ads = generic.parse(html, "https://demo.example.ac.in/careers", FETCHED_GENERIC)
    assert ads[0]["document_class"] == "advertisement"


def test_a_category_heading_outside_a_menu_is_navigation():
    """IIT Roorkee lists its sections as plain links: "Project Jobs", "Faculty Positions"."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic

    html = (
        '<ul><li><a href="/careers/project-jobs/index.html">Project Jobs</a></li>'
        '<li><a href="/recruitment/faculty/index.html">Faculty Positions</a></li>'
        '<li><a href="/recruit/assistant-professors">Recruitment of Assistant Professors</a></li>'
        '<li><a href="/advt/fp.pdf">Faculty Positions</a></li></ul>'
    )
    ads = generic.parse(html, "https://demo.example.ac.in/careers", FETCHED_GENERIC)

    by_url = {a["original_url"].rsplit("/", 2)[-2] + "/" + a["original_url"].rsplit("/", 1)[-1]: a["document_class"] for a in ads}
    assert by_url["project-jobs/index.html"] == "navigation"
    assert by_url["faculty/index.html"] == "navigation"
    # Specific words make it an advertisement.
    assert by_url["recruit/assistant-professors"] == "advertisement"
    # A document is never a heading, whatever its link text.
    assert by_url["advt/fp.pdf"] == "advertisement"


def test_classify_document_labels_admissions_and_result_notifications():
    """IIT Bhubaneswar's marquee and DU's result list, both seen 2026-10-31."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    assert classify_document(
        "M.Tech Spot Round Admission 2026-27 [Tentative Vacancy Updated]"
    ) == "admission_notice"
    assert classify_document(
        "Ph.D Round the Year Admission Now Open, Click to Apply!"
    ) == "admission_notice"
    assert classify_document(
        "Result Notification for the Post of Assistant Professor in the Department of GRS"
    ) == "results_notice"


def test_classify_document_labels_selection_stage_notices():
    """Visva-Bharati, IISc and IIM Ranchi link titles, seen 2026-11-03."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    for title in (
        "Final List of Shortlisted Candidates for the post of Assistant Professor of French",
        "Dept. of Bengali - Provisional lists of \"Shortlisted for Interview\"",
        "Candidates shortlisted and not shortlisted for the post of Assistant Professor",
        "Centre for Modern European Languages - Provisional Screening report",
        "Candidates found suitable for recruitment of Research Assistant",
        "Declaration of list of Qualified candidates in the Written Examination",
        "Notice - Interview/Viva-Voce Examination for engagement of ABPF",
        "Notice regarding the document verification and skill test for Section Officer",
        "Announcement of Seminar & Interview Schedule of Special Recruitment Drive",
        "Reporting time and venue for the walk-in interview for the post",
        "List of Eligible candidates and Date of Written Test for the post of MTS",
        "List of Eligible candidates for Written Test for the post of Record Keeper",
    ):
        assert classify_document(title) == "results_notice", title


def test_generic_reads_a_leading_month_first_stamp_as_publication_date():
    """Visva-Bharati prefixes each entry with "Oct 13 2026". It is the posting date."""
    from commoner_probe.academia.parsers import generic

    html = (
        '<ul><li><a href="files/a.pdf">Oct 13 2026 Advertisement for Teaching posts '
        "(Advertisement No. 03/2026)</a></li>"
        '<li><a href="files/b.pdf">Jan 09 2021 Dept of Zoology - Advertisement for '
        "Guest Teacher</a></li></ul>"
    )
    ads = generic.parse(html, "https://www.visvabharati.ac.in/CareeratVB.html", FETCHED_GENERIC)
    assert [(a["publication_date"], a["closing_date"]) for a in ads] == [
        ("2026-10-13", None),
        ("2021-01-09", None),
    ]


def test_split_leading_stamp_ignores_a_day_first_date():
    """A day-first date at the start can be a deadline, so it is not a stamp."""
    from commoner_probe.academia.parsers.parser_utils import split_leading_stamp

    assert split_leading_stamp("Oct 13 2026 Advt") == ("2026-10-13", " Advt")
    assert split_leading_stamp("30.11.2026: last date extended") == (
        None, "30.11.2026: last date extended",
    )


def test_classify_document_keeps_ads_that_mention_selection_steps():
    """An advertisement's own text names the later stages. It stays an ad."""
    from commoner_probe.academia.parsers.parser_utils import classify_document

    for title in (
        "Professor — Only Email shall be sent for calling the shortlisted candidates for interview.",
        "Walk-in interview for engagement of one (1) Technology Agent",
        "Advertisement for Teaching posts (Advertisement No. 03/2026 Dated 13/10/2026)",
        "Local Advertisement from eligible candidates for engagement of one Counsellor",
    ):
        assert classify_document(title) == "advertisement", title


def test_schema_enum_matches_document_classes():
    """A value the code emits and the schema rejects fails every validating consumer."""
    import json
    from importlib import resources

    from commoner_probe.academia.parsers.parser_utils import DOCUMENT_CLASSES

    schema = json.loads(
        resources.files("commoner_probe.schemas")
        .joinpath("manifest_academic_job.schema.json").read_text(encoding="utf-8")
    )
    assert set(schema["properties"]["document_class"]["enum"]) == set(DOCUMENT_CLASSES)


FETCHED_GENERIC = datetime(2026, 10, 31)


def test_a_printed_last_date_beats_a_mention_of_a_rolling_call():
    """IIT Goa's 2021 special drive names the institute's other, rolling call."""
    from commoner_probe.academia.pdf_text import read_closing_date

    other = ("Applicants to the Rolling Advertisement who are interested in being considered "
             "for this special recruitment drive must apply again.\n")
    assert read_closing_date(other + "Last Date of Application: 02 November 2021") == ("2021-11-02", "read")
    assert read_closing_date(other) == (None, "rolling")


def test_a_current_date_beats_an_old_one():
    from commoner_probe.academia.pdf_text import find_deadline, read_deadline

    text = "Last date: 02 November 2021 (extended)\nLast date: 31 December 2099"
    assert read_deadline(text) == ("31 December 2099", "read")
    assert find_deadline("Last date: 02 November 2021") is None


def test_a_refused_page_stays_not_examined(tmp_path):
    from commoner_probe.academia.probe import AcademicJobsProbe

    probe = AcademicJobsProbe(tmp_path, sleep=0)
    inst = {"id": "iim-x", "name": "X", "parser": "iim_recruit", "career_page_url_guess": "https://x.example"}
    probe._fetch_listing = lambda *a, **k: ("", "robots_blocked", None)
    (rec,) = probe.probe_institution(inst, pdf=None, dry_run=False)
    assert (rec["fetch_status"], rec["closing_date_status"]) == ("robots_blocked", "not_examined")


@pytest.mark.parametrize("title", [
    "Notice No. 02/NF-20: Accountant Selection process",
    "Notice No. 04/NF-20: Physical Training Instructor Selection Process",
    "Notice for selection process for the position of Library Trainee",
    "Advertisement for Operations Manager in SATHI Centre",
    "Applications are invited for the post of Project Attendant",
    "Notice for selection process for Science Communication Officer",
])
def test_support_roles_are_non_faculty(title):
    from commoner_probe.academia.parsers.parser_utils import classify_post_type

    assert classify_post_type(title) == "NonFaculty"
