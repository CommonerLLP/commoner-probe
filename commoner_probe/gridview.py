# SPDX-License-Identifier: MIT
"""Parse and sanity-check ASP.NET GridView reports.

Most Indian government portals render tabular reports as WebForms GridViews,
and three failure modes recur across all of them. Each produces a full,
plausible table, so none announces itself:

1. **The header is not the first row.** GridViews emit filter widgets, caption
   rows and totals as ``<tr>`` elements indistinguishable from data. Taking
   row 0 as the header silently mislabels every column. On Bihar's Aangan MIS
   this turned a 15-column pending-honorarium report into a 3-column one
   labelled ``All / Sevika / Sahaika`` — the filter widget — and the numbers
   read fine.

2. **A filter that changes nothing still returns a table.** Selecting a
   different financial year re-renders the page and returns 545 rows either
   way. Four of Bihar's ten columns were current-state counters that ignored
   the year filter entirely, so a decade "trend" carried the same constant in
   every year.

3. **A filter dimension that is not a dimension.** Bihar's month dropdown had
   13 options and no effect: 70,850 rows were 5,450 observations repeated
   thirteenfold. Summing them inflated every total by 13x.

The remedy for 1 is structural (anchor the header). The remedy for 2 and 3 is
empirical — vary the filter and check the numbers move — which is why they are
functions here rather than advice in a docstring.

A fourth failure mode is not this module's to fix, and it is the most expensive:
a column map that covers fewer columns than the source publishes. ``parse_grid``
returns the header it discovered, so pass it to
:func:`commoner_probe.invariants.require_full_coverage` with your map, before
the run. Bihar's register offered ten reason columns to a map that named six,
and the four it skipped were the revealing ones.
"""

from __future__ import annotations

import collections
import html as _html
import re
from html.parser import HTMLParser
from typing import Any, Callable, Hashable, Iterable, Sequence

_TR = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_POSTBACK_RE = re.compile(r"__doPostBack\('([^']+)','([^']*)'\)")


def _cells(row_html: str) -> list[str]:
    return [re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in _CELL.findall(row_html)]


_STATED_BLANK = re.compile(
    r"(?:there\s+(?:is|are)\s+)?no\s+(?:records?|data|results?|rows?)(?:\s+(?:is|are|was|were))?"
    r"(?:\s+(?:available|found|exists?))?(?:\s+to\s+display)?\s*[.!]?", re.I)


def stated_blank(page: str) -> bool:
    """True when a table row on the page says that there are no records.

    ``parse_grid`` returns no rows for a stated blank and for a header with
    nothing under it. Only the first is the source's own answer. Check this
    before you record "none".
    """
    return any(len(cells) == 1 and _STATED_BLANK.fullmatch(cells[0])
               for cells in map(_cells, _TR.findall(page)))


def parse_grid(page: str, *, header_startswith: str = "sl",
               key: bool = True) -> tuple[list[str], list[list[str]]]:
    """Return (header, data_rows) from a GridView page.

    The header is found by anchoring on a cell that starts with
    `header_startswith` (default "sl", for the near-universal "Sl. No."
    column) AND matching the modal row width, so a caption row that happens to
    contain the word is not mistaken for it. Data rows are those of the same
    width whose first cell is a serial number.

    Raises LookupError rather than guessing when no anchored header exists —
    a wrong header is worse than no parse, because it is silent.

    Raises LookupError too when the page has no table to read, because an error
    page is not an empty report. A page whose table says "No Record Available"
    and shows no header returns ``([], [])``. Use :func:`stated_blank` to tell
    a stated blank from a header with no rows.
    """
    rows = [_cells(r) for r in _TR.findall(page)]
    widths = collections.Counter(len(r) for r in rows if len(r) > 2)
    if not widths:
        if stated_blank(page):
            return [], []
        raise LookupError(
            "no table with three or more columns on the page, and no row that "
            "says there are no records; this is a failed page, not an empty one")
    width = widths.most_common(1)[0][0]
    header = next((r for r in rows
                   if len(r) == width and r
                   and r[0].strip().lower().startswith(header_startswith)), None)
    if header is None:
        raise LookupError(
            f"no header row of width {width} starting with {header_startswith!r}; "
            "refusing to guess — check the page or pass header_startswith")
    data = [r for r in rows
            if len(r) == width and r and r[0].strip().rstrip(".").isdigit()]
    return header, data


