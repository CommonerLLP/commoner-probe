from pathlib import Path

import pytest

from commoner_probe import aspnet_cascade as ac
from commoner_probe.aangan_profile import (
    BIHAR_ICDS_AWC_PROFILE,
    GVINS_TABLE,
    _int_or_none,
    fetch_all_gvins,
    fetch_gvins_role,
    find_view_more_targets,
    parse_gvins_page,
    parse_photo_path,
    parse_profile,
)

FIXTURE = Path(__file__).parent / "fixtures" / "aangan" / "awc_profile_sample.html"


@pytest.fixture
def page():
    return FIXTURE.read_text(encoding="utf-8")


def test_parses_the_detail_row(page):
    detail = parse_profile(page)["detail"]
    assert len(detail) == 1
    assert detail[0]["awc_type"] == "AWC"
    assert detail[0]["active"] == "Yes"
    assert detail[0]["sevika_mobile"] == "9000000000"


def test_parses_each_inspection_with_counts_and_position(page):
    rows = parse_profile(page)["inspections"]
    assert [r["inspector"] for r in rows] == ["cdpo", "ls"]
    cdpo, ls = rows
    assert (cdpo["children_enrolled"], cdpo["children_present"]) == (40, 21)
    assert (ls["children_enrolled"], ls["children_present"]) == (40, 37)
    assert cdpo["centre_open"] == "Yes" and cdpo["food_cooked"] == "Yes"
    assert (cdpo["lat"], cdpo["lon"]) == (25.0000001, 85.0000001)


def test_timestamps_stay_as_printed(page):
    """Day-first and month-first both parse; the parser must not choose."""
    cdpo = parse_profile(page)["inspections"][0]
    assert cdpo["inspected_at_mobile"] == "07/10/2024 12:34 PM"


def test_an_inspector_with_no_record_gives_no_rows(page):
    assert not [r for r in parse_profile(page)["inspections"] if r["inspector"] == "dpo"]


def test_a_missing_table_raises_rather_than_returning_nothing(page):
    with pytest.raises(LookupError):
        parse_profile(page.replace("ctl00_MainContent_GVLS", "renamed"))


def test_a_moved_column_raises_rather_than_shifting_values(page):
    broken = page.replace("नामांकित", "XXXX")
    with pytest.raises(LookupError, match="children_enrolled"):
        parse_profile(broken)


def test_preset_uses_this_pages_control_names():
    assert BIHAR_ICDS_AWC_PROFILE["controls"]["district"].endswith("ddlDst")
    assert BIHAR_ICDS_AWC_PROFILE["levels"][0] == "fy"


def test_a_nested_photo_table_neither_truncates_nor_adds_cells():
    from commoner_probe.aangan_profile import _table
    page = ('<table id="T"><tr><th>a</th><th>b</th></tr>'
            '<tr><td>1</td><td><table><tr><td>photo</td></tr></table></td></tr>'
            '<tr><td>2</td><td>x</td></tr></table><p>after</p>')
    seg = _table(page, "T")
    assert seg.count("<tr") == 3 and "photo" not in seg and "after" not in seg
    assert seg.endswith("</table>")


def _gvins_row_html(serial: str, gps_ts: str, remark: str, enrolled: str = "40", present: str = "30") -> str:
    return (
        "<tr>"
        f"<td>{serial}</td>"
        "<td>Sample Centre 10200000001</td>"
        "<td>Yes</td><td>Yes</td>"
        f"<td>{enrolled}</td>"
        "<td>Yes</td><td>Good</td><td>Yes</td>"
        f"<td>{present}</td>"
        f"<td>{remark}</td>"
        f"<td>{gps_ts}</td><td>{gps_ts}</td><td>{gps_ts}</td>"
        "<td>25.0000001 85.0000001</td>"
        '<td><table><tr><td><input type="image" id="lnkLocation_Photo1" /></td>'
        '<td><input type="image" id="ImageButton1" /></td></tr></table></td>'
        '<td><input type="image" id="imgBtn" /></td>'
        "</tr>"
    )


def _gvins_page_html(rows_html: str, pager_links: list[tuple[str, str]] | None = None) -> str:
    header = (
        "<tr>"
        "<th>क्र.</th><th>आँगनवाड़ी</th><th>खुला</th><th>भोजन बना है</th>"
        "<th>नामांकित</th><th>Morning</th><th>सेवाओं</th><th>मेनू</th>"
        "<th>उपस्थित</th><th>अभियुक्ति</th><th>Mobile</th><th>GPS</th>"
        "<th>अपलोड</th><th>अक्षांश</th><th>Photo</th><th>Map</th>"
        "</tr>"
    )
    pager_html = ""
    if pager_links:
        cells = "".join(
            f'<td><a href="javascript:__doPostBack(\'ctl00$MainContent$GVINS\',\'{arg}\')">{txt}</a></td>'
            for txt, arg in pager_links
        )
        pager_html = f'<tr><td colspan="16"><table><tr>{cells}</tr></table></td></tr>'
    return (
        '<input type="hidden" name="__VIEWSTATE" value="vs" />'
        '<input type="hidden" name="__VIEWSTATEGENERATOR" value="gen" />'
        '<input type="hidden" name="__EVENTVALIDATION" value="ev" />'
        '<input type="submit" name="ctl00$MainContent$btnBack" value="<< Back" />'
        f'<table id="{GVINS_TABLE}">{header}{rows_html}{pager_html}</table>'
    )


