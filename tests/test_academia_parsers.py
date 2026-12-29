"""Tests for the migrated institution-specific academia parsers.

Each parser is exercised against a small HTML fixture; we assert the probe-native
dict shape (plain dicts, string post_type/contract_status) and key fields.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

FETCHED = datetime(2026, 6, 1)


def test_dispatch_now_resolves_migrated_parsers():
    from commoner_probe.academia.parsers import (
        UNMIGRATED_PARSERS,
        anna_university,
        get_parser,
        iit_kanpur,
        private_university,
    )

    assert get_parser("iit_kanpur") is iit_kanpur.parse
    assert get_parser("anna_university") is anna_university.parse
    assert get_parser("private_university") is private_university.parse
    # No longer falling back to generic:
    assert not {"iit_kanpur", "anna_university", "private_university"} & UNMIGRATED_PARSERS


def test_iit_kanpur_extracts_department_blocks():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_kanpur

    html = (
        "<div>Physics: We seek faculty in condensed matter and astrophysics. "
        "Chemistry: Positions in organic and physical chemistry.</div>"
    )
    ads = iit_kanpur.parse(html, "https://iitk.ac.in/dofa/department-wise", FETCHED)
    depts = {a["department"] for a in ads}
    assert "Physics" in depts and "Chemistry" in depts
    phys = next(a for a in ads if a["department"] == "Physics")
    assert phys["post_type"] == "Faculty"
    assert phys["contract_status"] == "TenureTrack"
    assert phys["institution_id"] == "__placeholder__"
    assert "condensed matter" in phys["raw_text_excerpt"]
    assert phys["pdf_parsed"] is False


def test_iit_kanpur_reads_one_ad_for_each_accordion_and_nothing_else():
    """On 2026-12-29 the live page gave "Job Description", "Thrust Areas" and its own
    footer as departments, and missed Mathematics."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_kanpur

    def unit(name, body):
        return (f'<div class="acc_container"><button class="accordeon">{name}:</button>'
                f'<div class="acc_panel"><p>{body}</p></div></div>')
    html = ("<h3>Department-Wise Area of Specialization</h3>"
            + unit("Chemistry", "Physical Chemistry: spectroscopy. Job Description: teach.")
            + unit("Mathematics", "Applications are invited in all areas.")
            + unit("Materials Science Programme", "")
            + "<p>Application Process: write to us.</p><footer>IIT Kanpur Developed and Maintained By: Web Team</footer>")
    ads = iit_kanpur.parse(html, "https://iitk.ac.in/dofa", FETCHED)
    assert [a["department"] for a in ads] == ["Chemistry", "Mathematics", "Materials Science Programme"]
    assert "Physical Chemistry: spectroscopy" in ads[0]["raw_text_excerpt"]
    assert ads[2]["raw_text_excerpt"] is None


def test_anna_university_parses_recruitment_table():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import anna_university

    html = """
    <table>
      <tr><td>1</td><td><a href="/jobs/ap-civil.pdf">Assistant Professor</a></td>
          <td>Civil Engineering</td><td>31.12.2026</td></tr>
    </table>
    """
    ads = anna_university.parse(html, "https://www.annauniv.edu/events.php", FETCHED)
    assert len(ads) == 1
    ad = ads[0]
    assert ad["post_type"] == "Faculty"
    assert ad["department"] == "Civil Engineering"
    assert ad["closing_date"] == "2026-12-31"
    assert ad["original_url"].endswith("ap-civil.pdf")


def test_private_university_block_parsing():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import private_university

    html = """
    <article>
      <h3>Assistant Professor of Economics</h3>
      <a href="/apply">Apply</a>
      Applications due Jan 15, 2026.
    </article>
    """
    ads = private_university.parse(html, "https://shivnadar.edu.in/careers", FETCHED)
    assert ads
    ad = ads[0]
    assert "Professor" in ad["title"]
    assert ad["post_type"] == "Faculty"
    assert ad["closing_date"] == "2026-01-15"
    assert ad["pdf_parsed"] is False


