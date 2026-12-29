"""Offline contract tests for the Koha public REST API adapter."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from urllib.parse import parse_qs, urlparse

import pytest

from commoner_probe.koha import KohaProbe


def _item(item_id: int, biblio_id: int | None = None) -> dict:
    biblio_id = biblio_id or item_id
    return {
        "item_id": item_id,
        "biblio_id": biblio_id,
        "external_id": f"B{item_id:04d}",
        "callnumber": f"C {item_id}",
        "home_library_id": "MAIN",
        "withdrawn": 0,
        "lost_status": 0,
        "biblio": {
            "biblio_id": biblio_id,
            "title": f"Held title {biblio_id}",
            "publication_year": None,
        },
    }


class FakeResponse:
    def __init__(self, payload, *, status: int = 200, total: int | None = None):
        self.payload = payload
        self.status_code = status
        self.headers = {} if total is None else {"X-Total-Count": str(total)}

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, pages, *, total=0, totals=None, marc=None):
        self.pages = pages
        self.total = total
        self.totals = totals or {}
        self.marc = marc or {}
        self.calls: list[tuple[str, int]] = []

    def get(self, url, **kwargs):
        parsed = urlparse(url)
        if parsed.path.endswith("/public/items"):
            page = int(parse_qs(parsed.query)["_page"][0])
            self.calls.append(("page", page))
            value = self.pages.get(page, [])
            if isinstance(value, BaseException):
                raise value
            if isinstance(value, tuple):
                status, payload = value
            else:
                status, payload = 200, value
            return FakeResponse(
                payload,
                status=status,
                total=self.totals.get(page, self.total),
            )
        biblio_id = int(parsed.path.rsplit("/", 1)[-1])
        self.calls.append(("marc", biblio_id))
        value = self.marc[biblio_id]
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, tuple):
            status, payload = value
        else:
            status, payload = 200, value
        return FakeResponse(payload, status=status)


class CorpusSession:
    """Serve one ordered held-item corpus, sliced by the page size of each request.

    A page index means nothing without a page size. This session slices the same
    corpus for every page size, so a page index means what it means on a real Koha.
    """

    def __init__(self, items, *, marc=None, short=None, fail=()):
        self.items = list(items)
        self.marc = marc or {}
        self.short = short or {}
        self.fail = set(fail)
        self.calls: list[tuple[str, int]] = []

    def get(self, url, **kwargs):
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        if parsed.path.endswith("/public/items"):
            page = int(query["_page"][0])
            per_page = int(query["_per_page"][0])
            self.calls.append(("page", page))
            if page in self.fail:
                return FakeResponse({}, status=500, total=len(self.items))
            start = (page - 1) * per_page
            rows = self.items[start:start + per_page]
            served = self.short.get(page)
            if served is not None:
                rows = rows[:served]
            return FakeResponse(rows, total=len(self.items))
        biblio_id = int(parsed.path.rsplit("/", 1)[-1])
        self.calls.append(("marc", biblio_id))
        return FakeResponse(self.marc[biblio_id])


def _probe(tmp_path, session, *, per_page=2):
    return KohaProbe(
        tmp_path,
        base_url="https://library.example.gov.in",
        portal_name="example-library",
        per_page=per_page,
        sleep=0,
        session=session,
        log=lambda _: None,
    )


def _manifest(tmp_path):
    path = tmp_path / "manifest.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_pagination_terminates_on_short_page_and_emits_each_item_once(tmp_path):
    session = FakeSession(
        {1: [_item(1), _item(2)], 2: [_item(3), _item(4)], 3: [_item(5)]},
        total=100,
    )
    result = _probe(tmp_path, session).probe()

    assert session.calls == [("page", 1), ("page", 2), ("page", 3)]
    assert result.items_added == 5
    assert [row["item_id"] for row in _manifest(tmp_path)] == [1, 2, 3, 4, 5]
    assert all(row["kind"] == "koha_item" for row in result.records)


def test_page_resume_fetches_only_the_unfinished_page(tmp_path):
    first = FakeSession(
        {1: [_item(1), _item(2)], 2: [_item(3), _item(4)], 3: KeyboardInterrupt()},
        total=5,
    )
    with pytest.raises(KeyboardInterrupt):
        _probe(tmp_path, first).probe()

    second = FakeSession(
        {1: [_item(1), _item(2)], 2: [_item(3), _item(4)], 3: [_item(5)]},
        total=5,
    )
    result = _probe(tmp_path, second).probe()

    assert second.calls == [("page", 3)]
    assert result.items_added == 1
    assert len({row["key"] for row in _manifest(tmp_path)}) == 5


def test_failed_page_is_reported_and_does_not_abort_later_pages(tmp_path):
    session = FakeSession(
        {1: [_item(1), _item(2)], 2: (500, {}), 3: []},
        total=3,
        totals={1: 3, 3: 4},
    )
    result = _probe(tmp_path, session).probe()

    assert session.calls == [("page", 1), ("page", 2), ("page", 3)]
    assert result.failed_units[0][0] == "page:2"
    assert result.total_changed
    log = (tmp_path / "probe.log").read_text(encoding="utf-8")
    assert "page 2 failed" in log
    assert "held-item total changed from 3 to 4" in log

    retry = FakeSession({2: [_item(3)]}, total=3)
    recovered = _probe(tmp_path, retry).probe()
    assert retry.calls == [("page", 2)]
    assert recovered.items_added == 1
    assert recovered.failed_units == []


def test_max_records_stops_mid_page_without_duplicate_on_resume(tmp_path):
    pages = {1: [_item(1), _item(2)], 2: [_item(3)]}
    first = _probe(tmp_path, FakeSession(pages, total=3)).probe(max_records=1)
    assert first.truncated
    assert [row["item_id"] for row in _manifest(tmp_path)] == [1]

    second = _probe(tmp_path, FakeSession(pages, total=3)).probe()
    assert second.items_added == 2
    assert [row["item_id"] for row in _manifest(tmp_path)] == [1, 2, 3]
    assert "TRUNCATED" in (tmp_path / "probe.log").read_text(encoding="utf-8")


def test_marc_upgrade_resumes_truncated_enumeration_before_counting_holdings(tmp_path):
    pages = {1: [_item(1, 10), _item(2, 10)], 2: [_item(3, 20)]}
    first = _probe(tmp_path, FakeSession(pages, total=3)).probe(max_records=1)
    assert first.truncated
    assert [row["item_id"] for row in _manifest(tmp_path)] == [1]

    session = FakeSession(
        pages,
        total=3,
        marc={
            10: {"leader": "leader-10", "fields": []},
            20: {"leader": "leader-20", "fields": []},
        },
    )
    result = _probe(tmp_path, session).probe(marc=True)

    assert result.items_added == 2
    items = [row for row in _manifest(tmp_path) if row["kind"] == "koha_item"]
    assert [row["item_id"] for row in items] == [1, 2, 3]
    biblios = [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"]
    assert {row["biblio_id"]: row["holdings_count"] for row in biblios} == {10: 2, 20: 1}
    assert session.calls == [("page", 1), ("page", 2), ("marc", 10), ("marc", 20)]


def test_marc_upgrade_skips_enumeration_and_counts_holdings(tmp_path):
    pages = {1: [_item(1, 10), _item(2, 10)], 2: [_item(3, 20)]}
    _probe(tmp_path, FakeSession(pages, total=3)).probe()

    marc = {
        10: {"leader": "leader-10", "fields": [{"245": {"subfields": [{"a": "Ten"}]}}]},
        20: {"leader": "leader-20", "fields": []},
    }
    session = FakeSession({}, total=3, marc=marc)
    result = _probe(tmp_path, session).probe(marc=True)

    assert session.calls == [("page", 1), ("marc", 10), ("marc", 20)]
    assert result.biblios_added == 2
    biblios = [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"]
    assert {row["biblio_id"]: row["holdings_count"] for row in biblios} == {10: 2, 20: 1}
    assert biblios[0]["marc"] == marc[10]


def test_marc_404_is_reported_and_other_biblios_continue(tmp_path):
    pages = {1: [_item(1, 10), _item(2, 20)] , 2: []}
    _probe(tmp_path, FakeSession(pages, total=2)).probe()
    session = FakeSession(
        {},
        total=2,
        marc={10: {"leader": "ok", "fields": []}, 20: (404, {})},
    )

    result = _probe(tmp_path, session).probe(marc=True)

    assert result.biblios_added == 1
    assert result.failed_units[0][0] == "biblio:20"
    assert any(row["biblio_id"] == 10 for row in result.records)


def test_marc_is_withheld_after_a_failed_item_page(tmp_path):
    session = FakeSession(
        {1: [_item(1, 10), _item(2, 10)], 2: (500, {}), 3: [_item(5, 30)]},
        total=5,
        marc={
            10: {"leader": "leader-10", "fields": []},
            30: {"leader": "leader-30", "fields": []},
        },
    )

    result = _probe(tmp_path, session).probe(marc=True)

    assert result.failed_units[0][0] == "page:2"
    assert [call for call in session.calls if call[0] == "marc"] == []
    assert [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"] == []
    assert result.biblios_added == 0


def test_a_new_page_size_refills_the_hole_a_failed_page_left(tmp_path):
    items = {number: _item(number, 100 if number <= 8 else 200) for number in range(1, 11)}
    wide = FakeSession(
        {1: [items[number] for number in (1, 2, 3, 4)], 2: (500, {}), 3: [items[9], items[10]]},
        total=10,
    )
    first = _probe(tmp_path, wide, per_page=4).probe()
    assert first.failed_units[0][0] == "page:2"

    narrow = {page: [items[page * 2 - 1], items[page * 2]] for page in range(1, 6)}
    narrow[6] = []
    session = FakeSession(
        narrow,
        total=10,
        marc={
            100: {"leader": "leader-100", "fields": []},
            200: {"leader": "leader-200", "fields": []},
        },
    )
    result = _probe(tmp_path, session, per_page=2).probe(marc=True)

    assert result.failed_units == []
    rows = _manifest(tmp_path)
    held = sorted(row["item_id"] for row in rows if row["kind"] == "koha_item")
    assert held == list(range(1, 11))
    biblios = [row for row in rows if row["kind"] == "koha_biblio"]
    assert {row["biblio_id"]: row["holdings_count"] for row in biblios} == {100: 8, 200: 2}


def test_a_page_of_known_items_is_not_read_as_a_short_page(tmp_path):
    items = {number: _item(number, 100 if number <= 8 else 200) for number in range(1, 11)}
    wide = FakeSession(
        {1: [items[number] for number in (1, 2, 3, 4)], 2: (500, {}), 3: [items[9], items[10]]},
        total=10,
    )
    _probe(tmp_path, wide, per_page=4).probe()

    narrow = {page: [items[page * 2 - 1], items[page * 2]] for page in range(1, 6)}
    narrow[6] = []
    truncated = _probe(tmp_path, FakeSession(narrow, total=10), per_page=2).probe(max_records=1)
    assert truncated.truncated

    session = FakeSession(
        narrow,
        total=10,
        marc={
            100: {"leader": "leader-100", "fields": []},
            200: {"leader": "leader-200", "fields": []},
        },
    )
    result = _probe(tmp_path, session, per_page=2).probe(marc=True)

    assert not result.marc_skipped
    rows = _manifest(tmp_path)
    held = sorted(row["item_id"] for row in rows if row["kind"] == "koha_item")
    assert held == list(range(1, 11))
    biblios = [row for row in rows if row["kind"] == "koha_biblio"]
    assert {row["biblio_id"]: row["holdings_count"] for row in biblios} == {100: 8, 200: 2}


def test_marc_is_withheld_when_a_middle_page_comes_up_short(tmp_path):
    items = [_item(number, 100 if number <= 8 else 200) for number in range(1, 12)]
    session = CorpusSession(
        items,
        short={2: 2},
        marc={
            100: {"leader": "leader-100", "fields": []},
            200: {"leader": "leader-200", "fields": []},
        },
    )

    result = _probe(tmp_path, session, per_page=4).probe(marc=True)

    assert result.marc_skipped
    assert [call for call in session.calls if call[0] == "marc"] == []
    assert [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"] == []
    log = (tmp_path / "probe.log").read_text(encoding="utf-8")
    assert "held items on disk: 6" in log
    assert "Live held-item total: 11" in log


def test_marc_upgrade_asks_the_source_and_walks_a_grown_portal(tmp_path):
    items = [_item(number, 100 if number <= 2 else 200) for number in range(1, 4)]
    _probe(tmp_path, CorpusSession(items), per_page=2).probe()
    assert len(_manifest(tmp_path)) == 3

    grown = items + [_item(4, 200), _item(5, 200)]
    marc = {
        100: {"leader": "leader-100", "fields": []},
        200: {"leader": "leader-200", "fields": []},
    }
    session = CorpusSession(grown, marc=marc)
    result = _probe(tmp_path, session, per_page=2).probe(marc=True)

    assert session.calls[0] == ("page", 1)
    assert not result.marc_skipped
    held = sorted(row["item_id"] for row in _manifest(tmp_path) if row["kind"] == "koha_item")
    assert held == [1, 2, 3, 4, 5]
    biblios = [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"]
    assert {row["biblio_id"]: row["holdings_count"] for row in biblios} == {100: 2, 200: 3}

    repeat = CorpusSession(grown, marc=marc)
    again = _probe(tmp_path, repeat, per_page=2).probe(marc=True)

    assert not again.marc_skipped
    assert [call for call in repeat.calls if call[0] == "page"] == [("page", 1)]


def test_a_title_that_gains_a_copy_gets_a_new_row_with_the_new_count(tmp_path):
    items = [_item(1, 100), _item(2, 100), _item(3, 200)]
    marc = {number: {"leader": f"leader-{number}", "fields": []} for number in (100, 200)}
    first = _probe(tmp_path, CorpusSession(items, marc=marc), per_page=2).probe(marc=True)
    assert (first.biblios_added, first.biblios_updated) == (2, 0)

    session = CorpusSession(items + [_item(4, 100)], marc=marc)
    grown = _probe(tmp_path, session, per_page=2).probe(marc=True)

    assert (grown.biblios_added, grown.biblios_updated) == (0, 1)
    assert "1 holdings count(s) updated" in grown.report
    assert [call for call in session.calls if call[0] == "marc"] == [("marc", 100)]
    biblios = [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"]
    assert [(row["biblio_id"], row["holdings_count"]) for row in biblios] == [(100, 2), (200, 1), (100, 3)]

    again = CorpusSession(items + [_item(4, 100)], marc=marc)
    settled = _probe(tmp_path, again, per_page=2).probe(marc=True)
    assert settled.biblios_updated == 0
    assert not [call for call in again.calls if call[0] == "marc"]


def test_a_failed_marc_refresh_keeps_the_old_count_and_stays_retryable(tmp_path):
    items = [_item(1, 100)]
    marc = {100: {"leader": "leader-100", "fields": []}}
    _probe(tmp_path, CorpusSession(items, marc=marc), per_page=2).probe(marc=True)

    grown = items + [_item(2, 100)]
    broken = _probe(tmp_path, CorpusSession(grown, marc={}), per_page=2).probe(marc=True)
    assert [unit for unit, _ in broken.failed_units] == ["biblio:100"]

    _probe(tmp_path, CorpusSession(grown, marc=marc), per_page=2).probe(marc=True)
    biblios = [row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"]
    assert [row["holdings_count"] for row in biblios] == [1, 2]


def test_a_failed_first_page_at_a_new_size_still_sweeps_the_rest(tmp_path):
    items = [_item(number, 100) for number in range(1, 11)]
    _probe(tmp_path, CorpusSession(items), per_page=4).probe(max_records=4)
    assert len(_manifest(tmp_path)) == 4

    session = CorpusSession(items, fail={1})
    result = _probe(tmp_path, session, per_page=2).probe()

    assert result.failed_units[0][0] == "page:1"
    assert session.calls == [("page", page) for page in range(1, 7)]
    held = sorted(row["item_id"] for row in _manifest(tmp_path) if row["kind"] == "koha_item")
    assert held == list(range(1, 11))


def test_marc_resume_fetches_only_unfinished_biblio(tmp_path):
    pages = {1: [_item(1, 10), _item(2, 20)], 2: []}
    _probe(tmp_path, FakeSession(pages, total=2)).probe()
    first = FakeSession(
        {},
        total=2,
        marc={10: {"leader": "ten", "fields": []}, 20: KeyboardInterrupt()},
    )
    with pytest.raises(KeyboardInterrupt):
        _probe(tmp_path, first).probe(marc=True)

    second = FakeSession({}, total=2, marc={20: {"leader": "twenty", "fields": []}})
    result = _probe(tmp_path, second).probe(marc=True)

    assert second.calls == [("page", 1), ("marc", 20)]
    assert result.biblios_added == 1
    assert len([row for row in _manifest(tmp_path) if row["kind"] == "koha_biblio"]) == 2


def test_dry_run_print_shape_writes_nothing(tmp_path):
    rows = [_item(number) for number in range(1, 7)]
    result = _probe(tmp_path, FakeSession({1: rows}, total=6), per_page=10).probe(dry_run=True)

    assert result.dry_run
    assert result.held_items_total_first == 6
    assert result.derived_pages == 1
    assert len(result.records) == 5
    assert list(tmp_path.iterdir()) == []


def test_emit_callback_streams_rows_without_retaining_them(tmp_path):
    emitted = []
    session = FakeSession({1: [_item(1), _item(2)], 2: []}, total=2)
    probe = KohaProbe(
        tmp_path,
        base_url="https://library.example.gov.in",
        portal_name="example-library",
        per_page=2,
        sleep=0,
        session=session,
        log=lambda _: None,
        emit=emitted.append,
    )

    result = probe.probe()

    assert [row["item_id"] for row in emitted] == [1, 2]
    assert result.records == []
    assert result.items_added == 2


def test_schema_and_corpus_readers_cover_both_kinds(tmp_path):
    from commoner_probe import Corpus
    from commoner_probe.validate import validate_corpus

    pages = {1: [_item(1, 10)], 2: []}
    _probe(tmp_path, FakeSession(pages, total=1)).probe()
    _probe(
        tmp_path,
        FakeSession({}, total=1, marc={10: {"leader": "leader", "fields": []}}),
    ).probe(marc=True)

    assert validate_corpus(tmp_path, log=lambda _: None)
    corpus = Corpus(tmp_path)
    assert [row.item_id for row in corpus.manifest_koha_items()] == [1]
    assert [row.biblio_id for row in corpus.manifest_koha_biblios()] == [10]


def test_cli_contract_defaults_and_caps_page_size():
    from commoner_probe.cli import build_parser

    parser = build_parser()
    args = parser.parse_args([
        "koha",
        "--out", "out",
        "--base-url", "https://library.example.gov.in",
        "--portal-name", "example-library",
        "--embed", "holds",
    ])
    assert args.per_page == 1000
    assert args.embed == ["biblio", "holds"]
    with pytest.raises(SystemExit):
        parser.parse_args([
            "koha",
            "--out", "out",
            "--base-url", "https://library.example.gov.in",
            "--portal-name", "example-library",
            "--per-page", "1001",
        ])


def test_cli_keeps_progress_logs_off_the_record_stream(tmp_path, monkeypatch, capsys):
    from commoner_probe import cli
    from commoner_probe import koha as koha_module

    session = FakeSession({1: [_item(1), _item(2)], 2: [_item(3)]}, total=3)
    monkeypatch.setattr(koha_module, "make_session", lambda **kwargs: session)
    args = cli.build_parser().parse_args([
        "koha",
        "--out", str(tmp_path),
        "--base-url", "https://library.example.gov.in",
        "--portal-name", "example-library",
        "--per-page", "2",
        "--sleep", "0",
    ])

    cli.koha_cmd(args)

    parsed = []
    unparsed = []
    for line in capsys.readouterr().out.splitlines():
        try:
            parsed.append(json.loads(line))
        except json.JSONDecodeError:
            unparsed.append(line)

    assert unparsed == []
    assert [row["item_id"] for row in parsed] == [1, 2, 3]


def test_cli_exits_nonzero_when_marc_is_withheld(tmp_path, monkeypatch, capsys):
    from commoner_probe import cli
    from commoner_probe import koha as koha_module

    session = FakeSession(
        {1: [_item(1, 10), _item(2, 10)], 2: [_item(3, 20)]},
        total=3,
        marc={10: {"leader": "leader-10", "fields": []}},
    )
    monkeypatch.setattr(koha_module, "make_session", lambda **kwargs: session)
    args = cli.build_parser().parse_args([
        "koha",
        "--out", str(tmp_path),
        "--base-url", "https://library.example.gov.in",
        "--portal-name", "example-library",
        "--per-page", "2",
        "--sleep", "0",
        "--marc",
        "--max-records", "1",
    ])

    with pytest.raises(SystemExit) as raised:
        cli.koha_cmd(args)

    assert raised.value.code == 1
    assert "SKIPPED --marc" in capsys.readouterr().err


def test_cli_prints_the_run_report_once(tmp_path, monkeypatch, capsys):
    from commoner_probe import cli
    from commoner_probe import koha as koha_module

    session = FakeSession({1: [_item(1), _item(2)], 2: [_item(3)]}, total=3)
    monkeypatch.setattr(koha_module, "make_session", lambda **kwargs: session)
    args = cli.build_parser().parse_args([
        "koha",
        "--out", str(tmp_path),
        "--base-url", "https://library.example.gov.in",
        "--portal-name", "example-library",
        "--per-page", "2",
        "--sleep", "0",
    ])

    cli.koha_cmd(args)

    report = "added 3 held item(s). added 0 held biblio(s)."
    assert capsys.readouterr().err.count(report) == 1


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("COMMONER_LIVE_TESTS") != "1",
    reason="set COMMONER_LIVE_TESTS=1 to run live source checks",
)
def test_live_niti_dry_run_contract(tmp_path):
    probe = KohaProbe(
        tmp_path / "must-not-be-created",
        base_url="https://library.niti.gov.in",
        portal_name="niti-aayog",
        sleep=0,
        log=lambda _: None,
    )
    result = probe.probe(dry_run=True)

    assert result.held_items_total_first is not None
    assert result.held_items_total_first > 0
    assert result.records
    assert result.records[0]["biblio"]["title"]
    assert not (tmp_path / "must-not-be-created").exists()


def test_a_weeded_item_does_not_walk_the_catalogue_again(tmp_path):
    items = [_item(number, 100) for number in range(1, 6)]
    marc = {100: {"leader": "leader-100", "fields": []}}
    _probe(tmp_path, CorpusSession(items)).probe()
    session = CorpusSession(items[:-1], marc=marc)
    assert not _probe(tmp_path, session).probe(marc=True).marc_skipped
    assert [call for call in session.calls if call[0] == "page"] == [("page", 1)]


def test_the_source_total_never_comes_from_the_http_cache(tmp_path):
    class Cached(CorpusSession):
        off = 0

        @contextmanager
        def cache_disabled(self):
            self.off += 1
            yield
            self.off -= 1

        def get(self, url, **kwargs):
            assert self.off or "/public/items" not in url
            return super().get(url, **kwargs)

    result = _probe(tmp_path, Cached([_item(1, 100)], marc={100: {"leader": "x", "fields": []}})).probe(marc=True)
    assert not result.failed_units and not result.marc_skipped