def test_find_view_more_targets_extracts_role_postbacks(page):
    assert find_view_more_targets(page) == {
        "cdpo": "ctl00$MainContent$GVCDPO$ctl02$lnkViewMoreCDPO",
        "ls": "ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS",
    }
    with_dpo = page.replace(
        'id="ctl00_MainContent_GVDPO" style="width:98%;border-collapse:collapse;">',
        'id="ctl00_MainContent_GVDPO" style="width:98%;border-collapse:collapse;">'
        '<tr><td><a href="javascript:__doPostBack(\'ctl00$MainContent$GVDPO$ctl02$lnkViewMoreDPO\',\'\')">View More</a></td></tr>',
        1,
    )
    assert find_view_more_targets(with_dpo) == {
        "dpo": "ctl00$MainContent$GVDPO$ctl02$lnkViewMoreDPO",
        "cdpo": "ctl00$MainContent$GVCDPO$ctl02$lnkViewMoreCDPO",
        "ls": "ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS",
    }


def test_parse_gvins_page_handles_nested_tables_pager_and_photo_buttons():
    html = _gvins_page_html(
        _gvins_row_html("1.", "01/05/2025 10:00 AM", "Visit one"),
        pager_links=[("2", "Page$2"), ("...", "Page$11")],
    )
    rows, pager, photo_count = parse_gvins_page(html, "ls")
    assert len(rows) == 1
    assert rows[0]["inspector"] == "ls"
    assert rows[0]["children_enrolled"] == 40
    assert rows[0]["children_present"] == 30
    assert (rows[0]["lat"], rows[0]["lon"]) == (25.0000001, 85.0000001)
    assert pager == [
        ("2", "ctl00$MainContent$GVINS", "Page$2"),
        ("...", "ctl00$MainContent$GVINS", "Page$11"),
    ]
    assert photo_count == 2
    with pytest.raises(LookupError):
        parse_gvins_page("<html></html>", "ls")
    empty_grid = _gvins_page_html("<tr><td colspan='16'>No records</td></tr>")
    assert parse_gvins_page(empty_grid, "ls") == ([], [], 0)


def test_parse_photo_path_extracts_src_and_returns_none_when_absent():
    html = (
        '<div id="wrap">'
        '<img alt="x" src="../AANGAN/Uploads/AWCInspectionImages/221/1022116/1590/CH_0000001.jpeg" '
        'id="ctl00_MainContent_ImagePhotoPath" />'
        "</div>"
    )
    assert parse_photo_path(html) == (
        "../AANGAN/Uploads/AWCInspectionImages/221/1022116/1590/CH_0000001.jpeg"
    )
    assert parse_photo_path("<div><img id='other' src='x.png' /></div>") is None


class _FakeGvinsResponse:
    def __init__(self, body: str, status: int = 200):
        self.content = body.encode("utf-8")
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeGvinsPortal:
    def __init__(self, profile_html: str, pages_by_event: dict[tuple[str, str], str]):
        self.profile_html = profile_html
        self.pages_by_event = pages_by_event
        self.posts: list[dict] = []

    def get(self, url, **kw):
        return _FakeGvinsResponse(self.profile_html)

    def post(self, url, data=None, **kw):
        data = data or {}
        self.posts.append(data)
        if "ctl00$MainContent$btnBack" in data:
            return _FakeGvinsResponse(self.profile_html)
        key = (data.get("__EVENTTARGET", ""), data.get("__EVENTARGUMENT", ""))
        return _FakeGvinsResponse(self.pages_by_event[key])


def _profile_with_view_more(page: str) -> str:
    return page + '<select name="ctl00$MainContent$ddlAWC"><option value="1">C1</option></select>'


