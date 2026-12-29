# SPDX-License-Identifier: MIT
"""Parser for IIM-style recruitment pages (one PDF per discrete call).

Most IIMs post one PDF per discrete faculty call (or keep a permanent "apply
year-round" page). We treat each faculty-recruitment-tagged PDF on the careers
page as one ad, pulling deadline / publications / reservation counts from the
PDF text. Some sites link each advertisement to an HTML page instead; each such
same-site, non-menu link is one ad too, without PDF fields. If neither is found,
emit one rolling-stub so the IIM is still visible.

Probe-native port of the origin project's scraper/parsers/iim_recruit.py. PDF fetching
+ text extraction is injected via the ``pdf`` callable (provided by the probe in
download mode; ``None`` skips PDF work, e.g. ``--no-download`` / dry-run).
"""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .._common import PLACEHOLDER_INSTITUTION_ID, iso, stable_id
from ..pdf_text import (
    find_category_breakdown,
    find_publications,
    find_rolling,
    read_closing_date,
)
from .generic import CLOSING_HINTS, DATE_RE, _to_iso
from .parser_utils import classify_document, in_site_chrome

RECRUIT_RE = re.compile(
    r"\bfaculty[\s/_-]+(?:recruit|position|opening|hiring|advert|search|job|vacanc|appointment)\w*"
    r"|\btenure[- ]track\s+faculty"
    r"|\bprofessor\b"
    r"|\brecruitment\s+in\s+\w+\s+area",
    re.I,
)
SKIP_RE = re.compile(
    r"(recruiters?\s+guide|placement|brochure|prospectus|hr\s+policy|admission|"
    r"non[- _]teaching|non[- _]faculty|technical\s+staff|administrative\s+staff|"
    r"research\s+assistant|field\s+investigator)",
    re.I,
)

# An HTML detail page is matched on its link TEXT only, and more strictly than
# a PDF: IIM sites link faculty profiles ("Professor of Marketing") and the
# word "online" to recruitment URLs.
HTML_AD_RE = re.compile(
    r"\bfaculty[\s/_-]+(?:recruit|position|opening|hiring|advert|search|vacanc)\w*"
    r"|\b(?:assistant|associate)\s+professors?\b",
    re.I,
)

_MAX_PDF_CANDIDATES = 6  # origin IIM_MAX_PDF_CANDIDATES
_EXCERPT_MAX_CHARS = 700  # origin IIM_PDF_EXCERPT_MAX_CHARS


