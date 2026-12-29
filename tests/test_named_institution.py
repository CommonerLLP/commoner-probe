# SPDX-License-Identifier: MIT
"""An advertisement that names an institution other than its host."""

from __future__ import annotations

import pytest

from commoner_probe.academia.named_institution import named_institution
from commoner_probe.academia.registry import load_registry

REGISTRY = load_registry()
IISER_TITLE = "Appointment of Director of Indian Institute of Science Education & Research (IISER)"
IISER_URL = "https://iisc.ac.in/wp-content/uploads/2026/07/Advertisement-for-the-post-of-Director-at-IISER-Bhopal.pdf"


def ask(host, title="Faculty positions", url="https://x.ac.in/advt.pdf", document=None):
    inst = next(i for i in REGISTRY if i["id"] == host)
    return named_institution(inst, REGISTRY, title=title, url=url, document=document)


@pytest.mark.parametrize("host, kwargs, expected", [
    # The record that showed the fault. Its parser never opens the PDF.
    ("iisc-bangalore", {"title": IISER_TITLE, "url": IISER_URL}, ("iiser-bhopal", "differs")),
    # The family with no city is not enough to name one.
    ("iisc-bangalore", {"title": IISER_TITLE}, (None, "unresolved")),
    ("iit-delhi", {"title": "Director, National Institute of Technology"}, (None, "unresolved")),
    # Its own name, in the title and in the document.
    ("iiser-berhampur", {"title": "Faculty, IISER Berhampur", "document": "IISER, Berhampur invites"}, (None, "host")),
    ("iiser-berhampur", {"title": "Faculty at IISER", "document": "Apply now"}, (None, "host")),
    ("iisc-bangalore", {"document": "Indian Institute of Science invites"}, (None, "host")),
    # Nobody read a document, so nothing is known.
    ("iiser-berhampur", {"title": "Faculty, IISER Berhampur"}, (None, "not_examined")),
    # Two others.
    ("iit-goa", {"document": "a panel from IIT Bombay and IIT Madras"}, (None, "unresolved")),
    ("iit-goa", {"document": "the campus of IIT  Bombay"}, ("iit-bombay", "differs")),
    # One name inside another, and an ordinary word that is also a name.
    ("iit-delhi", {"document": "Indian Institute of Technology (BHU), Varanasi"}, ("iit-varanasi-bhu", "differs")),
    ("iit-delhi", {"document": "IIIT Delhi"}, ("iiit-delhi", "differs")),
    ("iit-delhi", {"document": "a flame photometer"}, (None, "host")),
])
def test_status(host, kwargs, expected):
    assert ask(host, **kwargs) == expected


def test_every_institution_reads_its_own_name_as_the_host():
    for inst in REGISTRY:
        for name in (inst["name"], inst["short_name"]):
            assert ask(inst["id"], title=name, document=name) == (None, "host"), name


def test_every_institution_is_found_by_another_host():
    for inst in REGISTRY:
        host = "iit-delhi" if inst["id"] != "iit-delhi" else "iit-bombay"
        for name in (inst["name"], inst["short_name"]):
            assert ask(host, document=name) == (inst["id"], "differs"), name