def test_private_university_apu_follows_subpages_via_fetcher():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import private_university

    index_html = """
    <article>
      <a href="https://azimpremjiuniversity.edu.in/jobs/faculty-economics">Faculty Positions in Economics</a>
      Deadline Feb 10, 2026
    </article>
    """
    position_html = (
        "<html><h1>Faculty Positions in Economics</h1>"
        "<meta name='description' content='We invite applications for faculty in Economics.'>"
        "<p>We invite applications from scholars in development economics.</p>"
        "<section><h3>Requirements</h3> PhD in Economics. Open Positions: 2</section></html>"
    ) + ("padding " * 200)

    class FakeFetcher:
        def get_html(self, url):
            return position_html

    ads = private_university.parse(
        index_html, "https://azimpremjiuniversity.edu.in/jobs/role:faculty", FETCHED, FakeFetcher()
    )
    assert ads
    ad = ads[0]
    assert ad["title"].startswith("Faculty Positions in Economics")
    assert ad["number_of_posts"] == 2  # lifted from "Open Positions: 2"
    assert ad["unit_eligibility"] and "PhD" in ad["unit_eligibility"]


# Trimmed from the live https://www.iiti.ac.in/careers/teaching_positions page
# (18 October 2026): two cards, mixed hosts, an http:// link, and Hindi copies.
IIT_INDORE_TEACHING_POSITIONS = """
<div class="tp-listings">
<div class="tp-card"><div class="tp-card-main"><div class="tp-info">
<h2 class="tp-job-title">Faculty Recruitment for Special Recruitment Drive (Backlog Vacancies)</h2>
<div class="tp-value"><ul><li>Civil Engineering</li><li>Physics</li></ul>
<p><a href="https://iiti.ac.in/uploads/career/2026/Aug/teaching/20260702054720.pdf">Corrigendum</a></p>
<p><a href="http://iiti.ac.in/uploads/career/2026/Aug/teaching/Notification%20June%209_10%20adv.pdf">Notification</a></p>
</div></div></div>
<div class="tp-card-footer"><div class="tp-adv-link">
<span class="tp-adv-link-label">Advertisement Details:</span>
<span class="tp-adv-number">IITI/FACREC/SRD/2026/JUNE/10</span>
<a href="https://www.iiti.ac.in/uploads/career/2026/Jul/3a071baa90bb789a7a5c157aad516b08.pdf" class="btn-view-doc">View</a>
</div><div class="tp-actions">
<a href="https://iiti.ac.in/uploads/career/2026/Jul/2026-07-02%20Amended%20Advtt.%20SRD.%20-%20Hindi.pdf">Hindi Version</a>
<a href="https://ofa.iiti.ac.in/facrec_2026_june/">Apply</a>
</div></div></div>
<div class="tp-card"><div class="tp-card-main"><div class="tp-info">
<h2 class="tp-job-title">Regular Faculty Recruitment</h2>
<div class="tp-value"><p><a href="https://iiti.ac.in/uploads/career/2026/Aug/teaching/Notification%20June%209_10%20adv.pdf">Notification</a></p></div>
</div></div>
<div class="tp-card-footer"><div class="tp-adv-link">
<span class="tp-adv-number">IITI/FACREC/2026/JUNE/09</span>
<a href="https://www.iiti.ac.in/uploads/career/2026/Jul/9c141b75ace2fe6e38d7dcaca24203f3.pdf" class="btn-view-doc">View</a>
</div><div class="tp-actions">
<a href="https://iiti.ac.in/uploads/career/2026/Jul/Advtt.%20June%202026%20-%20Fac.%20Rec.%20-%20Hindi.pdf">Hindi Version</a>
</div></div></div>
</div>
<a href="https://library.iiti.ac.in/wp-content/uploads/2025/10/Circular-Holidays-2026.pdf">Holiday circular</a>
"""

IIT_INDORE_URL = "https://www.iiti.ac.in/careers/teaching_positions"


def test_iit_indore_parses_teaching_positions_cards():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import get_parser, iit_indore

    assert get_parser("iit_indore") is iit_indore.parse
    ads = iit_indore.parse(IIT_INDORE_TEACHING_POSITIONS, IIT_INDORE_URL, FETCHED)
    assert [a["ad_number"] for a in ads] == [
        "IITI/FACREC/SRD/2026/JUNE/10",
        "IITI/FACREC/2026/JUNE/09",
    ]
    assert [a["title"] for a in ads] == [
        "Faculty Recruitment for Special Recruitment Drive (Backlog Vacancies)",
        "Regular Faculty Recruitment",
    ]
    assert [a["original_url"] for a in ads] == [
        "https://www.iiti.ac.in/uploads/career/2026/Jul/3a071baa90bb789a7a5c157aad516b08.pdf",
        "https://www.iiti.ac.in/uploads/career/2026/Jul/9c141b75ace2fe6e38d7dcaca24203f3.pdf",
    ]
    for ad in ads:
        assert ad["post_type"] == "Faculty"
        assert ad["contract_status"] == "Regular"