def parse(html: str, url: str, fetched_at: Any, pdf: Callable | None = None) -> list[dict]:
    from bs4 import BeautifulSoup  # lazy: bs4 is the `academia` extra

    soup = BeautifulSoup(html, "html.parser")

    candidates: list[tuple[str, str]] = []  # (absolute_url, anchor_text)
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if ".pdf" not in href.lower():
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        haystack = href + " " + text
        if SKIP_RE.search(haystack) or not RECRUIT_RE.search(haystack):
            continue
        candidates.append((urljoin(url, href), text or href.rsplit("/", 1)[-1]))

    seen, deduped = set(), []
    for u, t in candidates:
        if u in seen:
            continue
        seen.add(u)
        deduped.append((u, t))

    out: list[dict] = []
    for pdf_url, anchor_text in deduped[:_MAX_PDF_CANDIDATES]:
        excerpt: str | None = None
        deadline_iso: str | None = None
        deadline_status = "not_examined"
        publications: str | None = None
        category_breakdown: dict | None = None
        pdf_path: str | None = None
        pdf_parsed = False

        if pdf is not None:
            pdf_path, text = pdf.pdf_text(pdf_url)
            if text and text.strip():
                pdf_parsed = True
                joined = re.sub(r"\s+", " ", text).strip()
                excerpt = (joined[:_EXCERPT_MAX_CHARS] + "…") if len(joined) > _EXCERPT_MAX_CHARS else joined
                deadline_iso, deadline_status = read_closing_date(text)
                publications = find_publications(text)
                category_breakdown = find_category_breakdown(text)

        title = re.sub(r"\s+", " ", anchor_text.strip() or "Faculty position")[:160]
        out.append({
            "id": stable_id("iim", url, pdf_url),
            "institution_id": PLACEHOLDER_INSTITUTION_ID,
            "ad_number": None,
            "title": title,
            "department": None,
            "discipline": None,
            "post_type": "Faculty",
            "contract_status": "Unknown",
            "category_breakdown": category_breakdown,
            "number_of_posts": (sum(category_breakdown.values()) if category_breakdown else None),
            "pay_scale": None,
            "publication_date": None,
            "closing_date": deadline_iso,
            "closing_date_status": deadline_status,
            "original_url": pdf_url,
            "snapshot_fetched_at": iso(fetched_at),
            "parse_confidence": 0.6,
            "raw_text_excerpt": excerpt,
            "apply_url": pdf_url,
            "info_url": url,
            "publications_required": publications,
            "unit_eligibility": None,
            "pdf_path": pdf_path,
            "pdf_parsed": pdf_parsed,
        })

    site = _site(url)
    seen_html: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if ".pdf" in href.lower() or href.startswith(("#", "javascript:", "mailto:")):
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        page_url = urljoin(url, href)
        if (
            not HTML_AD_RE.search(text)
            or SKIP_RE.search(text)
            or _site(page_url) != site
            or page_url in seen_html
            or in_site_chrome(a)
        ):
            continue
        seen_html.add(page_url)
        title = text[:160]
        publication_date, closing_date = _row_dates(a)
        out.append({
            "id": stable_id("iim-html", url, page_url),
            "institution_id": PLACEHOLDER_INSTITUTION_ID,
            "ad_number": None,
            "title": title,
            "department": None,
            "discipline": None,
            "post_type": "Faculty",
            "contract_status": "Unknown",
            "category_breakdown": None,
            "number_of_posts": None,
            "pay_scale": None,
            "publication_date": publication_date,
            "closing_date": closing_date,
            "document_class": classify_document(title, page_url),
            "original_url": page_url,
            "snapshot_fetched_at": iso(fetched_at),
            "parse_confidence": 0.5,
            "raw_text_excerpt": None,
            "apply_url": page_url,
            "info_url": url,
            "publications_required": None,
            "unit_eligibility": None,
            "pdf_path": None,
            "pdf_parsed": False,
        })

    if not out:
        # A date on this page belongs to some other notice, so only the wording counts.
        rolling = find_rolling(soup.get_text(" ", strip=True))
        out.append({
            "id": stable_id("iim-stub", url),
            "institution_id": PLACEHOLDER_INSTITUTION_ID,
            "ad_number": None,
            "title": "Rolling faculty recruitment (no discrete area postings)",
            "department": None,
            "discipline": None,
            "post_type": "Faculty",
            "contract_status": "Unknown",
            "category_breakdown": None,
            "number_of_posts": None,
            "pay_scale": None,
            "publication_date": None,
            "closing_date": None,
            "closing_date_status": "rolling" if rolling else "not_found",
            "original_url": url,
            "snapshot_fetched_at": iso(fetched_at),
            "parse_confidence": 0.5,
            "raw_text_excerpt": (
                "No discrete faculty postings found on the careers page. Most IIMs route "
                "applications through internal channels; check the listing page directly."
            ),
            "apply_url": url,
            "info_url": url,
            "publications_required": None,
            "unit_eligibility": None,
            "pdf_path": None,
            "pdf_parsed": False,
            "rolling_stub": True,
        })
    return out


def _site(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


def _row_dates(a: Any) -> tuple[str | None, str | None]:
    """(publication, closing) from the table row or list item holding the link.

    A date after deadline wording ("Last date") closes the ad. Any other date
    is when it was posted: IIM Ranchi prints "7 Sep 2026" beside a link it
    still marks New. A row longer than a few lines is a page section, not a
    row, so it is not read.
    """
    row = a.find_parent(["tr", "li"])
    text = re.sub(r"\s+", " ", row.get_text(" ", strip=True)) if row else ""
    if len(text) > 400:
        return None, None
    published = closing = None
    for m in DATE_RE.finditer(text):
        iso_date = _to_iso(*m.groups())
        if iso_date is None:
            continue
        if CLOSING_HINTS.search(text[max(0, m.start() - 60): m.start()]):
            closing = closing or iso_date
        else:
            published = published or iso_date
    return published, closing
