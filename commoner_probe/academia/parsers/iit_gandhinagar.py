# SPDX-License-Identifier: MIT
"""Dedicated parser for IIT Gandhinagar recruitment pages.

The careers page (iitgn.ac.in/careers) lists the disciplines that take faculty, as a
pipe-separated block, and links to a separate Professor of Practice page. This parser
gives one faculty ad per discipline and one ad for Professor of Practice.

Any other page falls back to the generic parser.
"""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .._common import stable_id
from ..ad_factory import make_ad
from ..pdf_text import read_closing_date

_PIPE_DEPT_RE = re.compile(
    r"(?:Disciplines?|Areas?|Departments?|Centers?)\s+((?:[A-Za-z &]+\s*\|\s*)+[A-Za-z &]+)",
    re.I,
)

# The live page's pipe-delimited list has no closing terminator, so the
# regex's final (non-repeated) segment can bleed into trailing nav-menu
# text; and a section sub-heading ("Interdisciplinary Centers") is
# sometimes glued onto a department name with no separating pipe at all.
# Neither is discoverable from the regex alone — both were only found by
# running against the live page, not any synthetic fixture — so split on
# these known noise phrases as a post-processing pass.
_DEPT_NOISE_RE = re.compile(
    r"\b(?:find out more|apply now|interdisciplinary centers?)\b", re.I,
)
_EXCERPT_CHARS = 700
_MAX_DEPT_WORDS = 6  # longest real name observed is 4 words; leaves headroom


def _split_department_segment(raw: str, *, is_last: bool) -> list[str]:
    """Split one pipe-delimited segment on embedded noise, dropping garbage.

    Non-last segments are still pipe-bounded on both sides, so content on
    *either* side of an embedded noise phrase (e.g. a sub-heading) may be a
    real department name — keep both. The last segment has no closing pipe,
    so once a noise phrase appears, everything from there on is presumed
    nav-menu chrome and discarded — keep only what precedes it.
    """
    pieces = _DEPT_NOISE_RE.split(raw)
    if is_last:
        pieces = pieces[:1]
    names = []
    for piece in pieces:
        name = piece.strip(" |")
        if name and len(name.split()) <= _MAX_DEPT_WORDS:
            names.append(name)
    return names


def _extract_departments(text: str) -> list[str]:
    m = _PIPE_DEPT_RE.search(text)
    if not m:
        return []
    raw_segments = m.group(1).split("|")
    depts: list[str] = []
    for i, raw in enumerate(raw_segments):
        depts.extend(_split_department_segment(raw, is_last=(i == len(raw_segments) - 1)))
    return depts if len(depts) >= 3 else []


def _pop_ad(url: str, listing_url: str, fetched_at: Any, text: str | None) -> dict:
    closing, closing_status = read_closing_date(text)
    return make_ad(
        id=stable_id("iitgn-pop"),
        title="Professor of Practice",
        original_url=url,
        snapshot_fetched_at=fetched_at,
        post_type="Faculty",
        closing_date=closing,
        closing_date_status=closing_status,
        parse_confidence=0.6,
        raw_text_excerpt=text[:_EXCERPT_CHARS] if text else None,
        apply_url=url,
        info_url=listing_url,
    )


def _plain(node: Any) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True))


def _links(node: Any, url: str) -> dict[str, str]:
    """The first link with each text."""
    links: dict[str, str] = {}
    for a in node.find_all("a", href=True):
        links.setdefault(_plain(a).lower(), urljoin(url, a["href"]))
    return links


def _faculty_block(soup: Any, depts: list[str]) -> Any:
    """The part of the page that holds the disciplines and their own links.

    The page also lists other posts, whose links and dates are not for these ads.
    """
    block = soup
    for node in soup.find_all(True):  # parents come before children
        if len(_extract_departments(_plain(node))) >= len(depts):
            block = node
    # The links can sit beside the list. Stop before a part that holds a second set.
    while block.parent is not None and not {"apply now", "find out more"} & set(_links(block, "")):
        texts = [_plain(a).lower() for a in block.parent.find_all("a", href=True)]
        if texts.count("apply now") > 1 or texts.count("find out more") > 1:
            break
        block = block.parent
    return block


def parse(html: str, url: str, fetched_at: Any, pdf: Callable | None = None) -> list[dict]:
    from bs4 import BeautifulSoup  # lazy: bs4 is the `academia` extra

    soup = BeautifulSoup(html, "html.parser")
    page_text = _plain(soup)
    if urlsplit(url).path.rstrip("/").endswith("/careers/pop"):
        return [_pop_ad(url, url, fetched_at, page_text)]

    depts = _extract_departments(page_text)
    if not depts:
        from .generic import parse as generic_parse
        return generic_parse(html, url, fetched_at, pdf)

    block = _faculty_block(soup, depts)
    links = _links(block, url)
    closing, closing_status = read_closing_date(_plain(block))
    start = _PIPE_DEPT_RE.search(page_text).start()
    ads = [
        make_ad(
            id=stable_id("iitgn-faculty", dept),
            title=f"Faculty — {dept}",
            original_url=url,
            snapshot_fetched_at=fetched_at,
            department=dept,
            post_type="Faculty",
            closing_date=closing,
            closing_date_status=closing_status,
            parse_confidence=0.6,
            raw_text_excerpt=page_text[start:start + _EXCERPT_CHARS],
            apply_url=links.get("apply now", url),
            info_url=links.get("find out more", url),
        )
        for dept in depts
    ]
    pop_url = _links(soup, url).get("professor of practice")
    if pop_url:
        ads.append(_pop_ad(pop_url, url, fetched_at, None))
    return ads