def test_iit_indore_normalizes_hosts_and_drops_hindi_copies():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_indore

    # The same PDF reached through http://, the bare host, and the www host
    # must collapse to one ad with one ID. Hindi copies and other hosts' PDFs drop.
    html = (
        "<div><p><strong>Notification for Faculty Positions 2026</strong></p>"
        "<p><a href='http://iiti.ac.in/uploads/career/2026/Aug/teaching/n.pdf'>Notification</a></p>"
        "<p><a href='https://iiti.ac.in/uploads/career/2026/Aug/teaching/n.pdf'>Notification</a></p>"
        "<p><a href='https://www.iiti.ac.in/uploads/career/2026/Aug/teaching/n.pdf'>Notification</a></p>"
        "<p><a href='https://iiti.ac.in/uploads/career/2026/Jul/Advtt - Hindi.pdf'>Hindi</a></p>"
        "<p><a href='https://library.iiti.ac.in/wp-content/uploads/2025/10/c.pdf'>Circular</a></p></div>"
    )
    ads = iit_indore.parse(html, IIT_INDORE_URL, FETCHED)
    assert len(ads) == 1
    assert ads[0]["original_url"] == "https://www.iiti.ac.in/uploads/career/2026/Aug/teaching/n.pdf"
    assert ads[0]["title"] == "Notification for Faculty Positions 2026"
    http_only = html.replace("https://www.iiti.ac.in/uploads", "http://iiti.ac.in/uploads")
    assert iit_indore.parse(http_only, IIT_INDORE_URL, FETCHED)[0]["id"] == ads[0]["id"]


def test_iit_rolling_split_into_units():
    from commoner_probe.academia.pdf_text import split_into_units

    text = (
        "1   Department of Physics      Condensed matter physics      Publications: 3 papers\n"
        "2   Department of Chemistry    Organic chemistry             Publications: 4 papers\n"
    )
    blocks = split_into_units(text)
    assert [b.unit_num for b in blocks] == [1, 2]
    assert blocks[0].unit_name == "Department of Physics"
    assert blocks[1].unit_name == "Department of Chemistry"


def test_iit_rolling_parse_emits_per_unit_ads(monkeypatch):
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import get_parser, iit_rolling

    assert get_parser("iit_rolling") is iit_rolling.parse

    body = (
        "Rolling Advertisement No. IITD/AP/2026/1\n"
        "Extent of reservation as follows: SC-15% ST-7.5% OBC(NCL)-27% EWS-10% PwBD-4%.\n"
        "1   Department of Physics      Condensed matter physics\n"
        "2   Department of Chemistry    Organic chemistry\n"
    )
    # extract_text is mocked, so the (non-existent) downloaded path is never read.
    monkeypatch.setattr(iit_rolling, "extract_text", lambda p: body)

    class FakeFetcher:
        def download(self, url):
            from pathlib import Path
            return Path("/tmp/iitd-fake.pdf")

    html = '<a href="/files/AP-1-rolling.pdf">Areas of Specialization AP-1</a>'
    ads = iit_rolling.parse(html, "https://www.iitd.ac.in/jobs-iitd/index.html", FETCHED, FakeFetcher())

    assert ads
    depts = {a["department"] for a in ads}
    assert "Department of Physics" in depts and "Department of Chemistry" in depts
    assert all(a["pdf_parsed"] for a in ads)
    assert all(a["post_type"] == "Faculty" for a in ads)
    assert ads[0]["ad_number"] == "IITD/AP/2026/1"
    assert ads[0]["reservation_note"] and "SC-15%" in ads[0]["reservation_note"]
    assert ads[0]["apply_url"].startswith("https://ecampus.iitd.ac.in")