def test_fetch_all_gvins_walks_pages_ellipsis_and_restores_profile(page):
    profile_html = _profile_with_view_more(page)
    pages = {
        ("ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS", ""): _gvins_page_html(
            _gvins_row_html("1.", "01/05/2025 10:00 AM", "LS1"),
            pager_links=[("2", "Page$2"), ("...", "Page$11")],
        ),
        ("ctl00$MainContent$GVINS", "Page$2"): _gvins_page_html(
            _gvins_row_html("2.", "02/05/2025 10:00 AM", "LS2"),
            pager_links=[("...", "Page$11")],
        ),
        ("ctl00$MainContent$GVINS", "Page$11"): _gvins_page_html(
            _gvins_row_html("11.", "11/05/2025 10:00 AM", "LS11"),
            pager_links=[],
        ),
        ("ctl00$MainContent$GVCDPO$ctl02$lnkViewMoreCDPO", ""): _gvins_page_html(
            _gvins_row_html("1.", "03/05/2025 11:00 AM", "CDPO1"),
            pager_links=[],
        ),
    }
    portal = _FakeGvinsPortal(profile_html, pages)
    crawler = ac.CascadeCrawler("https://portal.example/ViewAWCProfile.aspx", BIHAR_ICDS_AWC_PROFILE["controls"], session=portal)
    seen_waits = []

    class _StubPacer:
        def wait(self):
            seen_waits.append("w")

        def observe(self, rtt):
            seen_waits.append(rtt)

    result = fetch_all_gvins(crawler, pacer=_StubPacer())
    assert [r["remark"] for r in result["inspections"]] == ["LS1", "LS2", "LS11", "CDPO1"]
    assert result["gvins_meta"]["ls"] == {"pages": 3, "rows": 3, "complete": True, "photo_buttons_p1": 2}
    assert result["gvins_meta"]["cdpo"] == {"pages": 1, "rows": 1, "complete": True, "photo_buttons_p1": 2}
    assert "dpo" not in result["gvins_meta"]
    assert any("ctl00$MainContent$btnBack" in p for p in portal.posts)
    assert crawler._selects()  # profile dropdowns restored
    assert len([x for x in seen_waits if x == "w"]) == 6


def test_fetch_gvins_role_guards_repeat_pages_and_max_pages(page):
    profile_html = _profile_with_view_more(page)
    dup_row = _gvins_row_html("1.", "01/05/2025 10:00 AM", "SAME")
    pages = {
        ("ctl00$GVLS$lnkViewMoreLS", ""): _gvins_page_html(
            dup_row,
            pager_links=[("2", "Page$2")],
        ),
        ("ctl00$MainContent$GVINS", "Page$2"): _gvins_page_html(
            dup_row,
            pager_links=[("3", "Page$3")],
        ),
    }
    crawler = ac.CascadeCrawler("https://portal.example/ViewAWCProfile.aspx", BIHAR_ICDS_AWC_PROFILE["controls"], session=_FakeGvinsPortal(profile_html, pages))
    rows, meta = fetch_gvins_role(crawler, "ctl00$GVLS$lnkViewMoreLS", "ls")
    assert len(rows) == 1
    assert meta["complete"] is False

    pages_cap = {
        ("ctl00$GVLS$lnkViewMoreLS", ""): _gvins_page_html(
            _gvins_row_html("1.", "01/05/2025 10:00 AM", "R1"),
            pager_links=[("2", "Page$2"), ("3", "Page$3")],
        ),
        ("ctl00$MainContent$GVINS", "Page$2"): _gvins_page_html(
            _gvins_row_html("2.", "02/05/2025 10:00 AM", "R2"),
            pager_links=[("3", "Page$3")],
        ),
    }
    crawler2 = ac.CascadeCrawler("https://portal.example/ViewAWCProfile.aspx", BIHAR_ICDS_AWC_PROFILE["controls"], session=_FakeGvinsPortal(profile_html, pages_cap))
    rows2, meta2 = fetch_gvins_role(crawler2, "ctl00$GVLS$lnkViewMoreLS", "ls", max_pages=2)
    assert len(rows2) == 2
    assert meta2 == {"pages": 2, "rows": 2, "complete": False, "photo_buttons_p1": 2}


def test_fetch_gvins_role_raises_when_gvins_table_is_missing(page):
    profile_html = _profile_with_view_more(page)
    expired_p1 = {
        ("ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS", ""): "<html><body>Session expired</body></html>",
    }
    crawler = ac.CascadeCrawler(
        "https://portal.example/ViewAWCProfile.aspx",
        BIHAR_ICDS_AWC_PROFILE["controls"],
        session=_FakeGvinsPortal(profile_html, expired_p1),
    )
    with pytest.raises(LookupError):
        fetch_gvins_role(crawler, "ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS", "ls")

    expired_p2 = {
        ("ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS", ""): _gvins_page_html(
            _gvins_row_html("1.", "01/05/2025 10:00 AM", "R1"),
            pager_links=[("2", "Page$2")],
        ),
        ("ctl00$MainContent$GVINS", "Page$2"): "<html><body>Session expired</body></html>",
    }
    crawler2 = ac.CascadeCrawler(
        "https://portal.example/ViewAWCProfile.aspx",
        BIHAR_ICDS_AWC_PROFILE["controls"],
        session=_FakeGvinsPortal(profile_html, expired_p2),
    )
    with pytest.raises(LookupError):
        fetch_gvins_role(crawler2, "ctl00$MainContent$GVLS$ctl02$lnkViewMoreLS", "ls")


@pytest.mark.parametrize("text, expected", [
    ("18", 18),
    (" 7 ", 7),
    ("१८", 18),
    ("", None),
    ("  ", None),
    ("¹8", None),
    ("²3", None),
    ("n/a", None),
])
def test_count_cells_reject_digits_that_int_cannot_read(text, expected):
    # The portal printed '¹8' for a children count. str.isdigit() accepts the
    # superscript and int() raises on it. The cell is unreadable, not 18.
    assert _int_or_none(text) == expected
