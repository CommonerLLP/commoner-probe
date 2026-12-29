"""The weekly source check: the workflow, its script, and its README section.

The workflow tests read the file as text, so they run without a YAML parser.
"""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOW = _ROOT / ".github" / "workflows" / "source-freshness.yml"
_README = _ROOT / "README.md"
_TABLE = "https://github.com/CommonerLLP/commoner-probe/blob/source-status/SOURCES.md"

_STATUSES = ("fresh", "stale", "broken", "blocked", "down", "unreachable", "geo-fenced")


def _text() -> str:
    return _WORKFLOW.read_text(encoding="utf-8")


def _section(name: str) -> str:
    readme = _README.read_text(encoding="utf-8")
    return readme.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0]


def test_triggers_include_schedule_and_manual_dispatch():
    text = _text()
    assert re.search(r'^on:\n\s+schedule:\n\s+- cron: "30 3 \* \* 1"', text, re.M)
    assert re.search(r"^\s+workflow_dispatch:", text, re.M)


def test_job_timeout_is_90_minutes():
    assert re.search(r"^\s+timeout-minutes: 90$", _text(), re.M)


def test_the_job_can_publish_and_open_issues_and_nothing_else():
    match = re.search(r"^permissions:\n((?:  \S.*\n)+)", _text(), re.M)
    assert match
    assert match.group(1).split("\n")[:-1] == ["  contents: write", "  issues: write"]


def test_a_pull_request_never_starts_the_job():
    # The job holds a token that can write, and a pull request can change the code.
    assert "pull_request" not in _text() and "self-hosted" not in _text()


def test_the_script_never_pushes_to_master():
    script = (_ROOT / "scripts" / "run_source_check.sh").read_text(encoding="utf-8")
    pushes = [line.strip() for line in script.splitlines() if " push " in line and "echo" not in line]
    assert pushes == ['if git -C "$status" push -q origin source-status; then']


def test_readme_documents_source_freshness_statuses():
    section = _section("Source freshness")
    for status in _STATUSES:
        assert f"`{status}`" in section


def test_readme_links_to_the_live_status_table_and_holds_no_copy():
    # PyPI freezes the README at each release, so a copied table goes stale
    # there. The link is absolute because PyPI doesn't resolve relative ones.
    section = _section("Source status")
    assert _TABLE in section
    assert "|---|" not in section


def test_the_old_table_address_points_to_the_new_one():
    # The PyPI page of 0.32.0 links to SOURCES.md on master for good.
    text = (_ROOT / "SOURCES.md").read_text(encoding="utf-8")
    assert _TABLE in text and "|---|" not in text