def test_iit_rolling_eligibility_survives_a_wrapped_unit_name(monkeypatch):
    """A long unit name wraps across several rows in the eligibility PDF's
    column layout. The old code read line 2 of the layout-extracted block,
    which for a wrapped name is still the name, never the criteria. The
    flow-anchored extraction must reach past it."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_rolling

    areas_text = "2   Long Wrapping Department Name For Testing   (1) Testing area\n"

    # layout=True (extract_text): the eligibility PDF's two columns read row
    # by row, so the wrapped name occupies the first several lines with no
    # criteria content at all — reproduces the real IIT Bombay defect shape.
    elig_layout_text = (
        "2   Long\n"
        "     Wrapping\n"
        "     Department Name For Testing   The candidate must have a PhD "
        "and a minimum of THREE publications.\n"
    )
    # layout=False (extract_text_flow): reading order, name then criteria.
    elig_flow_text = (
        "2\n"
        "Long Wrapping Department Name For Testing\n"
        "The candidate must have a PhD and a minimum of THREE publications.\n"
    )

    def fake_extract_text(path):
        return elig_layout_text if "eligibility" in str(path) else areas_text

    def fake_extract_text_flow(path):
        return elig_flow_text if "eligibility" in str(path) else areas_text

    monkeypatch.setattr(iit_rolling, "extract_text", fake_extract_text)
    monkeypatch.setattr(iit_rolling, "extract_text_flow", fake_extract_text_flow)

    class FakeFetcher:
        def download(self, url):
            from pathlib import Path
            return Path("/tmp/eligibility-fake.pdf" if "Eligibility" in url else "/tmp/areas-fake.pdf")

    html = (
        '<a href="/files/areas.pdf">Areas of Specialization</a>'
        '<a href="/files/Eligibility-criteria.pdf">Eligibility Criteria</a>'
    )
    ads = iit_rolling.parse(html, "https://www.iitb.ac.in/job-vacancy-ad/x", FETCHED, FakeFetcher())

    assert len(ads) == 1
    elig = ads[0]["unit_eligibility"]
    assert elig is not None
    assert "PhD" in elig and "publications" in elig
    assert "Wrapping" not in elig  # the old bug: a name fragment, not criteria


@pytest.mark.parametrize("wrapped", [False, True])
def test_iit_rolling_adjacent_units_keep_separate_eligibility(monkeypatch, tmp_path, wrapped):
    from commoner_probe.academia.parsers import iit_rolling

    names = ["Department Alpha", "Department Beta", "Department Gamma"]
    areas = "\n".join(f"{i}   {name}   (1) Area {i}" for i, name in enumerate(names, 1))
    headings = [name.replace(" ", "\n") if wrapped else name for name in names]
    flow = "\n".join(
        f"{i}\n{heading}\nPhD in subject {i} required."
        for i, heading in enumerate(headings, 1)
    ) + "\n"
    monkeypatch.setattr(iit_rolling, "extract_text", lambda path: areas)
    monkeypatch.setattr(iit_rolling, "extract_text_flow", lambda path: flow)

    class Fetcher:
        def download(self, url):
            return tmp_path / "fixture.pdf"

    html = ('<a href="/areas.pdf">Areas of Specialization</a>'
            '<a href="/eligibility.pdf">Eligibility Criteria</a>')
    ads = iit_rolling.parse(html, "https://www.iitb.ac.in/job-vacancy-ad/x", FETCHED, Fetcher())
    assert len(ads) == 3
    assert [ad["unit_eligibility"] for ad in ads] == [
        f"PhD in subject {i} required." for i in range(1, 4)
    ]


def test_unit_flow_empty_section_does_not_capture_next_heading():
    from commoner_probe.academia.pdf_text import split_into_units_flow

    text = "1\nDepartment Alpha\n2\nDepartment Beta\nPhD required.\n"
    assert split_into_units_flow(text, ["Department Beta", "Department Alpha"]) == {
        "Department Beta": "PhD required.",
    }


def test_iit_rolling_returns_empty_without_fetcher():
    from commoner_probe.academia.parsers import iit_rolling

    # No Fetcher (--no-download): PDF-based parser produces nothing, no crash.
    ads = iit_rolling.parse("<a href='AP-1.pdf'>x</a>", "https://www.iitd.ac.in/jobs", FETCHED, None)
    assert ads == []


def test_private_university_apu_degrades_without_fetcher():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import private_university

    index_html = """
    <article><h3>Faculty Positions in Economics</h3>
    <a href="https://azimpremjiuniversity.edu.in/jobs/faculty-economics">View</a></article>
    """
    # No fetcher -> APU branch returns [], falls back to index block parsing (no crash).
    ads = private_university.parse(
        index_html, "https://azimpremjiuniversity.edu.in/jobs/role:faculty", FETCHED, None
    )
    assert isinstance(ads, list)  # graceful, may be empty or index-only


# --------------------------------------------------------------------------- #
# iit_gandhinagar parser (rolling PoP page, department pipe-block)            #
# --------------------------------------------------------------------------- #


def test_get_parser_resolves_iit_gandhinagar():
    from commoner_probe.academia.parsers import UNMIGRATED_PARSERS, get_parser, iit_gandhinagar

    assert get_parser("iit_gandhinagar") is iit_gandhinagar.parse
    assert "iit_gandhinagar" not in UNMIGRATED_PARSERS


GANDHINAGAR = """<ul><li><a href="#faculty">Faculty</a></li>
<li><a href="/careers/pop">Professor of Practice</a></li></ul><p>Faculty Disciplines
Biological Engineering | Chemistry | Physics Interdisciplinary Centers Archaeological Sciences
| Design and Innovation | Safety | Sustainable Development
<a href="/careers/faculty">Find Out More</a> <a href="/careers/apply">Apply Now</a></p>
<p>Staff Non-Teaching Staff Contractual Staff Project Positions Students</p>"""


def test_iit_gandhinagar_lists_faculty_disciplines_as_faculty():
    """The page lists them under Faculty. They were published as Professor of Practice."""
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_gandhinagar

    *faculty, pop = iit_gandhinagar.parse(GANDHINAGAR, "https://iitgn.ac.in/careers", FETCHED)
    # "Interdisciplinary Centers" is a heading, and "Find Out More" starts the menu.
    assert [a["department"] for a in faculty] == [
        "Biological Engineering", "Chemistry", "Physics", "Archaeological Sciences",
        "Design and Innovation", "Safety", "Sustainable Development"]
    for a in faculty:
        assert a["title"] == f"Faculty — {a['department']}"
        assert a["info_url"] == "https://iitgn.ac.in/careers/faculty"
        assert a["apply_url"] == "https://iitgn.ac.in/careers/apply"
        assert a["closing_date_status"] == "not_found"  # the page was read
        assert "rolling" not in a["raw_text_excerpt"].lower()
        assert a["raw_text_excerpt"].startswith("Disciplines Biological Engineering |")
    assert (pop["title"], pop["original_url"], pop["department"]) == (
        "Professor of Practice", "https://iitgn.ac.in/careers/pop", None)
    assert pop["closing_date_status"] == "not_examined"  # only its link was seen


def test_iit_gandhinagar_invents_no_departments():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_gandhinagar

    text = "Candidates should write to us with a curriculum vitae."
    (ad,) = iit_gandhinagar.parse(f"<p>{text}</p>", "https://iitgn.ac.in/careers/pop", FETCHED)
    assert (ad["title"], ad["department"], ad["raw_text_excerpt"]) == ("Professor of Practice", None, text)
    assert ad["closing_date_status"] == "not_found"
    assert iit_gandhinagar.parse("<p>Professor of Practice</p>", "https://iitgn.ac.in/careers", FETCHED) == []


def test_iit_gandhinagar_non_pop_page_falls_back_to_generic():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import generic, iit_gandhinagar

    url = "https://iitgn.ac.in/careers/faculty"
    html = '<a href="/advt.pdf">Faculty Recruitment Advertisement</a>'
    assert iit_gandhinagar.parse(html, url, FETCHED) == generic.parse(html, url, FETCHED, None)


# --------------------------------------------------------------------------- #
# iit_hyderabad parser (mixed faculty/rolling-project postings)               #
# --------------------------------------------------------------------------- #


def test_get_parser_resolves_iit_hyderabad():
    from commoner_probe.academia.parsers import UNMIGRATED_PARSERS, get_parser, iit_hyderabad

    assert get_parser("iit_hyderabad") is iit_hyderabad.parse
    assert "iit_hyderabad" not in UNMIGRATED_PARSERS


def test_iit_hyderabad_extracts_department_and_post_type():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_hyderabad

    url = "https://www.iith.ac.in/careers/"
    html = (
        '<p><a href="/rec/ap-cse.pdf">'
        "Professor positions in Computer Science and Engineering</a></p>"
    )
    ads = iit_hyderabad.parse(html, url, FETCHED)
    assert len(ads) == 1
    ad = ads[0]
    assert ad["post_type"] == "Faculty"
    assert ad["department"] == "Computer Science and Engineering"
    assert ad["apply_url"] == "https://www.iith.ac.in/rec/ap-cse.pdf"
    assert ad["parse_confidence"] == 0.55
    assert ad["info_url"] == url


def test_iit_hyderabad_labels_result_notifications_rather_than_dropping_them():
    """It dropped these with a private regex until 2026-08-24.

    A silent skip is the defect. A pattern that wrongly matches a real
    advertisement removes it from the corpus and nothing says a record went
    missing. The label is visible, and the consumer filters on it.
    """
    from commoner_probe.academia.parsers import iit_hyderabad

    url = "https://www.iith.ac.in/careers/"
    html = (
        '<p><a href="/notice.pdf">'
        "Notification of Results — Assistant Professor Recruitment</a></p>"
    )
    ads = iit_hyderabad.parse(html, url, FETCHED)
    assert len(ads) == 1
    assert ads[0]["document_class"] == "results_notice"


def test_iit_hyderabad_labels_a_results_notice_with_inflected_wording():
    """The live wording puts words between "of" and "results", and inflects
    "Provisionally". A naive exact-phrase match let this through as a fake job
    posting. Title captured live. It is now labelled rather than dropped.
    """
    from commoner_probe.academia.parsers import iit_hyderabad

    url = "https://www.iith.ac.in/careers/"
    html = (
        '<p><a href="/notice2.pdf">'
        "IITH/HR/Faculty Rectt (R)/1/2025-26 dated 10-10-2025 -  Notification of "
        "faculty recruitment results - List of Provisionally Selected Candidates."
        "</a></p>"
    )
    ads = iit_hyderabad.parse(html, url, FETCHED)
    assert len(ads) == 1
    assert ads[0]["document_class"] == "results_notice"


def test_iit_hyderabad_non_pdf_link_has_no_apply_url():
    from commoner_probe.academia.parsers import iit_hyderabad

    url = "https://www.iith.ac.in/careers/"
    html = (
        '<p><a href="/rec/ap-cse.php">'
        "Professor positions in Computer Science and Engineering</a></p>"
    )
    ads = iit_hyderabad.parse(html, url, FETCHED)
    assert len(ads) == 1
    assert ads[0]["apply_url"] is None
    assert ads[0]["info_url"] == url


# --------------------------------------------------------------------------- #
# jnu parser (column-band PDF table)                                          #
# --------------------------------------------------------------------------- #


def _jnu_row(num: int, school: str, cadre: str, cat: str, quals: str) -> str:
    """Place fields at JNU's fixed column bands (school col 6, cadre 36, cat 51, quals 66)."""
    cells = [(f"{num}.", 0), (school, 6), (cadre, 36), (cat, 51), (quals, 66)]
    width = max(col + len(s) for s, col in cells)
    line = [" "] * width
    for s, col in cells:
        line[col:col + len(s)] = list(s)
    return "".join(line)


