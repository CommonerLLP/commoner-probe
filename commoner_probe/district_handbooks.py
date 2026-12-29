# SPDX-License-Identifier: MIT
"""The District Handbook Archive of the Development Data Lab, as a catalogue.

https://census.devdatalab.org/district-handbooks-archive/ lists the District Census
Handbooks of 1951 to 2011: which districts each census had, which books survive, and
what is missing. This module records that list. It downloads no PDF. The archive asks
bulk users to write to it first, and the scans are not all openly licensed.

The site has no API. Each census page is a SvelteKit page, and its last script holds
the whole table as a JavaScript literal. The front page holds the totals for every
census, so each page is checked against them.

One book can cover several districts, and one district can have several books. Count
districts by ``district_id`` and files by ``file_id``. Names keep the spelling of
their census: Ahmedabad in 1961 and Ahmadabad in 2011.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .http_client import make_session
from .invariants import ControlFailed
from .nada import NadaClient

BASE_URL = "https://census.devdatalab.org/district-handbooks-archive/"
ORGI_NADA = "https://censusindia.gov.in/nada"
MAX_STUDIES = 500
#: A book that the archive is known to hold. Every run looks for it.
CONTROL_YEAR, CONTROL_DISTRICT = 1961, "1961-ahmedabad"
_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')
_KEY_RE = re.compile(rf"({_STRING_RE.pattern})|([{{,]\s*)([A-Za-z_$][\w$]*)(\s*:)")
_REF_RE = re.compile(rf"({_STRING_RE.pattern})|(?<=[:\[,])([A-Za-z_$][\w$]*)(?=[,\]}}])")
_LITERALS = {"true": True, "false": False, "null": None}
_SHA256_RE = re.compile(r"/sha256/([0-9a-f]{64})$")


class IncompleteCatalogue(RuntimeError):
    """A page lists other numbers of districts than the archive's own totals."""


def read_literal(page: str, name: str) -> Any:
    """The value of property *name* in the page's data script, as Python data.

    A value that occurs twice is written once, as a function argument:
    ``(function(a,b){b.held=349; return {...note:a...}}("Book for Prakasam",{}))``.
    """
    start = page.find("data: [", max(page.find("kit.start("), 0))
    script = page[start:page.find("</script>", start)] if start >= 0 else ""
    text = _KEY_RE.sub(lambda m: m[1] or f'{m[2]}"{m[3]}"{m[4]}', script)
    try:
        if call := re.search(r"\(function\(([\w$,]*)\)\{", text):
            blank = _STRING_RE.sub(lambda m: "_" * len(m[0]), text)
            body, close = blank.index("return ", call.end()), blank.index("))]", call.end())
            args = json.loads(f"[{text[blank.rindex('}(', 0, close) + 2:close]}]")
            shared = {**_LITERALS, **dict(zip(call[1].split(","), args, strict=True))}
            for ref, key, value in re.findall(r"([\w$]+)\.([\w$]+)=([^;]*);", text[call.end():body]):
                shared[ref][key] = json.loads(value)
            text = _REF_RE.sub(lambda m: m[1] or json.dumps(shared[m[2]]), text[body:])
        return json.JSONDecoder().raw_decode(text, text.index(f'"{name}":[') + len(name) + 3)[0]
    except (ValueError, KeyError, TypeError) as exc:
        raise LookupError(f"cannot read the {name!r} table, so the site may have changed: {exc}") from exc