def to_records(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[dict]:
    """Zip rows against a header into dicts with snake_case keys."""
    keys = [re.sub(r"[^a-z0-9]+", "_", h.lower()).strip("_") or f"c{i}"
            for i, h in enumerate(header)]
    return [dict(zip(keys, r)) for r in rows]


def numeric_columns(records: Sequence[dict]) -> list[str]:
    """Columns whose every non-empty value is an integer.

    Phone numbers pass this test and are the reason `responsive_columns` exists:
    a contact column is numeric, constant, and catastrophic to sum. Use this to
    find candidates, never as a licence to aggregate.
    """
    if not records:
        return []
    out = []
    for k in records[0]:
        vals = [str(r.get(k, "")).replace(",", "").strip() for r in records]
        vals = [v for v in vals if v]
        if vals and all(v.isdecimal() for v in vals):
            out.append(k)
    return out


def responsive_columns(series: dict[Any, Sequence[dict]],
                       columns: Sequence[str] | None = None) -> dict[str, bool]:
    """Which columns actually respond to a filter.

    `series` maps each filter value (a year, a month) to the records fetched
    under it. A column is responsive if its total differs across at least two
    filter values. Anything constant is a current-state counter that has no
    dimension along this filter and MUST NOT be trended along it.
    """
    keys = list(columns or (numeric_columns(next(iter(series.values()))) if series else []))
    out = {}
    for k in keys:
        totals = {
            sum(int(str(r[k]).replace(",", "")) for r in recs
                if str(r.get(k, "")).replace(",", "").strip().isdecimal())
            for recs in series.values()
        }
        out[k] = len(totals) > 1
    return out


def duplicate_fold(records: Sequence[dict], identity: Sequence[str]) -> int:
    """How many times each distinct observation is repeated.

    `identity` names the fields that genuinely identify one observation. A
    return of 13 means every row appears thirteen times and any sum is
    inflated thirteenfold. 1 means no duplication.
    """
    if not records:
        return 0
    seen = collections.Counter(tuple(r.get(k) for k in identity) for r in records)
    folds = collections.Counter(seen.values())
    return folds.most_common(1)[0][0]


def dedupe(records: Sequence[dict], identity: Sequence[str]) -> list[dict]:
    """First record per distinct identity, dropping duplicate folds."""
    seen = set()
    out = []
    for r in records:
        k = tuple(r.get(f) for f in identity)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def absent_periods(series: dict[Any, Sequence[dict]]) -> dict[str, list]:
    """Periods where a field is present in NO record, though present elsewhere.

    A whole endpoint can vanish for one period while its neighbours are intact.
    Nothing errors: the key is simply missing, `.get()` returns None, and a sum
    or a mean silently treats the period as ZERO rather than as absent. It looks
    like a real collapse in the series.

    Observed on Poshan Tracker: `keyServices_v3` returns nothing for 2024-11 in
    0 of 772 districts, while the registration and growth endpoints are complete
    for the same month. It was caught only because an unrelated cross-check put
    a zero in front of a human — no automated check in the pipeline saw it.

    Returns {field: [periods where it is wholly absent]}, empty when clean.
    Callers must EXCLUDE those periods, not treat them as zero.
    """
    seen: dict[str, set] = {}
    for period, records in series.items():
        for r in records:
            for k in r:
                seen.setdefault(k, set()).add(period)
    periods = set(series)
    return {k: sorted(periods - present, key=str)
            for k, present in seen.items() if periods - present}


def audit(series: dict[Any, Sequence[dict]], identity: Sequence[str]) -> dict:
    """Run every check at once and return what a caller must know before summing.

    Returns `fold` (duplication factor), `responsive` and `static` column lists,
    and `distinct` (real observation count). Report `static` alongside any
    trend rather than silently dropping it: those cases are real, they simply
    have no position on this axis.
    """
    flat = [r for recs in series.values() for r in recs]
    resp = responsive_columns(series)
    return {
        "rows": len(flat),
        "distinct": len(dedupe(flat, identity)),
        "fold": duplicate_fold(flat, identity),
        "responsive": sorted(k for k, v in resp.items() if v),
        "static": sorted(k for k, v in resp.items() if not v),
        "absent_periods": absent_periods(series),
    }


class _PagerParser(HTMLParser):
    """Collect ``Page$`` postback links inside an optional target table."""

    def __init__(self, target_table_id: str | None = None) -> None:
        super().__init__()
        self.target_table_id = target_table_id
        self.in_target = target_table_id is None
        self.table_depth = 0
        self.pager: list[tuple[str, str, str]] = []
        self._in_a = False
        self._cur_href = ""
        self._cur_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        if self.target_table_id is not None and tag == "table":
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
            self._cur_text = []

    def handle_data(self, data: str) -> None:
        if self._in_a:
            self._cur_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_a:
            match = _POSTBACK_RE.search(self._cur_href)
            if match and "Page$" in match.group(2):
                text = "".join(self._cur_text).strip()
                self.pager.append((text, match.group(1), match.group(2)))
            self._in_a = False
        elif self.target_table_id is not None and tag == "table" and self.in_target:
            self.table_depth -= 1
            if self.table_depth <= 0:
                self.in_target = False


def pager_links(page: str, table_id: str | None = None) -> list[tuple[str, str, str]]:
    """Return ``(label, target, argument)`` tuples for GridView ``Page$`` links."""
    if table_id is not None and f'id="{table_id}"' not in page and f"id='{table_id}'" not in page:
        return []
    parser = _PagerParser(table_id)
    parser.feed(page)
    return parser.pager


def next_page_target(
    links: Sequence[tuple[str, str, str]],
    visited_args: set[str],
    max_page_seen: int,
) -> tuple[str, str] | None:
    """Pick the next unvisited numeric ``Page$N`` or forward ``...`` target."""
    numeric: list[tuple[int, str, str]] = []
    ellipsis: list[tuple[int, str, str]] = []
    for text, target, arg in links:
        if arg in visited_args:
            continue
        match = re.match(r"Page\$(\d+)$", arg)
        if not match:
            continue
        num = int(match.group(1))
        if num <= max_page_seen:
            continue
        if text.strip() == "...":
            ellipsis.append((num, target, arg))
        else:
            numeric.append((num, target, arg))
    if numeric:
        numeric.sort(key=lambda item: item[0])
        _, tgt, arg = numeric[0]
        return tgt, arg
    if ellipsis:
        ellipsis.sort(key=lambda item: item[0])
        _, tgt, arg = ellipsis[0]
        return tgt, arg
    return None


def _default_row_key(row: Any) -> Hashable:
    if isinstance(row, dict):
        return tuple(sorted(row.items()))
    return row


def walk_pages(
    first_page: str,
    fetch_page: Callable[[str, str], str],
    parse_page: Callable[[str], Sequence[Any]],
    *,
    table_id: str | None = None,
    row_key: Callable[[Any], Hashable] | None = None,
    max_pages: int = 25,
) -> tuple[list[Any], dict[str, Any]]:
    """Walk GridView ``Page$N`` links with deduplication and loop guards."""
    key_fn = row_key or _default_row_key
    first_rows = list(parse_page(first_page))
    pager = pager_links(first_page, table_id)
    all_rows: list[Any] = []
    seen_keys: set[Hashable] = set()
    for row in first_rows:
        rk = key_fn(row)
        if rk not in seen_keys:
            seen_keys.add(rk)
            all_rows.append(row)

    pages_fetched = 1
    visited_args = {"Page$1"}
    max_page_seen = 1
    prev_sig = tuple(key_fn(row) for row in first_rows)
    complete = True

    while True:
        nxt = next_page_target(pager, visited_args, max_page_seen)
        if nxt is None:
            break
        if pages_fetched >= max_pages:
            complete = False
            break
        tgt, arg = nxt
        visited_args.add(arg)
        match = re.match(r"Page\$(\d+)$", arg)
        if match:
            max_page_seen = max(max_page_seen, int(match.group(1)))
        page = fetch_page(tgt, arg)
        pages_fetched += 1
        page_rows = list(parse_page(page))
        if not page_rows:
            complete = False
            break
        sig = tuple(key_fn(row) for row in page_rows)
        if sig == prev_sig:
            complete = False
            break
        prev_sig = sig
        pager = pager_links(page, table_id)
        for row in page_rows:
            rk = key_fn(row)
            if rk not in seen_keys:
                seen_keys.add(rk)
                all_rows.append(row)

    return all_rows, {"pages": pages_fetched, "rows": len(all_rows), "complete": complete}