def test_get_parser_resolves_jnu():
    from commoner_probe.academia.parsers import UNMIGRATED_PARSERS, get_parser, jnu

    assert get_parser("jnu") is jnu.parse
    assert "jnu" not in UNMIGRATED_PARSERS  # ported referenced parser


def test_jnu_parse_posts_from_text():
    from commoner_probe.academia.parsers import jnu

    text = "\n".join([
        "JAWAHARLAL NEHRU UNIVERSITY",
        "Advertisement RC/75/2026",
        "Post   School/Centre   Cadre   Category   Qualifications",
        "", "", "", "",  # gap so the header is outside post 1's column windows
        _jnu_row(1, "School of Arts &", "Professor", "UR", "Ph.D. in History required"),
        _jnu_row(2, "Centre for Studies (CCS)", "Professor", "SC", "Politics; publications expected"),
        "",
    ])
    posts = jnu._parse_posts_from_text(
        text, "https://www.jnu.ac.in/adv/JNU_AdvtNo.pdf", "RC/75/2026",
        "https://www.jnu.ac.in/career", FETCHED,
    )
    assert len(posts) == 2
    p1, p2 = posts
    assert p1["department"] == "School of Arts &"
    assert p1["category_breakdown"] == {"UR": 1}
    assert p1["ad_number"] == "RC/75/2026"
    assert p1["post_type"] == "Faculty"
    assert p1["contract_status"] == "Regular"
    assert p1["number_of_posts"] == 1
    assert p1["pdf_parsed"] is True
    assert p2["department"] == "Centre for Studies (CCS)"
    assert p2["category_breakdown"] == {"SC": 1}
    assert p2["unit_eligibility"] and "publications" in p2["unit_eligibility"]


