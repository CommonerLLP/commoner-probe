# SPDX-License-Identifier: MIT
"""Bihar ICDS "Aangan" centre profile: enrolment and inspection records.

`ViewAWCProfile.aspx` shows one Anganwadi centre at a time, behind the cascade
financial year → district → project → sector → centre. The page holds four
GridViews:

- `gvDtl`: the centre's basic record (type, active, verified, Sevika mobile).
- `GVDPO`, `GVCDPO`, `GVLS`: inspections by the District Programme Officer, the
  Child Development Project Officer and the Lady Supervisor. Each row records
  whether the centre was open, whether food was cooked, the number of children
  enrolled, the number present at the inspection, a service rating, a remark,
  three timestamps, and the inspector's GPS position.

Checked live on 2026-11-25 (Araria, first sector, eight centres, two years):

1. **Dates are day-first.** The page printed `15/03/2018`. Timestamps are still
   returned exactly as printed, so a caller parses them knowingly.
2. **The financial-year filter filters.** The same centres showed their March
   2018 inspection under 2017-18 and their March 2019 one under 2018-19. Seven
   of eight differed; the eighth had no inspection in either year. Each
   inspector table showed at most one row per centre-year in that sample.
3. **Selecting the centre loads the profile.** `Button1` is the popup's Close
   button, not a submit. One centre-year took about 2 seconds.

Control names differ from `MonthWiseStatusReport.aspx` (`ddlDst`, `ddlProj`),
so this page has its own preset.
"""

from __future__ import annotations

import re
import time
import unicodedata
from html.parser import HTMLParser
from typing import Any

from .gridview import pager_links, parse_grid, walk_pages

BIHAR_ICDS_AWC_PROFILE = {
    "report_url": ("https://icdsaangan.bihar.gov.in/AanganMandey/eAccount/"
                   "ViewAWCProfile.aspx"),
    "controls": {
        "fy": "ctl00$MainContent$ddlFY",
        "district": "ctl00$MainContent$ddlDst",
        "project": "ctl00$MainContent$ddlProj",
        "sector": "ctl00$MainContent$ddlSector",
        "awc": "ctl00$MainContent$ddlAWC",
    },
    "levels": ["fy", "district", "project", "sector", "awc"],
}

INSPECTION_TABLES = {
    "dpo": "ctl00_MainContent_GVDPO",
    "cdpo": "ctl00_MainContent_GVCDPO",
    "ls": "ctl00_MainContent_GVLS",
}
DETAIL_TABLE = "ctl00_MainContent_gvDtl"
GVINS_TABLE = "ctl00_MainContent_GVINS"
BACK_BUTTON = "ctl00$MainContent$btnBack"
PHOTO_IMAGE_ID = "ctl00_MainContent_ImagePhotoPath"
ROLE_ORDER = ("ls", "cdpo", "dpo")
_POSTBACK_RE = re.compile(r"__doPostBack\('([^']+)','([^']*)'\)")

# (output key, a fragment the header cell must contain). Columns are read by
# position, and every position is checked against its header first: a layout
# change raises instead of shifting values into the wrong field.
INSPECTION_COLUMNS = (
    ("serial", "क्र"),
    ("awc", "आँगनवाड़ी"),
    ("centre_open", "खुला"),
    ("food_cooked", "भोजन बना है"),
    ("children_enrolled", "नामांकित"),
    ("morning_snacks_daily", "Morning"),
    ("service_level", "सेवाओं"),
    ("food_per_menu", "मेनू"),
    ("children_present", "उपस्थित"),
    ("remark", "अभियुक्ति"),
    ("inspected_at_mobile", "Mobile"),
    ("inspected_at_gps", "GPS"),
    ("uploaded_at", "अपलोड"),
    ("lat_lon", "अक्षांश"),
)
DETAIL_COLUMNS = (
    ("serial", "क्र"),
    ("awc", "आँगनवाड़ी"),
    ("awc_type", "प्रकार"),
    ("active", "सक्रिय"),
    ("verified", "सत्यापित"),
    ("sevika_mobile", "मोबाइल"),
)


_TABLE_TAG = re.compile(r"<(/?)table\b[^>]*>", re.I)


def _table(page: str, table_id: str) -> str | None:
    """The whole table, with any nested table removed.

    Photo cells hold a table of their own. A lazy `.*?</table>` stopped at the
    inner close and returned a truncated grid with no complete data row.
    """
    start = re.search(r'<table[^>]*id="%s"' % re.escape(table_id), page)
    if not start:
        return None
    pieces, depth, pos = [], 0, start.start()
    for tag in _TABLE_TAG.finditer(page, start.start()):
        closing = bool(tag.group(1))
        if depth <= 1:
            pieces.append(page[pos:tag.start()])
        if depth == 0 and not closing:
            pieces.append(tag.group(0))
        depth += -1 if closing else 1
        if depth == 0:
            pieces.append(tag.group(0))
            return "".join(pieces)
        pos = tag.end()
    return None


