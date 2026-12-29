# SPDX-License-Identifier: MIT
"""IIT Kanpur department-wise rolling-recruitment parser.

Targets the DOFA "department-wise vacancies and area of specialization" page. Each
academic unit is an accordion: a button with its name and a panel with the areas
sought. HTML only (IIT-K publishes the area descriptions inline, no PDF). A page
without accordions is searched for the department names below, and for no others.

Probe-native port of the origin project's scraper/parsers/iit_kanpur.py.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from .._common import PLACEHOLDER_INSTITUTION_ID, iso, stable_id
from ..pdf_text import read_closing_date

_DEPT_EXCERPT_MAX_CHARS = 4000  # origin IIT_KANPUR_DEPT_EXCERPT_MAX_CHARS

KNOWN_DEPTS = {
    "Aerospace Engineering",
    "Biological Sciences and Bioengineering",
    "Chemical Engineering",
    "Chemistry",
    "Civil Engineering",
    "Cognitive Science",
    "Computer Science and Engineering",
    "Earth Sciences",
    "Economic Sciences",
    "Electrical Engineering",
    "Humanities and Social Sciences",
    "Industrial and Management Engineering",
    "Materials Science and Engineering",
    "Mathematics and Statistics",
    "Mechanical Engineering",
    "Mechanics, Aerodynamics & Astrodynamics",
    "Nuclear Engineering and Technology",
    "Physics",
    "Statistics and Mathematics",
    "Sustainable Energy Engineering",
    "Photonics Science and Engineering",
    "Materials Science Programme",
    "Design Programme",
    "Environmental Science and Engineering",
    "Centre for Lasers and Photonics",
    "Centre for Mechatronics",
    "School of Medical Research and Technology",
    "Kotak School of Sustainability",
}

_KNOWN_DEPT_PATTERNS: list[tuple[str, re.Pattern]] = [
    (dept, re.compile(rf"\b{re.escape(dept)}\s*:\s+", re.I)) for dept in KNOWN_DEPTS
]

def _excerpt(body: str) -> str:
    if len(body) > _DEPT_EXCERPT_MAX_CHARS:
        return body[:_DEPT_EXCERPT_MAX_CHARS].rsplit(" ", 1)[0] + "…"
    return body


def _accordion_blocks(soup: Any) -> list[tuple[str, str]]:
    blocks = []
    for button in soup.select("button.accordeon"):
        name = _text(button).rstrip(": ")
        panel = button.find_next_sibling(class_="acc_panel")
        if name:
            blocks.append((name, _text(panel) if panel else ""))
    return blocks


def _extract_dept_blocks(plain: str) -> list[tuple[str, str]]:
    found = [(m.start(), m.end(), dept) for dept, pat in _KNOWN_DEPT_PATTERNS
             if (m := pat.search(plain))]
    found.sort()
    ends = [start for start, _, _ in found[1:]] + [len(plain)]
    return [(dept, plain[body:end].strip())
            for (_, body, dept), end in zip(found, ends)]


def _text(node: Any) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True))


def parse(html: str, url: str, fetched_at: Any, pdf: Callable | None = None) -> list[dict]:
    from bs4 import BeautifulSoup  # lazy: bs4 is the `academia` extra

    soup = BeautifulSoup(html, "html.parser")
    plain = _text(soup)
    blocks = _accordion_blocks(soup) or _extract_dept_blocks(plain)
    # A date in one unit's own text is for that unit. A date outside them is for all.
    shared = plain
    for _, body in blocks:
        shared = shared.replace(body, " ", 1) if body else shared
    shared_date = read_closing_date(shared)
    out: list[dict] = []
    for dept, body in blocks:
        own_date = read_closing_date(body)
        closing, closing_status = own_date if own_date[0] or own_date[1] == "rolling" else shared_date
        out.append({
            "id": stable_id("iit-kanpur", dept),
            "institution_id": PLACEHOLDER_INSTITUTION_ID,
            "ad_number": None,
            "title": f"Faculty — {dept}",
            "department": dept,
            "discipline": dept,
            "post_type": "Faculty",
            "contract_status": "TenureTrack",
            "category_breakdown": None,
            "number_of_posts": None,
            "pay_scale": None,
            "publication_date": None,
            "closing_date": closing,
            "closing_date_status": closing_status,
            "original_url": url,
            "snapshot_fetched_at": iso(fetched_at),
            "parse_confidence": 0.7,
            "raw_text_excerpt": _excerpt(body) or None,
            "apply_url": "https://iitk.ac.in/dofa/online-application-form",
            "info_url": url,
            "publications_required": None,
            "unit_eligibility": None,
            "pdf_path": None,
            "pdf_parsed": False,
        })
    return out