def test_jnu_listing_fallback_without_fetcher():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import jnu

    html = (
        '<p>Faculty recruitment RC/75/2026 — '
        '<a href="/adv/JNU_AdvtNo_RC_75_2026.pdf">advertisement (PDF)</a></p>'
        '<p><a href="/adv/JNU_shortlist.pdf">Shortlist of candidates</a></p>'
    )
    # No Fetcher (--no-download): no PDF table parse; one listing-level record for
    # the initial notice, and the shortlist (update hint) is skipped.
    ads = jnu.parse(html, "https://www.jnu.ac.in/career", FETCHED, None)
    assert len(ads) == 1
    assert ads[0]["pdf_parsed"] is False
    assert ads[0]["post_type"] == "Faculty"
    assert ads[0]["original_url"].endswith("JNU_AdvtNo_RC_75_2026.pdf")


# --- the extraction chain is the shared one -------------------------------
#
# This module carried a second pdftotext -> pdfminer chain. It drifted: the
# shared one grew an OCR rung and learned to tell a missing toolchain from a
# wordless PDF, and this copy did not.


def test_academia_extraction_routes_through_the_shared_chain(monkeypatch, tmp_path):
    from commoner_probe.academia import pdf_text

    seen = []
    monkeypatch.setattr(
        pdf_text, "extract_pdf_text",
        lambda path, *, layout=True: seen.append(layout) or "Advertisement\fPage 1 of 2\ntext",
    )
    pdf = tmp_path / "ad.pdf"

    out = pdf_text.extract_text(pdf)
    assert "Advertisement" in out and "text" in out
    assert "\f" not in out and "Page 1 of 2" not in out, "pagination noise must still be stripped"
    assert pdf_text.extract_text_flow(pdf) is not None
    assert seen == [True, False], "layout must be on for tables, off for annexures"


