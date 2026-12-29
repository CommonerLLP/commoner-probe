# SPDX-License-Identifier: MIT
"""Acquire per-ministry PDFs where the government publishes no central index.

CONTEXT
=======
Each Union ministry hosts its own Detailed Demands for Grants.
The hosts include doe.gov.in, dea.gov.in and dst.gov.in.
A Detailed Demand for Grants carries the object-head breakdown.
The central budget summary omits that breakdown.

DDGs are laid annually by each ministry/department and, unlike
indiabudget.gov.in's "Demand for Grants" (SBE — a major-head summary
only), carry the object-head-wise breakdown, including the "Professional
Services" head (object head 28, confirmed against the live
Ministry of Finance DDG 2026-07-08). There is no central index — each
ministry hosts its own listing page, on its own domain, in its own site
template.

Three listing-page templates are confirmed live and supported here, all
classic server-rendered markup (so a plain HTTP GET is enough — no browser
needed). A fourth, ``"wp_json"``, reads a WordPress JSON API for a site that
renders its lists in the browser (DST, verified 2026-10-18):

* ``"card"`` — a Bootstrap-grid "documentRecordTitle" card per document.
  Verified against the Department of Economic Affairs (dea.gov.in) — the
  department hosting the Ministry of Finance's own DDG series (10 editions,
  2017-18 through 2026-27, one flattened-scan edition at 2022-23) and MHA
  (mha.gov.in/finance-division-inner, 14 DDG volumes 2021-22 through 2026-27,
  verified 2026-11-03 after MHA moved the volumes to its Budget Division page).
* ``"table"`` — one ``<tr>`` per document, title in one ``<td>`` and a
  ``.pdf`` href in another (Drupal Views or WordPress "document category"
  tables both fit). Verified against Department of Expenditure (7 docs back to
  2006-07), Department of Land Resources (12 docs), MoEFCC (16 docs back to 2008-09,
  Hindi-only titles — see ``_DEMAND_GRANT_RE``), and MoPNG (18 docs back to
  2008-09).
* ``"list"`` — a flat run of ``<a href="...pdf">title</a>`` anchors with no
  wrapping card/table structure; the anchor's own text is the title. Verified
  against DST (``<li class="views-row">`` rows, 10 docs back to 2017-18) —
  DST's older editions drop the "Demand"/"Grant" wording entirely (anchor
  text is just "2017-18 (3.37 MB)"), so this template also accepts a PDF
  filename containing "ddg" as a fallback signal (see ``_DDG_FILENAME_RE``).

For the full survey of every ministry checked this session — including the
~13 blocked by JS-rendered SPA platforms (a shared "digifootprint.gov.in"-
family Next.js/Angular build turned up across many ministries), WAF/bot
blocks, and network-unreachable sites — see
``docs/gov-site-platforms.md``. Three more are verified-working but
deliberately excluded from the registry pending a human decision (broken
TLS on the ministry's own server, or a full-site robots.txt disallow) — see
the comment block immediately after ``MINISTRY_DDG_PORTALS`` below.

Grow this registry the way ``neva_portals.py`` grew: one live-verified
entry at a time, never a guessed batch.

Acquisition only — parsing the ``NN.01.28 Professional Services`` object-head
lines out of the downloaded PDFs is a public-finance concern.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from .base import note_text_layer, safe_filename_segment
from .http_client import TOOL_VERSION, get_capped_response, make_session
from .ministry_series import more_document_pages, parse_document_boxes
from .wayback import attach_snapshot

# dea.gov.in returned a plain HTTP listing page (no WAF interstitial
# observed) but is a live government CMS — keep a polite gap between
# requests, same posture as doe.py's DEFAULT_SLEEP.
DEFAULT_SLEEP = 2.0

# Below this many extracted characters the manifest records text_layer:
# false — dea.gov.in's own listing includes at least one flattened-scan
# edition ("DDG_2022_2023_Scanned_Copy.pdf") alongside born-digital ones.
TEXT_LAYER_MIN_CHARS = 200

# mha.gov.in's Akamai WAF returns 403 (not 404) for commoner-probe's default
# User-Agent — because it contains a URL scheme, the same false-positive
# already documented for indiabudget.gov.in in budget/probe.py's
# BUDGET_USER_AGENT. mha.gov.in has no robots.txt. Verified live 2026-07-09: this
# scheme-free form clears the WAF for both the robots.txt fetch and the
# actual listing page.
SCHEME_FREE_USER_AGENT = (
    f"commoner-probe/{TOOL_VERSION} "
    "(github.com/CommonerLLP/commoner-probe; public-interest research; rate-limited)"
)


@dataclass(frozen=True)
class MinistryDDGPortal:
    """One ministry/department's DDG listing page.

    ``template`` selects the parser: ``"card"`` (dea.gov.in-style Bootstrap
    card grid), ``"table"`` (classic Drupal Views table, mha/doe.gov.in-style),
    ``"list"`` (flat anchor list), ``"wp_json"`` (a WordPress JSON API; see
    ``wp_json_post_name``) or ``"drupal_search"`` (no listing page: ``listing_url`` is
    the site's own search, and each result is a page that holds one PDF) or ``"document_boxes"``
    (wcd.gov.in's list, whose older editions are on an ``-archives`` page).
    ``user_agent`` overrides the default commoner-probe UA for portals whose
    WAF blocks it (see ``SCHEME_FREE_USER_AGENT``).
    ``demand_grant_titles_only`` drops listed documents whose title doesn't
    mention "demand" or "grant", for a listing that mixes other budget
    documents in with the DDG series (mha.gov.in lists its Output Outcome
    Monitoring Framework first). It applies per portal, so other portals' parsing is
    unchanged.
    ``wp_json_post_name`` is used by the ``"wp_json"`` template only. The
    ``listing_url`` is then a JSON list endpoint that takes a ``page``
    parameter, and this is the ``post_name`` of the post, in that list, whose
    attached files are the DDG editions.
    """

    ministry_code: str
    ministry_name: str
    listing_url: str
    template: str = "card"
    user_agent: str | None = None
    demand_grant_titles_only: bool = False
    wp_json_post_name: str | None = None


# Seed registry. Each entry verified live (HTTP 200, real document rows
# parsed, not just a 200 status) on the date noted.
MINISTRY_DDG_PORTALS: tuple[MinistryDDGPortal, ...] = (
    MinistryDDGPortal(
        ministry_code="dea",
        ministry_name="Department of Economic Affairs (Ministry of Finance)",
        listing_url="http://dea.gov.in/reports-detail-demands-grants",
        template="card",
    ),
    MinistryDDGPortal(
        ministry_code="mha",
        ministry_name="Ministry of Home Affairs",
        listing_url="https://www.mha.gov.in/finance-division-inner",
        template="card",
        user_agent=SCHEME_FREE_USER_AGENT,
        demand_grant_titles_only=True,
    ),
    MinistryDDGPortal(
        ministry_code="doe",
        ministry_name="Department of Expenditure (Ministry of Finance)",
        listing_url="https://doe.gov.in/detailed-demands-for-grants",
        template="table",
    ),
    MinistryDDGPortal(
        ministry_code="dolr",
        ministry_name="Department of Land Resources (Ministry of Rural Development)",
        listing_url="https://dolr.gov.in/document-category/detailed-demand-for-grants/",
        template="table",
    ),
    MinistryDDGPortal(
        ministry_code="moefcc",
        ministry_name="Ministry of Environment, Forest and Climate Change",
        listing_url="https://moef.gov.in/detailed-demand-for-grants",
        template="table",
    ),
    MinistryDDGPortal(
        ministry_code="mopng",
        ministry_name="Ministry of Petroleum and Natural Gas",
        listing_url="https://mopng.gov.in/en/accounts/demands-grants",
        template="table",
    ),
    MinistryDDGPortal(
        ministry_code="dst",
        ministry_name="Department of Science and Technology",
        # www.dst.gov.in is a Next.js app that renders its document lists in the
        # browser from a WordPress JSON API (verified 2026-10-18). The old
        # /documents/budget page is gone. The DDG series is now one post named
        # "budget" in the orders-and-notices category (see wp_json_post_name).
        listing_url=(
            "https://www.dst.gov.in/cms/wp-json/document/documents"
            "?document_category=orders-and-notices&limit=100"
        ),
        template="wp_json",
        wp_json_post_name="budget",
    ),
    MinistryDDGPortal(
        ministry_code="mopsw",
        ministry_name="Ministry of Ports, Shipping and Waterways",
        listing_url="https://shipmin.gov.in/en/division/budgets",
        template="table",
    ),
    MinistryDDGPortal(
        ministry_code="culture",
        ministry_name="Ministry of Culture",
        # 13 years, 2013-14 to 2025-26, on 2026-12-29. Six years have two pages, each
        # with the same file under another name. Both are kept, so compare
        # `sha256` before you add years up.
        listing_url="https://culture.gov.in/search/node?keys=detailed%20demand%20for%20grants",
        template="drupal_search",
    ),
    MinistryDDGPortal(
        ministry_code="wcd",
        ministry_name="Ministry of Women and Child Development",
        listing_url="https://wcd.gov.in/documents/budget",
        template="document_boxes",
    ),
    MinistryDDGPortal(
        ministry_code="steel",
        ministry_name="Ministry of Steel",
        listing_url="https://steel.gov.in/detailed-demands-for-grants",
        template="table",
    ),
)

# Verified live 2026-07-09 but deliberately NOT in the registry above —
# each needs an explicit human decision, not an agent's unilateral call:
#
# * Ministry of Tribal Affairs (tribal.nic.in/Finance.aspx) now answers with an
#   empty page that a script fills in (checked 2026-12-29).
# * Department of Atomic Energy (dae.gov.in/detailed-demand-for-grants/,
#   9 docs 2012-13..2021-22, "list" template) parses its listing perfectly,
#   but the PDFs themselves live on a SEPARATE host, data.dae.gov.in, which
#   serves an incomplete certificate chain — a raw handshake against the macOS
#   system store succeeds while `requests`/certifi correctly rejects it. Same
#   signature as tribal.nic.in above. It was briefly registered on 2026-07-26
#   on the strength of a discover() check alone; download_document() was never
#   exercised against it, which is the check that actually matters for an
#   acquisition adapter. Verify the whole path, not the half that is easy to run.
# * Ministry of Civil Aviation (civilaviation.gov.in/Publication/demand-grants,
#   5 docs 2022-23→2026-27, "table" template, titles read cleanly) serves
#   HTTP 403 for the listing page itself too (checked 2026-12-29).

_PORTALS_BY_CODE = {p.ministry_code: p for p in MINISTRY_DDG_PORTALS}


def get_portal(ministry_code: str) -> MinistryDDGPortal:
    try:
        return _PORTALS_BY_CODE[ministry_code]
    except KeyError as exc:
        raise KeyError(
            f"unknown ministry_code {ministry_code!r}; known: {sorted(_PORTALS_BY_CODE)} "
            "— pass --listing-url/--ministry-name directly for a ministry not yet in the registry"
        ) from exc


_CARD_TITLE_RE = re.compile(r'<div class="documentRecordTitle">\s*(.*?)\s*</div>', re.IGNORECASE | re.DOTALL)
_TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
# DDGs are published bilingually; a table's title cells may be Hindi-only
# (e.g. moef.gov.in's "विस्तृत मांगें" — "detailed demands", verified
# 2026-07-09). मांग / मांगें / माँगें (demand) and अनुदान (grant) cover the
# terms actually observed; English stays first since it's the common case.
_DEMAND_GRANT_RE = re.compile(r"demand|grant|मां?ग|अनुदान", re.IGNORECASE)
_HREF_RE = re.compile(r'href="([^"]+\.pdf)"', re.IGNORECASE)
_ANCHOR_RE = re.compile(r'<a\b[^>]*href="([^"]+\.pdf)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
_YEAR_RE = re.compile(r"(20\d{2})\s*[-_– ]?\s*(?:20)?(\d{2})")
_TAG_RE = re.compile(r"<[^>]+>")
_GENERIC_LINK_RE = re.compile(r"\W*(?:view|download|click here|pdf|open|देखें|डाउनलोड)\b", re.IGNORECASE)
# Some sites drop the "Demand"/"Grant" wording for older editions and give
# the anchor text just "<year> (<size>)" (dst.gov.in, verified 2026-07-09).
# The filename itself still says DDG in every case observed, so it's a safe
# second signal for the anchor-list template specifically (checked against
# tribal.nic.in's other 42 non-DDG PDFs on the same page — zero false
# positives).
_DDG_FILENAME_RE = re.compile(r"ddg", re.IGNORECASE)
# WordPress "document-category" listings paginate as <listing>/page/<N>/ —
# dolr.gov.in's DDG series spills onto a page 2, which discover() used to
# never fetch (Codex review, PR #42). Followed only when the link stays
# under the listing's own path; never guessed, only linked pages.
_PAGE_HREF_RE = re.compile(r'href="([^"]*/page/(\d+)/?)"', re.IGNORECASE)
# Hard bound on listing pages followed per discover() call.
MAX_LISTING_PAGES = 25


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean(text: str) -> str:
    return unescape(_TAG_RE.sub(" ", text)).strip()


def _document_from_block(block: str, title: str, listing_url: str) -> dict[str, Any] | None:
    href_m = _HREF_RE.search(block)
    if not href_m:
        return None
    url = urljoin(listing_url, unescape(href_m.group(1)))
    year_m = _YEAR_RE.search(title) or _YEAR_RE.search(unquote(url))
    if not year_m:
        return None
    year = f"{year_m.group(1)}-{year_m.group(2)}"
    return {"title": title, "year": year, "url": url}


def parse_ddg_listing_card(html: str, listing_url: str) -> list[dict[str, Any]]:
    """Parse the dea.gov.in-style Bootstrap card listing template.

    Pure function, unit-testable with canned HTML. Matches the S3WaaS/Drupal
    "customTable" listing template: a ``documentRecordTitle`` div (the
    document title, carrying the fiscal year) followed — before the next
    such div — by a ``.pdf`` href for the row's "View" button. Verified
    against dea.gov.in 2026-07-08.
    """
    documents: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    blocks = re.split(r'(?=<div class="documentRecordTitle">)', html, flags=re.IGNORECASE)
    for block in blocks:
        title_m = _CARD_TITLE_RE.search(block)
        if not title_m:
            continue
        doc = _document_from_block(block, _clean(title_m.group(1)), listing_url)
        if doc is None or doc["url"] in seen_urls:
            continue
        seen_urls.add(doc["url"])
        documents.append(doc)
    return documents


def parse_ddg_listing_table(html: str, listing_url: str) -> list[dict[str, Any]]:
    """Parse a classic Drupal Views table listing template.

    Pure function, unit-testable with canned HTML. One ``<tr>`` per
    document; the title is whichever ``<td>`` cell's text mentions
    "demand"/"grant" (field machine names vary by site — mha.gov.in uses
    ``views-field-field-title``, doe.gov.in a differently-named field —
    matching on cell content instead of a CSS class name generalises across
    both). Verified against mha.gov.in and doe.gov.in 2026-07-09.
    """
    documents: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for row in _TR_RE.findall(html):
        title = ""
        for cell in _TD_RE.findall(row):
            cell_text = _clean(cell)
            if _DEMAND_GRANT_RE.search(cell_text):
                title = cell_text
                break
        if not title:
            continue
        doc = _document_from_block(row, title, listing_url)
        if doc is None or doc["url"] in seen_urls:
            continue
        seen_urls.add(doc["url"])
        documents.append(doc)
    return documents


def parse_document_table(html: str, listing_url: str) -> list[dict[str, Any]]:
    """Every PDF in the document tables of a page, whatever the subject.

    NIC's S3WaaS sites list documents as one ``<tr>`` each. The link often says
    only "View", so the title is the first cell without a link that holds a letter.
    Each row gives ``{"title", "url", "error"}``. ``title`` is None and ``error``
    says so when no cell holds one. The stored file name carries the upload date and
    not the year of the document, so no year is read from it.
    """
    documents: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for row in _TR_RE.findall(html):
        cells = _TD_RE.findall(row)
        titles = [text for cell in cells if not _HREF_RE.search(cell)
                  and re.search(r"[^\W\d_]", text := _clean(cell))]
        links = list(_ANCHOR_RE.finditer(row))
        for link in links:
            url = urljoin(listing_url, unescape(link.group(1)))
            if url in seen_urls:
                continue
            seen_urls.add(url)
            title = titles[0] if titles else None
            text = _clean(link.group(2))
            if title is None and text and not _GENERIC_LINK_RE.match(text):
                title = text
            documents.append({"title": title, "url": url,
                              "error": None if title else "the row has no title cell"})
    return documents


def parse_ddg_listing_list(html: str, listing_url: str) -> list[dict[str, Any]]:
    """Parse a flat anchor-list template — no wrapping card/table structure.

    Pure function, unit-testable with canned HTML. Every ``<a href="...pdf">``
    is a candidate; its own inner text is the title (there is no separate
    title cell). Accepted when the anchor text mentions "demand"/"grant" OR
    the PDF filename itself contains "ddg" (see ``_DDG_FILENAME_RE``).
    Verified against tribal.nic.in (``<span class="far fa-file-pdf"></span>
    <a>...</a><br>`` rows) and dst.gov.in (``<li class="views-row">``) 2026-07-09
    — different wrapper markup, same anchor-is-the-title shape.
    """
    documents: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for m in _ANCHOR_RE.finditer(html):
        href, inner = m.group(1), _clean(m.group(2))
        url = urljoin(listing_url, unescape(href))
        if url in seen_urls:
            continue
        basename = url.rsplit("/", 1)[-1]
        if not (_DEMAND_GRANT_RE.search(inner) or _DDG_FILENAME_RE.search(unquote(basename))):
            continue
        year_m = _YEAR_RE.search(inner) or _YEAR_RE.search(unquote(url))
        if not year_m:
            continue
        year = f"{year_m.group(1)}-{year_m.group(2)}"
        seen_urls.add(url)
        documents.append({"title": inner, "year": year, "url": url})
    return documents


# The post-page endpoint resolves attachment IDs to the posts that hold the
# PDF URLs. The IDs go in one comma-separated query value, in batches.
_WP_POST_URL = "https://www.dst.gov.in/cms/wp-json/post-page/post"
_WP_ID_BATCH = 50


def wp_json_file_ids(listing: dict[str, Any], post_name: str) -> list[int] | None:
    """The attachment IDs of the post named *post_name* in a document list.

    Pure function. Returns ``None`` when the list does not contain the post,
    so the caller can try the next page. Link entries carry no ID and are
    skipped.
    """
    for post in listing.get("posts") or []:
        if (post.get("post_name") or post.get("post_slug")) != post_name:
            continue
        ids: list[int] = []
        for item in (post.get("acf_data") or {}).get("file") or []:
            files = item.get("file") if isinstance(item, dict) else None
            if isinstance(files, list):
                ids.extend(f for f in files if isinstance(f, int) and f not in ids)
        return ids
    return None


def parse_ddg_wp_posts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Map resolved attachment posts to DDG records.

    Pure function. Every entry in the DDG post is an edition, titled either
    "Detailed Demands for Grants 2026-27" or just "2023-2024", so the year
    comes from the title and an entry with no year or no PDF URL is skipped.
    Verified against www.dst.gov.in 2026-10-18.
    """
    posts = payload.get("posts") or []
    if isinstance(posts, dict):
        posts = [posts]
    documents: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for post in posts:
        title = _clean(post.get("post_title") or "")
        url = ((post.get("acf_data") or {}).get("pdf") or {}).get("url")
        year_m = _YEAR_RE.search(title)
        if not (url and year_m) or url in seen_urls:
            continue
        seen_urls.add(url)
        documents.append({"title": title, "year": f"{year_m.group(1)}-{year_m.group(2)}", "url": url})
    return documents


def parse_ddg_document_boxes(html: str, listing_url: str) -> list[dict[str, Any]]:
    """The "DDG 2026-27" entries of a wcd.gov.in list. It holds other budget papers too."""
    documents = []
    for document in parse_document_boxes(html, listing_url):
        year = _YEAR_RE.search(document["title"])
        if year and document["title"].startswith("DDG"):
            documents.append({"title": document["title"], "year": f"{year[1]}-{year[2]}", "url": document["url"]})
    return documents


_PARSERS = {
    "card": parse_ddg_listing_card,
    "list": parse_ddg_listing_list,
    "table": parse_ddg_listing_table,
    "document_boxes": parse_ddg_document_boxes,
}


_SEARCH_RESULT_RE = re.compile(r'<h3[^>]*>\s*<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
_BUDGET_FILE_RE = re.compile(r"[^\s\"'<>]*/files/budget_document/[^\"'<>]+?\.pdf", re.IGNORECASE)


def parse_drupal_search(html: str, search_url: str) -> list[tuple[str, str]]:
    """``(page address, title)`` of each search result."""
    return [(urljoin(search_url, unescape(href)), _clean(title))
            for href, title in _SEARCH_RESULT_RE.findall(html)]


def _pagination_urls(html: str, listing_url: str) -> list[str]:
    """Same-listing ``/page/<N>/`` links from a WordPress paginated listing.

    Only links under *listing_url*'s own path are returned — a category
    page's nav can also link to other sections' paginated listings, which
    must not be wandered into. Page 1 is the listing itself and is never
    re-requested. First-appearance order, duplicates removed.
    """
    urls: list[str] = []
    base = listing_url.rstrip("/") + "/"
    for m in _PAGE_HREF_RE.finditer(html):
        if int(m.group(2)) < 2:
            continue
        url = urljoin(base, unescape(m.group(1)))
        if url.startswith(base) and url not in urls:
            urls.append(url)
    return urls


class MinistryDDGProbe:
    """Acquire one ministry's Detailed Demands for Grants series with provenance."""

    def __init__(
        self,
        out_dir: Path,
        *,
        portal: MinistryDDGPortal,
        sleep: float = DEFAULT_SLEEP,
        wayback: bool = False,
        wayback_save: bool = False,
    ) -> None:
        self.out_dir = out_dir
        self.portal = portal
        self.sleep = sleep
        # Wayback provenance is opt-in: it costs an extra request per document.
        # `wayback_save` is a second, separate opt-in because firing Save Page
        # Now writes to a public, effectively permanent archive — that must be
        # an explicit choice, never a side effect of downloading a PDF.
        self.wayback = wayback or wayback_save
        self.wayback_save = wayback_save
        self.manifest = out_dir / "manifest.jsonl"
        self.session = make_session(rate_limit_sec=sleep, user_agent=portal.user_agent)

    def _get_json(self, url: str) -> dict[str, Any]:
        r = self.session.get(url, timeout=60)
        r.raise_for_status()
        return json.loads(r.text)

    def _discover_wp_json(self) -> list[dict[str, Any]]:
        """Two requests that a listing page would have answered in one.

        The list endpoint names the DDG post and its attachment IDs, and the
        post-page endpoint turns those IDs into titles and PDF URLs.
        """
        post_name = self.portal.wp_json_post_name
        if not post_name:
            raise ValueError(f"portal {self.portal.ministry_code!r} needs wp_json_post_name")
        ids: list[int] | None = None
        page = 1
        while ids is None and page <= MAX_LISTING_PAGES:
            listing = self._get_json(f"{self.portal.listing_url}&page={page}")
            ids = wp_json_file_ids(listing, post_name)
            if page >= int(listing.get("total_pages") or 0):
                break
            page += 1
        documents: list[dict[str, Any]] = []
        seen: set[str] = set()
        for i in range(0, len(ids or []), _WP_ID_BATCH):
            batch = ",".join(str(n) for n in ids[i : i + _WP_ID_BATCH])
            for doc in parse_ddg_wp_posts(self._get_json(f"{_WP_POST_URL}?id={batch}")):
                if doc["url"] not in seen:
                    seen.add(doc["url"])
                    documents.append(doc)
        return documents

    def _discover_drupal_search(self) -> list[dict[str, Any]]:
        """Read every page of the site's search, then the PDF on each result's page."""
        results: dict[str, str] = {}
        for page in range(MAX_LISTING_PAGES):
            r = self.session.get(f"{self.portal.listing_url}&page={page}", timeout=90)
            r.raise_for_status()
            found = dict(parse_drupal_search(r.text, self.portal.listing_url))
            # Past the end, the site repeats its last page.
            if not found.keys() - results.keys():
                break
            results.update(found)
        documents: list[dict[str, Any]] = []
        for page_url, title in results.items():
            year = _YEAR_RE.search(title)
            if not year or not _DEMAND_GRANT_RE.search(title):
                continue
            r = self.session.get(page_url, timeout=90)
            r.raise_for_status()
            files = {urljoin(page_url, unescape(f)) for f in _BUDGET_FILE_RE.findall(r.text)}
            if not files:
                raise ValueError(f"{page_url}: the page for {title!r} names no PDF")
            for url in sorted(files):
                if all(url != d["url"] for d in documents):
                    documents.append({"title": title, "year": f"{year[1]}-{year[2]}", "url": url})
        return sorted(documents, key=lambda d: (d["year"], d["url"]))

    def discover(self) -> list[dict[str, Any]]:
        if self.portal.template == "wp_json":
            return self._discover_wp_json()
        if self.portal.template == "drupal_search":
            return self._discover_drupal_search()
        try:
            parser = _PARSERS[self.portal.template]
        except KeyError as exc:
            raise ValueError(
                f"unknown template {self.portal.template!r} for portal {self.portal.ministry_code!r}; "
                f"known: {sorted(_PARSERS)}"
            ) from exc
        # Follow same-listing /page/<N>/ pagination (see _pagination_urls) —
        # a single-page fetch silently drops older editions on paginated
        # listings (dolr.gov.in, Codex review PR #42). Bounded by
        # MAX_LISTING_PAGES; a no-op for single-page listings.
        page_urls = [self.portal.listing_url]
        documents: list[dict[str, Any]] = []
        seen: set[str] = set()
        idx = 0
        while idx < len(page_urls) and idx < MAX_LISTING_PAGES:
            url = page_urls[idx]
            idx += 1
            r = self.session.get(url, timeout=60)
            r.raise_for_status()
            for doc in parser(r.text, url):
                if self.portal.demand_grant_titles_only and not _DEMAND_GRANT_RE.search(doc["title"]):
                    continue
                if doc["url"] not in seen:
                    seen.add(doc["url"])
                    documents.append(doc)
            more = (more_document_pages(r.text, url) if self.portal.template == "document_boxes"
                    else _pagination_urls(r.text, self.portal.listing_url))
            for next_url in more:
                if next_url not in page_urls:
                    page_urls.append(next_url)
        return documents

    def _doc_slug(self, doc: dict[str, Any]) -> str:
        """The part of the key that names one document within its year."""
        basename = Path(unquote(urlparse(doc["url"]).path)).name
        # Some sources (e.g. mha.gov.in) publish more than one document per
        # fiscal year (Vol-I, Vol-II A/B) — fold a slug of the source
        # filename into the key so those don't collide.
        doc_slug = re.sub(r"[^a-z0-9]+", "-", Path(basename).stem.lower()).strip("-")
        if self.portal.template == "wp_json":
            # The wp_json site (DST) stores each PDF under a hash that can
            # change on any re-upload, so key and name the record from the
            # document's own title. A year-only title and a longer one for
            # the same year still get different slugs.
            doc_slug = re.sub(r"[^a-z0-9]+", "-", doc["title"].lower()).strip("-") or doc_slug
        return doc_slug

    def _record(self, doc: dict[str, Any], *, status: str) -> dict[str, Any]:
        now = _now_iso()
        doc_slug = self._doc_slug(doc)
        basename = safe_filename_segment(Path(unquote(urlparse(doc["url"]).path)).name)
        if self.portal.template == "wp_json":
            basename = f"{doc_slug}.pdf"
        # "DDG-2014-15.pdf" and "DDG_2014_15.pdf" give one slug, so probe() numbers them.
        if repeat := doc.get("repeat"):
            doc_slug = f"{doc_slug}-{repeat}"
            basename = f"{repeat}_{basename}"
        filename = f"{self.portal.ministry_code}_{doc['year']}_{basename}"
        dest = self.out_dir / self.portal.ministry_code / filename
        return {
            "key": f"MINISTRY_DDG|{self.portal.ministry_code}|{doc['year']}|{doc_slug}",
            "kind": "ministry_ddg_document",
            "record_type": "ministry_ddg_document",
            "source_family": "ministry-ddg",
            "ministry_code": self.portal.ministry_code,
            "ministry_name": self.portal.ministry_name,
            "publisher": self.portal.ministry_name,
            "title": doc["title"],
            "year": doc["year"],
            "filename": filename,
            "dest": str(dest),
            "url": doc["url"],
            "listing_url": self.portal.listing_url,
            "status": status,
            "media_type": "application/pdf",
            "fetched_at": now,
            "probed_at": now,
        }

    def _finalize(self, record: dict[str, Any], dest: Path, body: bytes) -> None:
        note_text_layer(record, dest, body, min_chars=TEXT_LAYER_MIN_CHARS)

    def _attach_wayback(self, record: dict[str, Any]) -> dict[str, Any]:
        """Record the document URL's Wayback state, when asked to."""
        if not self.wayback:
            return record
        return attach_snapshot(record, save=self.wayback_save)

    def download_document(self, doc: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        record = self._record(doc, status="dry_run" if dry_run else "pending")
        if dry_run:
            # A dry run makes no requests of its own and must not make one of
            # the Internet Archive either.
            return record
        dest = Path(record["dest"])
        if dest.exists() and dest.stat().st_size > 1000:
            record["status"] = "skipped_exists"
            self._finalize(record, dest, dest.read_bytes())
            return self._attach_wayback(record)
        r, body = get_capped_response(self.session, doc["url"], timeout=180)
        r.raise_for_status()
        if not body.startswith(b"%PDF"):
            record["status"] = "error"
            record["error"] = "response is not a PDF (WAF interstitial?)"
            return record
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        record["status"] = "downloaded"
        content_type = r.headers.get("Content-Type") if hasattr(r, "headers") else None
        if content_type:
            record["media_type"] = content_type.split(";", 1)[0].strip()
        self._finalize(record, dest, body)
        self._attach_wayback(record)
        if self.sleep:
            time.sleep(self.sleep)
        return record

    def append_manifest(self, record: dict[str, Any]) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        with self.manifest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def probe(self, years: list[str] | None = None, *, dry_run: bool = False) -> list[dict[str, Any]]:
        documents = self.discover()
        if years:
            wanted = set(years)
            documents = [d for d in documents if d["year"] in wanted]
        records: list[dict[str, Any]] = []
        used: dict[tuple[str, str], int] = {}
        for doc in documents:
            name = (doc["year"], self._doc_slug(doc))
            used[name] = used.get(name, 0) + 1
            if used[name] > 1:
                doc = {**doc, "repeat": used[name]}
            try:
                record = self.download_document(doc, dry_run=dry_run)
            except Exception as exc:  # noqa: BLE001 - one file must not lose the rest of the series
                record = self._record(doc, status="error")
                record["error"] = f"{type(exc).__name__}: {exc}"[:500]
            # Written at once, so a run that stops keeps the provenance of what it saved.
            if not dry_run:
                self.append_manifest(record)
            records.append(record)
        return records
