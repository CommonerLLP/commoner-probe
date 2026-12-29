# SPDX-License-Identifier: MIT
"""What a ministry publishes outside Parliament, one row for each series.

The question this answers is "did the ministry already publish this figure, for this
level and this period?". Each row names a metric in the source's own words, the levels
it is cut by (national, state, district, project), and the periods it covers.

The Ministry of Women and Child Development is the pilot. Its ``/home-dashboard``
page links one dashboard for each scheme, and the tables and number cards there are
read as they stand. Reports and budget papers come from its document lists. Portals
that need a login, a script or permission get one row that says so, because nothing
here can tell what they publish.

A figure on a card has no period of its own. The date on the front page's tile for
that dashboard is given as ``updated``, and it is the ministry's claim.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from .base import safe_filename_segment
from .http_client import _uncached, challenge_reason, get_capped, make_session, refuse_web_page
from .wayback import iter_captures, latest_capture


@dataclass(frozen=True)
class Ministry:
    code: str
    name: str
    #: The page whose links are the dashboards.
    hub: str
    #: Pages that list documents. Their archives and later pages are followed.
    document_lists: tuple[str, ...]
    #: ``(name, address)`` of sites that this module cannot read a series from.
    portals: tuple[tuple[str, str], ...]


MINISTRIES = {"wcd": Ministry(
    code="wcd",
    name="Ministry of Women and Child Development",
    hub="https://wcd.gov.in/home-dashboard",
    document_lists=("https://wcd.gov.in/documents/report", "https://wcd.gov.in/documents/monthly-report",
                    "https://wcd.gov.in/documents/evaluation-report",
                    "https://wcd.gov.in/documents/miscellaneous-report",
                    "https://wcd.gov.in/documents/budget", "https://wcd.gov.in/documents/publications"),
    portals=(("Poshan Tracker", "https://www.poshantracker.in/statistics"),
             ("Mission Shakti", "https://missionshakti.wcd.gov.in/"),
             ("Mission Vatsalya", "https://missionvatsalya.wcd.gov.in/"),
             ("Pradhan Mantri Matru Vandana Yojana", "https://pmmvy.wcd.gov.in/"),
             ("SHe-Box", "https://shebox.wcd.gov.in/"),
             ("Central Adoption Resource Authority", "https://cara.wcd.gov.in/"),
             ("data.gov.in", "https://www.data.gov.in/ministrydepartment/"
                             "Ministry%20of%20Women%20and%20Child%20Development")),
)}

#: The widest table a browser lays out, and the most pages of one document list.
MAX_COLUMNS = 1000
MAX_LIST_PAGES = 50

_DATE = r"\d{1,2}\.\d{1,2}\.\d{2,4}"
_FISCAL = r"(?:19|20)\d{2}\s*-\s*(?:(?:19|20)\d{2}|\d{2})\b"
_PERIOD_RE = re.compile(
    rf"(?:{_DATE}\s*to\s*{_DATE}|(?:(?:till|up ?to|as on|w\.e\.f\.?)\s*{_DATE})|(?:year of |during )?{_FISCAL})",
    re.IGNORECASE)
_NUMBER_RE = re.compile(r"[-₹\s]*[\d,]*\.?\d+\s*(?:%|cr\.?|crores?|lakhs?)?", re.IGNORECASE)
_UNIT_RE = re.compile(r"[(\[]([^)\]]*(?:rupees|rs\.?|lakh|crore|%|per cent)[^)\]]*)[)\]]", re.IGNORECASE)
_TOTAL_RE = re.compile(r"(?:all )?india|(?:grand )?total", re.IGNORECASE)
_LEVELS = (("district", re.compile(r"district name|name of (?:the )?district|^districts?$", re.IGNORECASE)),
           ("state", re.compile(r"\bstates?\b", re.IGNORECASE)),
           ("project", re.compile(r"project name", re.IGNORECASE)))
_SERIAL_RE = re.compile(r"(?:sl|sr|s)\b\.?\s*no\b\.?|#", re.IGNORECASE)


def _text(value: str) -> str:
    return " ".join(unescape(value).split())


def _is_number(value: str) -> bool:
    return bool(_NUMBER_RE.fullmatch(value)) and not re.fullmatch(_FISCAL, value)


class _Page(HTMLParser):
    """Collects the tables and the number cards between the title and the footer."""

    _SKIP = frozenset({"script", "style", "select", "header", "footer"})
    _HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.tables: list[tuple[str, list[list[tuple[str, int, int]]]]] = []
        self.cards: list[tuple[str, str]] = []
        self._skip: list[str] = []
        self._tag = ""
        self._heading = self._label = self._buffer = ""
        self._rows: list[list[tuple[str, int, int]]] | None = None
        self._cell: tuple[int, int] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip.append(tag)
        elif self._skip:
            return
        elif tag == "table":
            self._end_table()  # a table inside a table that nobody closed
            self._rows = []
        elif self._rows is not None and tag == "tr":
            self._close_cell()
            self._rows.append([])
        elif self._rows is not None and tag in ("td", "th"):
            self._close_cell()
            spans = {k: min(int(v[:6]), MAX_COLUMNS) for k, v in attrs
                     if k in ("colspan", "rowspan") and v and v.isdecimal()}
            self._cell, self._buffer = (spans.get("colspan", 1), spans.get("rowspan", 1)), ""
        elif self._rows is None and tag in self._HEADINGS | {"strong", "b"}:
            self._tag, self._buffer = tag, ""

    def handle_endtag(self, tag: str) -> None:
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
        elif tag == "table":
            self._end_table()
        elif self._rows is not None and tag in ("td", "th", "tr"):
            self._close_cell()
        elif tag == self._tag:
            text, self._tag = _text(self._buffer), ""
            if tag == "h1":
                self.title = self.title or text
            elif tag in self._HEADINGS:
                self._heading, self._label = text, ""
            elif self.title and _is_number(text):
                self.cards.append((": ".join(p for p in (self._heading, self._label) if p), text))
                self._label = ""

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._tag or self._cell:
            self._buffer += data
        elif data.strip():
            self._label = _text(data)

    def _end_table(self) -> None:
        self._close_cell()
        if self._rows:
            self.tables.append((self._heading, [row for row in self._rows if row]))
        self._rows = None

    def _close_cell(self) -> None:
        if self._cell and self._rows:
            self._rows[-1].append((_text(self._buffer), *self._cell))
        self._cell = None


def _grid(rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
    """The table as a rectangle: a cell that spans columns or rows fills each of them."""
    grid: list[dict[int, str]] = [{} for _ in rows]
    for y, row in enumerate(rows):
        x = 0
        for text, colspan, rowspan in row:
            while x in grid[y]:
                x += 1
            for dy in range(min(rowspan, len(rows) - y)):
                for dx in range(min(colspan, MAX_COLUMNS - x)):
                    grid[y + dy][x + dx] = text
            x += colspan
    width = max((max(r, default=-1) + 1 for r in grid), default=0)
    return [[r.get(x, "") for x in range(width)] for r in grid]


def table_series(heading: str, rows: list[list[tuple[str, int, int]]]) -> list[dict[str, Any]]:
    """The series in one table: a metric, its unit, its levels and its periods.

    Columns that differ only in their year are one series with several periods.
    """
    grid = _grid(rows)
    first = next((y for y, row in enumerate(grid) if sum(map(_is_number, row[1:])) > 0), None)
    if not first:
        return []
    head, body = grid[:first], grid[first:]
    context = [row[0] for row in head if len(set(row)) == 1]
    head = [row for row in head if len(set(row)) > 1]
    if not head:
        return []
    levels: set[str] = set()
    metrics: dict[str, dict[str, Any]] = {}
    names: list[tuple[str, str]] = []
    for x in range(len(grid[0])):
        path = " ".join(dict.fromkeys(row[x] for row in head if row[x]))
        cells = [row[x] for row in body if row[x]]
        level = next((name for name, pattern in _LEVELS if pattern.search(path)), None)
        numeric = sum(map(_is_number, cells)) * 2 > len(cells)
        if _SERIAL_RE.match(path) or not path:
            continue
        if not numeric:
            if level:
                levels.add(level)
            if any(_TOTAL_RE.fullmatch(cell) for cell in cells):
                levels.add("national")
            continue
        names.append((path, body[0][0] if len(body) == 1 and not _is_number(body[0][0]) else ""))
    for path, row_label in names:
        periods = [_text(m) for m in _PERIOD_RE.findall(path)]
        metric = re.sub(r"\(\s*\)", "", _text(_PERIOD_RE.sub(" ", path))).strip(" :-,")
        # The columns are only years, so the row or the heading holds the name.
        if not metric:
            corner = "" if _SERIAL_RE.match(head[0][0]) or _PERIOD_RE.search(head[0][0]) else head[0][0]
            metric = _text(f"{corner} {row_label}") or _text(_PERIOD_RE.sub(" ", heading)) or "(unnamed)"
        found = metrics.setdefault(metric, {"metric": metric, "periods": []})
        found["periods"] += [p for p in periods if p not in found["periods"]]
    about = " ".join([*context, heading])
    for series in metrics.values():
        unit = _UNIT_RE.search(series["metric"]) or _UNIT_RE.search(about)
        series["unit"] = _text(unit[1]) if unit else None
        series["periods"] = series["periods"] or [_text(p) for p in _PERIOD_RE.findall(about)]
        series["levels"] = sorted(levels) or ["national"]
        series["table_heading"] = _text(about) or None
    return list(metrics.values())


def read_dashboard(page: str) -> tuple[str, list[dict[str, Any]]]:
    """``(title, series)`` of one dashboard page."""
    parser = _Page()
    parser.feed(re.sub(r"<!--.*?-->", "", page, flags=re.DOTALL))
    parser.close()
    series = [{**s, "found_in": "table"} for heading, rows in parser.tables for s in table_series(heading, rows)]
    # A list of years above the tables reaches the same series for each of them.
    if years := re.search(r'<select[^>]*name="selected_year".*?</select>', page, re.DOTALL):
        for s in series:
            s["periods"] += [y for y in dict.fromkeys(re.findall(_FISCAL, years[0]))
                             if not any(y in p for p in s["periods"])]
    # A list of states above the cards changes them, so they are cut by state too.
    by_state = "ANDHRA PRADESH" in page and 'name="sources"' in page
    for name, value in parser.cards:
        unit = _UNIT_RE.search(name)
        series.append({"metric": name, "unit": _text(unit[1]) if unit else None, "table_heading": None,
                       "levels": ["national", "state"] if by_state else ["national"],
                       "periods": [_text(p) for p in _PERIOD_RE.findall(name)], "found_in": "card",
                       "value_shown": value})
    return parser.title, series


def parse_document_boxes(page: str, page_url: str) -> list[dict[str, Any]]:
    """``{"title", "date", "url"}`` for each document in a wcd.gov.in document list."""
    documents = []
    for box in re.sub(r"<!--.*?-->", "", page, flags=re.DOTALL).split("list_det_bx")[1:]:
        title = re.search(r"<p>(.*?)</p>", box, re.DOTALL)
        link = re.search(r'href="([^"]*/uploaded/[^"]+)"', box)
        date = re.search(r"<small>\s*(\d{2})-(\d{2})-(\d{4})\s*</small>", box)
        if title and link:
            documents.append({"title": _text(re.sub(r"<[^>]+>", " ", title[1])),
                              "date": f"{date[3]}-{date[2]}-{date[1]}" if date else None,
                              "url": urljoin(page_url, unescape(link[1]))})
    return documents


def more_document_pages(page: str, page_url: str) -> list[str]:
    """The later pages and the archive of one document list."""
    here = urlparse(page_url)
    path = here.path.removesuffix("-archives")
    found = []
    for href in re.findall(r'href="([^"]+)"', page):
        link = urlparse(urljoin(page_url, unescape(href)))
        if (link.netloc == here.netloc and link.path in (path, f"{path}-archives")
                and re.fullmatch(r"(?:page=\d+)?", link.query)):
            # The site writes some of its own links with http.
            found.append(link._replace(scheme=here.scheme, fragment="").geturl())
    return list(dict.fromkeys(found))


class MinistrySeriesProbe:
    """Record what one ministry publishes."""

    def __init__(self, out_dir: Path, ministry: Ministry, *, sleep: float = 1.0, vantage: str = "") -> None:
        self.out_dir = out_dir
        self.ministry = ministry
        self.sleep = sleep
        #: Where this run asks from, as the caller names it, for example "India".
        self.vantage = vantage or None
        self.manifest = out_dir / "manifest.jsonl"
        self.session = make_session()

    def _get(self, url: str) -> tuple[str, dict[str, Any]]:
        """``(page, access)``. A refusal is an answer here, so it is recorded and not raised."""
        access: dict[str, Any] = {"access": "open", "http_status": None, "error": None}
        page = ""
        try:
            with _uncached(self.session):
                r = self.session.get(url, timeout=60)
            access["http_status"] = r.status_code
            page = r.text
            if reason := challenge_reason(r, expect_body=True):
                access.update(access="refused", error=reason)
            elif r.status_code >= 400:
                access.update(access="refused" if r.status_code in (401, 403) else "error",
                              error=f"HTTP {r.status_code}")
            elif re.search(r"enable JavaScript to run", page):
                access["access"] = "script_only"
        except PermissionError as exc:
            access.update(access="refused", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - one site must not stop the inventory
            access.update(access="error", error=f"{type(exc).__name__}: {exc}"[:300])
        if self.sleep:
            time.sleep(self.sleep)
        return page, access

    def _row(self, surface: str, url: str, access: dict[str, Any], **series: Any) -> dict[str, Any]:
        # A year in the heading moves every April, so the key leaves it out.
        name = _PERIOD_RE.sub(" ", f"{series.get('table_heading') or ''} {series.get('metric') or ''}")
        if series.get("found_in") == "document":
            name = ""
        name = re.sub(r"[\W_]+", "-", name.casefold())
        found_in = series.get("found_in", "portal")
        return {
            "key": f"SERIES|{self.ministry.code}|{url}|{found_in}|{name.strip('-')}".rstrip("|"),
            "kind": "ministry_series", "record_type": "ministry_series",
            "source": self.ministry.hub, "ministry_code": self.ministry.code,
            "ministry_name": self.ministry.name, "surface": surface, "url": url,
            "found_in": found_in, "metric": series.get("metric"), "unit": series.get("unit"),
            "levels": series.get("levels"), "periods": series.get("periods"),
            "table_heading": series.get("table_heading"), "value_shown": series.get("value_shown"),
            "updated": series.get("updated"), **access, "vantage": self.vantage,
            "wayback_first": None, "wayback_latest": None, "wayback_status": "not_checked",
            "linked": series.get("linked"),
            "listed_on": series.get("listed_on"), "path": None, "sha256": None,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    def _dashboards(self) -> Iterator[dict[str, Any]]:
        hub, access = self._get(self.ministry.hub)
        link_re = r'<a\s[^>]*href="(/[\w-]+-dashboard)"'
        shown = set(re.findall(link_re, re.sub(r"<!--.*?-->", "", hub, flags=re.DOTALL)))
        # A link that the ministry commented out can still lead to a live page.
        links = [link for link in dict.fromkeys(re.findall(link_re, hub)) if not self.ministry.hub.endswith(link)]
        if not links:
            raise LookupError(f"{self.ministry.hub} links no dashboard ({access['error'] or 'the page changed'})")
        for link in links:
            tile = re.search(rf'href="{link}".*?Updated on\s*(?:<time[^>]*>)?\s*([\w-]+)', hub, re.DOTALL)
            crossed = tile and re.search(r'href="/[\w-]+-dashboard"', tile[0][len(link) + 7:])
            url = urljoin(self.ministry.hub, link)
            page, access = self._get(url)
            title, found = "", []
            if access["access"] == "open":
                try:
                    title, found = read_dashboard(page)
                except (ValueError, IndexError, AssertionError) as exc:  # a page too broken to read
                    access["error"] = f"{type(exc).__name__}: {exc}"[:300]
            updated = tile[1] if tile and not crossed else None
            linked = link in shown
            for series in found:
                yield self._row(title, url, access, updated=updated, linked=linked, **series)
            if not found:
                yield self._row(title or link, url, {**access, "error": access["error"] or "no table or card was read"},
                                found_in="dashboard", linked=linked)

    def _documents(self) -> Iterator[dict[str, Any]]:
        seen: set[str] = set()
        for start in self.ministry.document_lists:
            queue, done = [start], set()
            while queue:
                url = queue.pop(0)
                if url in done:
                    continue
                if len(done) >= MAX_LIST_PAGES:
                    yield self._row("Documents", start, {
                        "access": "error", "http_status": None,
                        "error": f"stopped after {MAX_LIST_PAGES} pages, so this list is not complete"},
                        found_in="document_list")
                    break
                done.add(url)
                page, access = self._get(url)
                if access["access"] != "open":
                    yield self._row("Documents", url, access, found_in="document_list")
                    continue
                queue += more_document_pages(page, start)
                for document in parse_document_boxes(page, url):
                    if document["url"] in seen:
                        continue
                    seen.add(document["url"])
                    yield self._row("Documents", document["url"],
                                    {"access": "open", "http_status": None, "error": None},
                                    found_in="document", metric=document["title"], updated=document["date"],
                                    periods=[_text(p) for p in _PERIOD_RE.findall(document["title"])],
                                    listed_on=url)

    def _portals(self) -> Iterator[dict[str, Any]]:
        for name, url in self.ministry.portals:
            _, access = self._get(url)
            yield self._row(name, url, access)

    def _archive(self, url: str) -> dict[str, Any]:
        """The first and the latest capture. "Not archived" and "could not ask" stay apart."""
        try:
            first = next(iter(iter_captures(url, only_ok=True, max_records=1, batch=1, session=self.session)), None)
            latest = latest_capture(url, session=self.session, only_ok=True) if first else None
        except Exception as exc:  # noqa: BLE001
            return {"wayback_status": "unavailable", "wayback_error": f"{type(exc).__name__}: {exc}"[:200]}
        found = {"wayback_first": first and first["timestamp"], "wayback_latest": latest and latest["timestamp"],
                 "wayback_status": "archived" if first else "not_archived"}
        if first and not latest:
            found["wayback_error"] = "the archive gave the first capture and then did not answer for the latest"
        return found

    def _save(self, row: dict[str, Any]) -> None:
        """Fetch the document again on every run, so its hash belongs to this check.

        The name starts with the hash. Two documents with one name stay apart, and so
        does a document that the ministry replaced.
        """
        name = safe_filename_segment(urlparse(row["url"]).path.rsplit("/", 1)[-1])[-120:]
        try:
            with _uncached(self.session):
                body = get_capped(self.session, row["url"], timeout=180)
            refuse_web_page(body, row["url"])
            sha256 = hashlib.sha256(body).hexdigest()
            dest = self.out_dir / "documents" / f"{sha256[:12]}_{name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
        except Exception as exc:  # noqa: BLE001 - one file must not stop the inventory
            row.update(access="error", error=f"{type(exc).__name__}: {exc}"[:300])
            return
        row.update(path=dest.relative_to(self.out_dir).as_posix(), sha256=sha256)

    def probe(self, *, wayback: bool = False, download: bool = False,
              dry_run: bool = False) -> Iterator[dict[str, Any]]:
        """Yield each row as it is written. Each run writes the whole inventory again.

        A later run is a dated second look, so nothing is skipped as already seen.
        """
        archived: dict[str, dict[str, Any]] = {}
        used: dict[str, int] = {}
        for rows in (self._dashboards(), self._documents(), self._portals()):
            for row in rows:
                used[row["key"]] = used.get(row["key"], 0) + 1
                if used[row["key"]] > 1:
                    row["key"] += f"-{used[row['key']]}"
                if wayback:
                    if row["url"] not in archived:
                        archived[row["url"]] = self._archive(row["url"])
                    row.update(archived[row["url"]])
                if download and not dry_run and row["found_in"] == "document":
                    self._save(row)
                if not dry_run:
                    self.out_dir.mkdir(parents=True, exist_ok=True)
                    with self.manifest.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                yield row