def _rows(page: str, table_id: str, columns: tuple) -> list[dict]:
    seg = _table(page, table_id)
    if seg is None:
        raise LookupError(f"table {table_id} not on the page")
    header, data = parse_grid(seg, header_startswith="क्र")
    for i, (key, fragment) in enumerate(columns):
        # The page and this source spell "ड़" with different code points.
        if i >= len(header) or _nfc(fragment) not in _nfc(header[i]):
            raise LookupError(
                f"{table_id} column {i} should contain {fragment!r} for {key}; "
                f"header is {header!r}")
    return [{key: row[i] for i, (key, _) in enumerate(columns)} for row in data]


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _int_or_none(text: str) -> int | None:
    return int(text) if text.strip().isdigit() else None


def _normalize_inspection_row(row: dict[str, Any], inspector: str) -> dict[str, Any]:
    out = dict(row)
    out["inspector"] = inspector
    for key in ("children_enrolled", "children_present"):
        out[key] = _int_or_none(str(out.get(key) or ""))
    parts = str(out.pop("lat_lon", "") or "").split()
    try:
        out["lat"], out["lon"] = float(parts[0]), float(parts[1])
    except (IndexError, ValueError):
        out["lat"] = out["lon"] = None
    return out


class _TableControlParser(HTMLParser):
    """Collect links and photo image inputs inside a single table element."""

    def __init__(self, target_table_id: str) -> None:
        super().__init__()
        self.target_table_id = target_table_id
        self.in_target = False
        self.table_depth = 0
        self.links: list[dict[str, str]] = []
        self.photo_inputs = 0
        self._in_a = False
        self._cur_href = ""
        self._cur_id = ""
        self._cur_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        if tag == "table":
            if not self.in_target and ad.get("id") == self.target_table_id:
                self.in_target = True
                self.table_depth = 1
                return
            if self.in_target:
                self.table_depth += 1
                return
        if not self.in_target:
            return
        if tag == "a":
            self._in_a = True
            self._cur_href = ad.get("href", "")
            self._cur_id = ad.get("id", "")
            self._cur_text = []
        elif tag == "input" and ad.get("type") == "image":
            iid = ad.get("id", "").lower()
            if "photo" in iid or "imagebutton" in iid:
                self.photo_inputs += 1

    def handle_data(self, data: str) -> None:
        if self._in_a:
            self._cur_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_a:
            self.links.append({
                "id": self._cur_id,
                "href": self._cur_href,
                "text": "".join(self._cur_text).strip(),
            })
            self._in_a = False
        elif tag == "table" and self.in_target:
            self.table_depth -= 1
            if self.table_depth <= 0:
                self.in_target = False


class _PhotoImgParser(HTMLParser):
    """Extract `src` from `<img id="ctl00_MainContent_ImagePhotoPath">`."""

    def __init__(self, image_id: str = PHOTO_IMAGE_ID) -> None:
        super().__init__()
        self.image_id = image_id
        self.src: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img" or self.src is not None:
            return
        ad = {k: (v or "") for k, v in attrs}
        if ad.get("id") == self.image_id and ad.get("src", "").strip():
            self.src = ad["src"].strip()


def parse_profile(page: str) -> dict:
    """Return `{"detail": [...], "inspections": [...]}` from a profile page.

    Each inspection carries `inspector` (dpo, cdpo or ls), counts as int or
    None, `lat` and `lon` as float or None, and every other field as printed.
    An inspector with no record contributes no rows, which is not the same as
    a failed parse: a missing table raises.
    """
    detail = _rows(page, DETAIL_TABLE, DETAIL_COLUMNS)
    inspections = []
    for inspector, table_id in INSPECTION_TABLES.items():
        for row in _rows(page, table_id, INSPECTION_COLUMNS):
            inspections.append(_normalize_inspection_row(row, inspector))
    return {"detail": detail, "inspections": inspections}


def find_view_more_targets(page: str) -> dict[str, str]:
    """Return `__doPostBack` targets for `lnkViewMore*` links per role."""
    targets: dict[str, str] = {}
    for role, table_id in INSPECTION_TABLES.items():
        if f'id="{table_id}"' not in page and f"id='{table_id}'" not in page:
            continue
        parser = _TableControlParser(table_id)
        parser.feed(page)
        for link in parser.links:
            match = _POSTBACK_RE.search(link["href"])
            if match and "viewmore" in match.group(1).lower():
                targets[role] = match.group(1)
                break
    return targets