def test_academia_extraction_returns_none_when_nothing_can_read_it(monkeypatch, tmp_path):
    """These parsers degrade to an excerpt-less record; the shared chain raises."""
    from commoner_probe.academia import pdf_text
    from commoner_probe.textparse import PdfTextUnavailable

    def _no_backend(path, *, layout=True):
        raise PdfTextUnavailable("no PDF text backend available")

    monkeypatch.setattr(pdf_text, "extract_pdf_text", _no_backend)
    assert pdf_text.extract_text(tmp_path / "ad.pdf") is None

    monkeypatch.setattr(pdf_text, "extract_pdf_text", lambda path, *, layout=True: "   ")
    assert pdf_text.extract_text(tmp_path / "ad.pdf") is None


def _amu_payload(*rows):
    return json.dumps({"success": True, "data": {"data": {"current_page": 1, "data": list(rows)}}})


def test_amu_reads_the_json_job_list():
    """Shape of api.amu.ac.in/api/v1/getjobs, seen 2026-11-03."""
    from commoner_probe.academia.parsers import get_parser

    payload = _amu_payload(
        {"id": 2604, "title": "Local Advertisement No. FM/42/2026, Dated 30.10.2026",
         "file": "/file/8003/jobs/1793440897.pdf", "approval_status": "Approved",
         "created_at": "2026-10-31T10:01:37.000000Z", "deleted_at": None},
        {"id": 2590, "title": "Shortlisted Candidates for the post of MTS (Unskilled)",
         "file": "/file/8003/jobs/1.pdf", "approval_status": "Approved",
         "created_at": "2026-09-19T10:00:00.000000Z", "deleted_at": None},
        {"id": 1, "title": "Withdrawn entry", "file": "/file/1/jobs/2.pdf",
         "approval_status": "Approved", "created_at": "2026-09-01T00:00:00Z",
         "deleted_at": "2026-09-02T00:00:00Z"},
        {"id": 2, "title": "Pending entry", "file": "/file/1/jobs/3.pdf",
         "approval_status": "Pending", "created_at": "2026-09-01T00:00:00Z", "deleted_at": None},
    )
    ads = get_parser("amu")(payload, "https://api.amu.ac.in/api/v1/getjobs?lang=en", "2026-11-03")

    assert [a["title"] for a in ads] == [
        "Local Advertisement No. FM/42/2026, Dated 30.10.2026",
        "Shortlisted Candidates for the post of MTS (Unskilled)",
    ]
    # The bare /file/ path redirects to the host root. Only /storage serves.
    assert ads[0]["original_url"] == "https://api.amu.ac.in/storage/file/8003/jobs/1793440897.pdf"
    assert ads[0]["publication_date"] == "2026-10-31"
    assert ads[0]["document_class"] == "advertisement"
    assert ads[1]["document_class"] == "results_notice"


