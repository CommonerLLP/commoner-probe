"""Tests for scripts/source_status.py and scripts/run_source_check.sh."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from tests.conftest import load_script

cs = load_script("check_sources")
st = load_script("source_status")
ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 29)


def entry(status, reason="", since="2026-12-01"):
    return {"status": status, "reason": reason, "since": since}


def place(root, name, last_run="2026-12-28", **sources):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "sources.json").write_text(json.dumps({"geo_fenced": {}, "sources": sources}))
    (folder / "state.json").write_text(json.dumps({"version": 1, "last_run": last_run}))


@pytest.mark.parametrize("us, india, status, only", [
    ("fresh", "fresh", "fresh", ""),
    ("broken", "fresh", "fresh", "India"),
    ("fresh", "unreachable", "fresh", "US"),
    ("unreachable", "broken", "broken", ""),
    ("broken", "blocked", "blocked", ""),  # India is where the source should work
])
def test_one_status_from_two_places(us, india, status, only):
    got = st.combine({"us": {"a": entry(us, "x")}, "india": {"a": entry(india, "y")}})["a"]
    assert (got["status"], got["only_from"]) == (status, only)
    assert got["places"] == {"India": india, "US": us}


def test_a_source_that_one_place_reads_says_what_the_other_saw():
    got = st.combine({"us": {"a": entry("blocked", "HTTP 403")}, "india": {"a": entry("fresh")}})["a"]
    assert got["reason"] == "From the US: blocked. HTTP 403"


def test_a_source_known_to_one_place_is_not_marked_as_only_there():
    assert st.combine({"us": {"a": entry("fresh")}, "india": {}})["a"]["only_from"] == ""


def test_an_old_check_is_dated_but_not_used(tmp_path):
    place(tmp_path, "us", a=entry("fresh"))
    place(tmp_path, "india", last_run="2026-11-01", a=entry("broken"))
    places, checked = st.read_places(tmp_path, TODAY)
    assert list(places) == ["us"]
    text = st.render(st.combine(places), checked, [], TODAY)
    assert "India: 2026-11-01 (too old, not used). US: 2026-12-28." in text


def test_a_place_that_never_ran_says_so(tmp_path):
    place(tmp_path, "us", a=entry("fresh"))
    places, checked = st.read_places(tmp_path, TODAY)
    assert "India: never" in st.render(st.combine(places), checked, [], TODAY)


def test_the_table_puts_trouble_first_and_escapes_pipes():
    sources = [cs.Source(id=i, label=f"L{i}", host="h", fetch=list, required=()) for i in "ab"]
    text = st.render(st.combine({"us": {"a": entry("fresh"), "b": entry("broken", "x | y")}}),
                     {"us": "2026-12-28"}, sources, TODAY)
    assert text.index("| Lb |") < text.index("| La |")
    assert "x \\| y" in text


class GitHub:
    def __init__(self, *titles):
        self.titles, self.calls = titles, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("issue", "list"):
            return json.dumps([{"number": n, "title": t} for n, t in enumerate(self.titles, 1)])
        return ""

    def of(self, action):
        return [c for c in self.calls if c[:2] == ("issue", action)]


def test_one_issue_for_each_broken_source_and_none_twice():
    gh = GitHub("Source broken: old", "Source broken: back", "A person's own issue")
    combined = {"old": entry("broken"), "new": entry("broken", "`x` @someone"),
                "back": entry("fresh"), "shut": entry("blocked")}
    assert st.sync_issues(combined, {"new": "New source"}, gh) == ["opened new", "closed back"]
    (created,), (closed,) = gh.of("create"), gh.of("close")
    assert "Source broken: new" in created
    assert "```\n'x' @someone\n```" in created[created.index("--body") + 1]
    assert closed[2] == "2" and "`fresh`" in closed[4]


def test_an_issue_closes_when_its_source_leaves_the_registry():
    gh = GitHub("Source broken: gone")
    assert st.sync_issues({"a": entry("fresh")}, {}, gh) == ["closed gone"]


@pytest.mark.parametrize("status", ["down", "unreachable", "blocked", "geo_fenced"])
def test_an_issue_stays_open_while_its_source_cannot_be_read(status):
    assert st.sync_issues({"a": entry(status)}, {}, GitHub("Source broken: a")) == []


def test_an_issue_stays_open_when_no_check_covers_its_source():
    assert st.sync_issues({}, {"a": "A source"}, GitHub("Source broken: a")) == []


def test_many_new_failures_at_once_open_nothing():
    gh = GitHub()
    with pytest.raises(SystemExit, match="points to the checker"):
        st.sync_issues({str(n): entry("broken") for n in range(11)}, {}, gh)
    assert not gh.of("create")


# -- The script that runs a check and publishes it ----------------------------

FAKE_CHECK = """
import argparse, json, os, pathlib, subprocess
p = argparse.ArgumentParser()
for name in ("--state", "--sources-json", "--summary", "--only"): p.add_argument(name, type=pathlib.Path)
a = p.parse_args()
if os.environ.get("FAKE_EXIT"): raise SystemExit(int(os.environ["FAKE_EXIT"]))
a.state.write_text(json.dumps({"last_run": __import__("datetime").date.today().isoformat()}))
a.sources_json.write_text(json.dumps({"geo_fenced": {}, "sources": {"x": {"status": os.environ["FAKE"]}}}))
if os.environ.get("RIVAL"): subprocess.run(os.environ["RIVAL"], shell=True, check=True)
"""
FAKE_COMBINE = """
import json, pathlib, sys
root = pathlib.Path(sys.argv[2])
found = {p.parent.name: json.loads(p.read_text())["sources"]["x"]["status"] for p in root.glob("*/sources.json")}
(root / "SOURCES.md").write_text(json.dumps(found, sort_keys=True))
"""


@pytest.fixture
def publish(tmp_path):
    def git(*args, cwd=tmp_path):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    remote, code = tmp_path / "remote.git", tmp_path / "code"
    git("init", "-q", "--bare", "-b", "master", str(remote))
    git("init", "-q", "-b", "master", str(code))
    (code / "scripts").mkdir()
    (code / "scripts" / "check_sources.py").write_text(FAKE_CHECK)
    (code / "scripts" / "source_status.py").write_text(FAKE_COMBINE)
    git("add", "-A", cwd=code)
    git("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "core.hooksPath=/dev/null",
        "commit", "-q", "-m", "code", cwd=code)
    git("push", "-q", str(remote), "master", cwd=code)

    def run(where, status, **env):
        return subprocess.run(
            ["bash", str(ROOT / "scripts" / "run_source_check.sh"), where], capture_output=True, text=True,
            env={**os.environ, "PYTHON": sys.executable, "REMOTE": f"file://{remote}", "FAKE": status, **env})

    run.show = lambda *args: git("--git-dir", str(remote), *args)
    return run


def test_each_place_keeps_its_folder_and_no_person_is_named(publish):
    assert publish("us", "broken").returncode == 0
    assert publish("india", "fresh").returncode == 0
    assert json.loads(publish.show("show", "source-status:SOURCES.md")) == {"india": "fresh", "us": "broken"}
    assert set(publish.show("log", "--format=%an %ae %cn", "source-status").splitlines()) == {
        "commoner-probe source check noreply@users.noreply.github.com commoner-probe source check"}
    assert publish.show("rev-list", "--count", "master").strip() == "1"


def test_a_result_published_during_the_check_is_kept(publish, tmp_path):
    publish("us", "stale")
    rival = (f"env -u RIVAL FAKE=broken bash {ROOT}/scripts/run_source_check.sh india")
    done = publish("us", "fresh", RIVAL=rival)
    assert done.returncode == 0, done.stderr
    assert "push 1 was refused" in done.stderr
    assert json.loads(publish.show("show", "source-status:SOURCES.md")) == {"india": "broken", "us": "fresh"}


def test_an_untrusted_run_publishes_nothing(publish):
    assert publish("us", "fresh", FAKE_EXIT="2").returncode == 2
    assert "source-status" not in publish.show("branch", "--list")


def test_a_place_must_be_named(publish):
    assert publish("mars", "fresh").returncode == 1


def test_a_failed_question_about_the_branch_publishes_nothing(publish, tmp_path):
    publish("us", "stale")
    before = publish.show("rev-parse", "source-status")
    real = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "git"
    fake.write_text(f'#!/bin/sh\n[ "$1" = ls-remote ] && exit 128\nexec {real} "$@"\n')
    fake.chmod(0o755)
    done = publish("us", "fresh", PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    assert done.returncode == 1 and "exit code 128" in done.stderr
    assert publish.show("rev-parse", "source-status") == before