def parse_gvins_page(
    page: str,
    inspector: str,
) -> tuple[list[dict[str, Any]], list[tuple[str, str, str]], int]:
    """Parse one `GVINS` page, its `Page$` pager links, and photo button count."""
    if f'id="{GVINS_TABLE}"' not in page and f"id='{GVINS_TABLE}'" not in page:
        return [], [], 0
    raw_rows = _rows(page, GVINS_TABLE, INSPECTION_COLUMNS)
    rows = [_normalize_inspection_row(row, inspector) for row in raw_rows]
    parser = _TableControlParser(GVINS_TABLE)
    parser.feed(page)
    return rows, pager_links(page, GVINS_TABLE), parser.photo_inputs


def parse_photo_path(page: str) -> str | None:
    """Return the image `src` path from a clicked photo postback page, or `None`."""
    parser = _PhotoImgParser()
    parser.feed(page)
    return parser.src


def _row_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("serial") or ""),
        str(row.get("inspected_at_gps") or ""),
        str(row.get("inspected_at_mobile") or ""),
        str(row.get("remark") or ""),
    )


def _paced_postback(
    crawler: Any,
    target: str,
    argument: str = "",
    extra: dict[str, str] | None = None,
    *,
    pacer: Any | None = None,
) -> str:
    if pacer is not None and hasattr(pacer, "wait"):
        pacer.wait()
    t0 = time.monotonic()
    page = crawler.postback(target, argument, extra=extra)
    rtt = time.monotonic() - t0
    if pacer is not None and hasattr(pacer, "observe"):
        pacer.observe(rtt)
    return page


def _ensure_back_to_profile(crawler: Any, *, pacer: Any | None = None) -> None:
    if BACK_BUTTON in crawler.page and not crawler._selects():
        _paced_postback(crawler, "", "", extra={BACK_BUTTON: "<< Back"}, pacer=pacer)


def fetch_gvins_role(
    crawler: Any,
    target: str,
    inspector: str,
    *,
    pacer: Any | None = None,
    max_pages: int = 25,
    back_to_profile: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Open `View More` for one inspector role and walk all `GVINS` pages."""
    first_page = _paced_postback(crawler, target, "", pacer=pacer)
    photo_count = 0
    if f'id="{GVINS_TABLE}"' in first_page or f"id='{GVINS_TABLE}'" in first_page:
        ctrl_parser = _TableControlParser(GVINS_TABLE)
        ctrl_parser.feed(first_page)
        photo_count = ctrl_parser.photo_inputs

    all_rows, walk_meta = walk_pages(
        first_page,
        lambda tgt, arg: _paced_postback(crawler, tgt, arg, pacer=pacer),
        lambda page: parse_gvins_page(page, inspector)[0],
        table_id=GVINS_TABLE,
        row_key=_row_key,
        max_pages=max_pages,
    )
    if back_to_profile:
        _ensure_back_to_profile(crawler, pacer=pacer)
    meta = {**walk_meta, "photo_buttons_p1": photo_count}
    return all_rows, meta


def fetch_all_gvins(
    crawler: Any,
    *,
    roles: tuple[str, ...] = ROLE_ORDER,
    pacer: Any | None = None,
    max_pages: int = 25,
) -> dict[str, Any]:
    """Collect full `GVINS` history across inspector roles from a loaded profile."""
    parsed = parse_profile(crawler.page)
    summary_inspections = list(parsed["inspections"])
    view_more = find_view_more_targets(crawler.page)

    inspections: list[dict[str, Any]] = []
    gvins_meta: dict[str, Any] = {}
    for role in roles:
        target = view_more.get(role)
        if not target:
            role_summary = [r for r in summary_inspections if r.get("inspector") == role]
            if role_summary:
                inspections.extend(role_summary)
                gvins_meta[role] = {
                    "pages": 0,
                    "rows": len(role_summary),
                    "complete": True,
                    "source": "summary",
                }
            continue
        rows, meta = fetch_gvins_role(
            crawler,
            target,
            role,
            pacer=pacer,
            max_pages=max_pages,
            back_to_profile=True,
        )
        inspections.extend(rows)
        gvins_meta[role] = meta

    _ensure_back_to_profile(crawler, pacer=pacer)
    return {
        "detail": parsed["detail"],
        "summary_inspections": summary_inspections,
        "inspections": inspections,
        "gvins_meta": gvins_meta,
    }
