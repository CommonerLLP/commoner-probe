# SPDX-License-Identifier: MIT
"""Say when an advertisement names an institution other than its host.

IISc Bangalore hosts an advertisement for the Director of IISER Bhopal, most likely
because it chairs the search. The host is right and says nothing about the employer.
This module reports the other name. It never changes the host.

Only an exact ``name`` or ``short_name`` from the registry counts. A wrong id is a
wrong public claim about a named institution, so any doubt gives ``unresolved``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import unquote, urlparse

#: Groups of institutes. "IISER" with no city names an institution, but not which one.
_FAMILIES = {
    "iiser": ("iiser", "indian institute of science education and research"),
    "iisc": ("iisc", "indian institute of science"),
    "iiit": ("iiit", "indian institute of information technology",
             "international institute of information technology"),
    "iit": ("iit", "indian institute of technology"),
    "iim": ("iim", "indian institute of management"),
    "nit": ("national institute of technology",),
}
_FAMILY_OF = {form: family for family, forms in _FAMILIES.items() for form in forms}
_FAMILY_RE = re.compile(r"\b(" + "|".join(sorted(_FAMILY_OF, key=len, reverse=True)) + r")\b", re.IGNORECASE)


def _words(text: str) -> str:
    """Words and single spaces only, so "IIT-Bombay" and "IIT, Bombay" are the same."""
    return " ".join(re.sub(r"[\W_]+", " ", text.replace("&", " and ")).split())


def _take_names(text: str, registry: Iterable[dict]) -> tuple[set[str], str]:
    """The ids that *text* names, and the text without those names.

    The longest name goes first. "Indian Institute of Technology (BHU) Varanasi" also
    holds "BHU Varanasi", which is a different institution.
    """
    aliases = {(_words(inst[field]), inst["id"])
               for inst in registry for field in ("name", "short_name") if inst.get(field)}
    found: set[str] = set()
    text = _words(text)
    for alias, inst_id in sorted(aliases, key=lambda a: (-len(a[0]), a)):
        # "FLAME" and "Krea" are also ordinary words, so one word must match its capitals.
        flags = re.IGNORECASE if " " in alias else 0
        text, count = re.subn(rf"\b{re.escape(alias)}\b", "|", text, flags=flags)
        if count:
            found.add(inst_id)
    return found, text


def named_institution(
    host: dict, registry: list[dict], *, title: str, url: str, document: str | None
) -> tuple[str | None, str]:
    """``(id, status)`` for one advertisement.

    *document* is the text of the PDF, or None when nobody read it. The status is
    ``differs`` with an id, ``unresolved``, ``host`` or ``not_examined``.
    """
    label = f"{title} | {unquote(urlparse(url).path)}"
    named, rest = _take_names(label, registry)
    families = {_FAMILY_OF[m.lower()] for m in _FAMILY_RE.findall(rest)}
    if document:
        named |= _take_names(document, registry)[0]
    others = named - {host["id"]}
    known = [inst for inst in registry if inst["id"] in named] + [host]
    explained = {_FAMILY_OF[m.lower()] for inst in known
                 for m in _FAMILY_RE.findall(_words(f"{inst.get('name')} | {inst.get('short_name')}"))}
    if len(others) > 1 or families - explained:
        return None, "unresolved"
    if others:
        return others.pop(), "differs"
    return None, "host" if document else "not_examined"