def _words(text: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", text.replace("&", " and ")).casefold().split())


def same_book(title: str, *, year: int, district: str, state: str, states: list[str]) -> bool:
    """True when a catalogue *title* is a handbook of this district and census.

    A title that names a state must name this one, because Bihar and Maharashtra
    each have an Aurangabad. Titles of 1951 to 1991 often name no state.
    """
    words = f" {_words(title)} "
    if " district census handbook " not in words or f" {year} " not in words:
        return False
    if f" {_words(district)} " not in words:
        return False
    named = [s for s in states if f" {_words(s)} " in words.replace(f" {_words(district)} ", " | ")]
    return not named or state in named


class DistrictHandbooksProbe:
    """Record the districts and books of the archive."""

    def __init__(self, out_dir: Path, *, sleep: float = 1.0) -> None:
        self.out_dir = out_dir
        self.manifest = out_dir / "manifest.jsonl"
        self.sleep = sleep
        self.session = make_session()
        self.orgi = NadaClient(ORGI_NADA, sleep=sleep)
        self._pages: dict[str, str] = {}
        #: What the archive says each census holds, filled by :meth:`totals`.
        self.site_totals: dict[int, dict[str, int]] = {}

    def _page(self, path: str) -> str:
        if path not in self._pages:
            r = self.session.get(BASE_URL + path, timeout=90)
            r.raise_for_status()
            self._pages[path] = r.text
            if self.sleep:
                time.sleep(self.sleep)
        return self._pages[path]

    def totals(self) -> dict[int, dict[str, int]]:
        if not self.site_totals:
            self.site_totals = {y["year"]: y["counts"] for y in read_literal(self._page(""), "years")}
        return self.site_totals

    def census(self, year: int) -> list[dict[str, Any]]:
        """The states of one census, checked against the archive's front page."""
        expected = self.totals().get(year)
        if expected is None:
            raise ValueError(f"no census of {year} in the archive. It has {sorted(self.totals())}")
        states = read_literal(self._page(f"{year}/"), "states")
        districts = [d for state in states for d in state["districts"]]
        coverage = Counter(d["coverage"] for d in districts)
        enumerated = sum(d["enumerated"] for d in districts)
        # The archive's "districts" leaves out those that the census never reached.
        got = {"districts": enumerated, "notEnumerated": len(districts) - enumerated, "held": sum(bool(d["books"]) for d in districts),
               "withMissing": sum(bool(d["missing"]) for d in districts),
               "complete": coverage["complete"], "partial": coverage["partial"], "none": coverage["none"]}
        wrong = {k: f"{v} listed, {expected.get(k)} counted" for k, v in got.items() if v != expected.get(k)}
        if wrong:
            raise IncompleteCatalogue(f"census of {year}: {wrong}")
        return states

    def check_control(self) -> None:
        """Raise unless the known book is still where it was."""
        for state in self.census(CONTROL_YEAR):
            for district in state["districts"]:
                if district["district_id"] == CONTROL_DISTRICT and district["books"]:
                    return
        raise ControlFailed(f"{CONTROL_DISTRICT} has no book, so an empty result here means nothing")

    def _orgi_studies(self, year: int, state: str, district: str, states: list[str]) -> list[dict[str, str]]:
        rows, total = self.orgi.search(query=f"District Census Handbook {district}", max_studies=MAX_STUDIES)
        if total > len(rows):
            raise IncompleteCatalogue(f"{district}: the Census catalogue found {total} studies and gave {len(rows)}")
        if self.sleep:
            time.sleep(self.sleep)
        found = {row["idno"]: row["title"] for row in rows
                 if same_book(row["title"], year=year, district=district, state=state, states=states)}
        return [{"idno": idno, "title": title} for idno, title in sorted(found.items())]

    def _records(self, year: int, state: dict[str, Any], district: dict[str, Any]) -> list[dict[str, Any]]:
        common = {"source": BASE_URL, "source_url": f"{BASE_URL}{year}/", "census_year": year,
                  "state": state["state"], "district_id": district["district_id"],
                  "district": district["name"],
                  "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        records = [{
            "key": f"HANDBOOK_DISTRICT|{district['district_id']}",
            "kind": "census_handbook_district", "record_type": "census_handbook_district", **common,
            "enumerated": district["enumerated"], "coverage": district["coverage"],
            "file_ids": [b["file_id"] for b in district["books"]],
            "missing": district["missing"], "note": district["note"] or None,
            "orgi_studies": None,
        }]
        for book in district["books"]:
            digest = _SHA256_RE.search(book["url"])
            records.append({
                "key": f"HANDBOOK_BOOK|{district['district_id']}|{book['file_id']}",
                "kind": "census_handbook_book", "record_type": "census_handbook_book", **common,
                "file_id": book["file_id"], "label": book["label"], "cover_name": book["cover_name"],
                "also_covers": [d["district_id"] for d in book["also"]],
                "url": book["url"], "expected_bytes": book["byte_size"],
                "expected_sha256": digest[1] if digest else None, "note": book["note"] or None,
            })
        return records

    def load_seen(self) -> dict[str, dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        if self.manifest.exists():
            with self.manifest.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if str(row.get("kind", "")).startswith("census_handbook_"):
                        seen[row["key"]] = row
        return seen

    def probe(
        self,
        *,
        years: list[int] | None = None,
        state: str | None = None,
        district: str | None = None,
        max_books: int | None = None,
        compare_orgi: bool = False,
        dry_run: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Yield each new or changed record as it is written.

        *state* and *district* take the spelling of the census, in any case.
        *compare_orgi* also searches the Census office's own catalogue, once for each
        district. Without it, ``orgi_studies`` is null, which means "not compared".
        """
        self.check_control()
        seen = self.load_seen()
        matched = books = 0
        for year in years or sorted(self.totals()):
            states = self.census(year)
            names = [s["state"] for s in states]
            for st in states:
                if state and _words(state) != _words(st["state"]):
                    continue
                for dist in st["districts"]:
                    if district and _words(district) != _words(dist["name"]):
                        continue
                    matched += 1
                    records = self._records(year, st, dist)
                    if compare_orgi:
                        records[0]["orgi_studies"] = self._orgi_studies(year, st["state"], dist["name"], names)
                    for record in records:
                        is_book = record["kind"] == "census_handbook_book"
                        if is_book and max_books is not None and books >= max_books:
                            return
                        books += is_book
                        prior = seen.get(record["key"])
                        if prior and record.get("orgi_studies", 0) is None:
                            record["orgi_studies"] = prior.get("orgi_studies")
                        if prior and {**prior, "checked_at": record["checked_at"]} == record:
                            continue
                        if not dry_run:
                            self.out_dir.mkdir(parents=True, exist_ok=True)
                            with self.manifest.open("a", encoding="utf-8") as handle:
                                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                        yield record
        if not matched:
            raise LookupError("no district matches. Names keep the spelling of their census, "
                              "so Ahmedabad (1961) is Ahmadabad in 2011")