def test_amu_returns_nothing_for_a_non_json_body():
    from commoner_probe.academia.parsers import get_parser

    assert get_parser("amu")("<html>maintenance</html>", "https://api.amu.ac.in/", "2026-11-03") == []


# --------------------------------------------------------------------------- #
# closing_date_status on advertisements that a listing page carries whole      #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("wording, closing, status", [
    ("Application for the faculty position is accepted throughout the year.", None, "rolling"),
    ("Interested candidates may apply.", None, "not_found"),
    ("The deadline is January 15, 2027.", "2027-01-15", "read"),
])
def test_iit_kanpur_records_what_its_page_says_about_the_date(wording, closing, status):
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_kanpur

    ads = iit_kanpur.parse(f"<p>{wording}</p><p>Physics: optics. Chemistry: catalysis.</p>",
                           "https://iitk.ac.in/dofa", FETCHED)
    assert len(ads) == 2
    assert {(a["closing_date"], a["closing_date_status"]) for a in ads} == {(closing, status)}


def test_the_iim_stub_says_that_its_page_was_read():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iim_recruit

    def status(text):
        return iim_recruit.parse(f"<p>{text}</p>", "https://iim.example/faculty", FETCHED)[0][
            "closing_date_status"]
    assert status("Faculty at our institute") == "not_found"
    assert status("Applications are accepted throughout the year") == "rolling"


def test_a_private_university_link_is_not_a_page_that_was_read():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import private_university as pu

    assert pu._make_ad("Faculty", "https://x.example", FETCHED, "text")["closing_date_status"] == "not_found"
    assert pu._make_ad("Faculty", "https://x.example", FETCHED, "text", read=False)[
        "closing_date_status"] == "not_examined"


def test_iit_gandhinagar_takes_links_and_dates_from_the_faculty_block_only():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_gandhinagar

    staff = ('<div><h3>Staff</h3><p>Last date: 15 January 2027</p><a href="/staff">Find out more</a>'
             '<a href="/staffapply">Apply now</a></div>')
    for page in (staff + f"<div>{GANDHINAGAR}</div>", f"<div>{GANDHINAGAR}</div>" + staff):
        ads = [a for a in iit_gandhinagar.parse(page, "https://iitgn.ac.in/careers", FETCHED) if a["department"]]
        assert {(a["apply_url"], a["info_url"], a["closing_date"]) for a in ads} == {
            ("https://iitgn.ac.in/careers/apply", "https://iitgn.ac.in/careers/faculty", None)}


def test_iit_kanpur_gives_a_unit_its_own_closing_date():
    pytest.importorskip("bs4")
    from commoner_probe.academia.parsers import iit_kanpur

    html = "".join(f'<div><button class="accordeon">{name}</button><div class="acc_panel">{body}</div></div>'
                   for name, body in (("Chemistry", "Last date: 15 January 2027"), ("Physics", "Optics")))
    dates = lambda page: [a["closing_date"] for a in iit_kanpur.parse(page, "https://iitk.ac.in/dofa", FETCHED)]  # noqa: E731
    assert dates(html) == ["2027-01-15", None]
    assert dates(html + "<p>Last date: 20 February 2027</p>") == ["2027-01-15", "2027-02-20"]
