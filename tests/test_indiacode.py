"""Offline unit tests for commoner_probe.statute_dspace.

The site moved in 2026. The parser fixtures are pages of the old site, and the
probe tests use a fake of the new site's REST API.

The parser fixtures reproduce the exact quirks observed on live indiacode.nic.in pages
(verified 2026-07 against the West Bengal Public Libraries Act, 1979,
handle 14547): unclosed ``<tr>`` tags in the subordinate-legislation modal
tables, and a trailing space before the closing quote in ``ViewFileUploaded``
href values. No network.
"""

from __future__ import annotations

import json
import re

import pytest

from commoner_probe import dspace_rest, schemas
from commoner_probe.statute_dspace import (
    STATE_HANDLES,
    IndiaCodeProbe,
    file_languages,
    parse_act_metadata,
    parse_act_pdf_url,
    parse_browse_page,
    parse_subordinate_rows,
)

jsonschema = pytest.importorskip("jsonschema")

ACT_DETAIL_HTML = """
<html><body>
<a data-toggle="tooltip" href="/bitstream/123456789/14547/1/1979-39.pdf">PDF</a>
<table class="table itemDisplayTable">
<tr><td class="metadataFieldLabel">Act ID:&nbsp;</td><td class="metadataFieldValue">197939</td></tr>
<tr><td class="metadataFieldLabel">Act Number:&nbsp;</td><td class="metadataFieldValue">39</td></tr>
<tr><td class="metadataFieldLabel">Enactment Date:&nbsp;</td><td class="metadataFieldValue">1980-01-07</td></tr>
<tr><td class="metadataFieldLabel">Act Year:&nbsp;</td><td class="metadataFieldValue">1979</td></tr>
<tr><td class="metadataFieldLabel">Short Title:&nbsp;</td><td id="short_title" class="metadataFieldValue">The West Bengal Public Libraries Act, 1979</td></tr>
<tr><td class="metadataFieldLabel">Department:&nbsp;</td><td class="metadataFieldValue">Law Department</td></tr>
<tr><td class="metadataFieldLabel">Type:&nbsp;</td><td class="metadataFieldValue">STATE</td></tr>
<tr><td class="metadataFieldLabel">Location:&nbsp;</td><td class="metadataFieldValue">West Bengal</td></tr>
</table>
<table id="myTableRules" class="table"><thead><th>Year</th></thead><tbody><tr><td class="modaltd1">10-08-2005</td>
<td  class="modaltd2">The West Bengal Sponsored Public Library Management Rules, 2005</td>
<td class="modaltd2"style="vertical-align: middle;">  </td>
<td  class="modaltd3"style="vertical-align: middle;"><a href="/ViewFileUploaded?path=AC_WB_TEST/rulesindividualfile/&file=32.pdf " ><img/></a></td>
<td class="modaltd3"style="vertical-align: middle;"> </td>
</tbody></table>
<table id="myTableRegulation" class="table"><thead><th>Year</th></thead><tbody></tbody></table>
<table id="myTableNotification" class="table"><thead><th>Year</th></thead><tbody><tr><td class="modaltd1">12-10-1982</td>
<td  class="modaltd2">The West Bengal Public Libraries ( Amendment ) Act, 1982</td>
<td class="modaltd2"style="vertical-align: middle;">  </td>
<td  class="modaltd3"style="vertical-align: middle;"><a href="/ViewFileUploaded?path=AC_WB_TEST/notificationindividualfile/&file=30.pdf " ><img/></a></td>
<td class="modaltd3"style="vertical-align: middle;"> </td>
<tr><td class="modaltd1">09-10-1985</td>
<td  class="modaltd2">The West Bengal Public Libraries ( Amendment ) Act, 1985</td>
<td class="modaltd2"style="vertical-align: middle;">  </td>
<td  class="modaltd3"style="vertical-align: middle;"><a href="/ViewFileUploaded?path=AC_WB_TEST/notificationindividualfile/&file=8.pdf " ><img/></a></td>
<td class="modaltd3"style="vertical-align: middle;"> </td>
</tbody></table>
</body></html>
"""

BROWSE_PAGE_HTML = """
<html><body>
<tr>
  <td><a href="/handle/123456789/17953?view_type=browse">Act A</a></td>
  <td headers="t3">The West Bengal Public Libraries Act, 1979</td>
</tr>
<tr>
  <td><a href="/handle/123456789/17368?view_type=browse">Act B</a></td>
  <td headers="t3">Some Other Act, 1980</td>
</tr>
Showing items 1 to 2 of 2
</body></html>
"""

BROWSE_PAGE_EMPTY_HTML = "<html><body>No items to display.</body></html>"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

class TestParseActMetadata:
    def test_extracts_all_fields(self):
        meta = parse_act_metadata(ACT_DETAIL_HTML)
        assert meta == {
            "act_id": "197939",
            "act_no": "39",
            "enactment_date": "1980-01-07",
            "act_year": "1979",
            "short_title": "The West Bengal Public Libraries Act, 1979",
            "department": "Law Department",
            "act_type": "STATE",
            "location": "West Bengal",
        }

    def test_missing_fields_are_none(self):
        meta = parse_act_metadata("<html></html>")
        assert meta["act_id"] is None
        assert meta["short_title"] is None


class TestParseActPdfUrl:
    def test_finds_bitstream_link(self):
        url = parse_act_pdf_url(ACT_DETAIL_HTML)
        assert url == "https://indiacode.nic.in/bitstream/123456789/14547/1/1979-39.pdf"

    def test_none_when_absent(self):
        assert parse_act_pdf_url("<html></html>") is None


class TestParseSubordinateRows:
    def test_rules_table_one_row(self):
        rows = parse_subordinate_rows(ACT_DETAIL_HTML, "myTableRules")
        assert len(rows) == 1
        r = rows[0]
        assert r["instrument_date"] == "10-08-2005"
        assert r["description"] == "The West Bengal Sponsored Public Library Management Rules, 2005"
        assert r["lang"] == "en"
        assert r["actid"] == "AC_WB_TEST"
        assert r["folder"] == "rulesindividualfile"
        # Regression: trailing space before the closing quote in the source
        # href must not leak into the parsed filename.
        assert r["filename"] == "32.pdf"

    def test_notification_table_six_amendment_rows(self):
        rows = parse_subordinate_rows(ACT_DETAIL_HTML, "myTableNotification")
        assert len(rows) == 2
        assert rows[0]["filename"] == "30.pdf"
        assert rows[1]["filename"] == "8.pdf"
        assert all("Amendment" in r["description"] for r in rows)

    def test_empty_table(self):
        assert parse_subordinate_rows(ACT_DETAIL_HTML, "myTableRegulation") == []

    def test_missing_table_id(self):
        assert parse_subordinate_rows(ACT_DETAIL_HTML, "myTableStatutes") == []


class TestParseBrowsePage:
    def test_extracts_handles_and_pagination(self):
        handles, shown_to, total = parse_browse_page(BROWSE_PAGE_HTML)
        assert list(handles.keys()) == ["17953", "17368"]
        assert shown_to == 2
        assert total == 2

    def test_dedupes_handles(self):
        html = BROWSE_PAGE_HTML + '<tr><td><a href="/handle/123456789/17953?view_type=browse">dup</a></td><td headers="t3">dup</td></tr>'
        handles, _, _ = parse_browse_page(html)
        assert list(handles.keys()) == ["17953", "17368"]

    def test_no_items_halts_pagination(self):
        handles, shown_to, total = parse_browse_page(BROWSE_PAGE_EMPTY_HTML)
        assert handles == {}
        assert shown_to == total == 0


# ---------------------------------------------------------------------------
# The new site: a fake DSpace REST server, no network
# ---------------------------------------------------------------------------

PDF = b"%PDF-1.7 text %%EOF"
KEY = "AC_WB_90_1"


def item(handle, kind, title, *, files=("a.pdf",), key=KEY, **fields):
    metadata = {"dc.identifier.collection": kind, "dc.identifier.act_id": key, "dc.title": title,
                "dc.identifier.department_name": "Law Department", "dc.identifier.act_number": "39",
                "dc.date.act_year": "1979", "dc.identifier.repealed": "false", **fields}
    return {
        "uuid": f"u-{handle}", "handle": f"123456789/{handle}", "name": title,
        "metadata": {k: [{"value": v}] for k, v in metadata.items() if v is not None},
        "files": list(files),
    }


ACT = item("614915", "ACT", "The West Bengal Public Libraries Act, 1979", files=("1979-39.pdf",),
           **{"dc.identifier.givenid": "197939", "dc.date.enact_date": "1980-01-07"})
RULE = item("616440", "RULE", "Library Management Rules, 2005", files=("8.pdf",), **{"dc.date.issued": "2005-08-10"})
AMENDMENT = item("616069", "NOTIFICATION", "The West Bengal Public Libraries ( Amendment ) Act, 1985", files=("8.pdf",))
OTHER_ACT = item("614000", "ACT", "Some Other Act, 1980", key="AC_WB_90_2", files=("en.pdf", "x.pdf"))
ORPHAN = item("600000", "NOTIFICATION", "S.O. 1", key="AC_WB_90_9", files=(), **{"dc.identifier.act_name": "A Lost Act"})
SECTION = item("600001", "SECTION", "Short title", files=())  # under ACT, and never recorded
STATE = [ACT, RULE, AMENDMENT, OTHER_ACT, ORPHAN, SECTION]


class FakeResponse:
    status_code = 200
    headers: dict = {}

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body

    def iter_content(self, chunk_size=16384):
        yield self.body


class FakeSite:
    def __init__(self, items=STATE, *, body=PDF, short=0):
        self.items, self.body, self.short, self.calls = items, body, short, []

    def _match(self, query):
        def value(i, name):
            return i["metadata"].get(name, [{}])[0].get("value")
        if query == "dc.identifier.collection:ACT":
            return [i for i in self.items if value(i, "dc.identifier.collection") == "ACT"]
        if query == "-dc.identifier.collection:SECTION":
            return [i for i in self.items if value(i, "dc.identifier.collection") != "SECTION"]
        if query.endswith(" -dc.identifier.collection:SECTION"):
            query = query.split(" ")[0].lstrip("+")
        field, _, wanted = query.partition(":")
        wanted = wanted.strip('"')
        return [i for i in self.items if wanted in (i["handle"], value(i, field))
                and (field == "handle" or value(i, "dc.identifier.collection") != "SECTION")]

    def get(self, url, *, params=None, **kwargs):
        self.calls.append((url, params))
        if url.endswith("/content"):
            return FakeResponse(self.body)
        if url.endswith("/pid/find"):
            return FakeResponse({"uuid": "u-state"})
        assert url.endswith("/discover/search/objects") and "sort" in params
        found = self._match(params["query"])
        start = params["page"] * params["size"]
        page = found[start:start + params["size"]]
        return FakeResponse({"_embedded": {"searchResult": {
            "page": {"totalElements": len(found) + self.short},
            "_embedded": {"objects": [{"_embedded": {"indexableObject": self._render(i, params)}} for i in page]},
        }}})

    @staticmethod
    def _render(i, params):
        shown = {k: v for k, v in i.items() if k != "files"}
        if params.get("embed") == "bundles/bitstreams":
            streams = [{"uuid": f"{i['handle'][-6:]}{n}", "name": name, "sizeBytes": 1,
                        "checkSum": {"value": "0" * 32},
                        "_links": {"content": {"href": f"https://x.gov.in/{i['handle'][-6:]}{n}/content"}}}
                       for n, name in enumerate(i["files"])]
            bundles = [{"name": "TEXT", "_embedded": {"bitstreams": {"_embedded": {"bitstreams": streams}}}}]
            if streams:
                bundles.append({**bundles[0], "name": "ORIGINAL"})
            shown["_embedded"] = {"bundles": {"_embedded": {"bundles": bundles}}}
        return shown


def _probe(tmp_path, site, **kwargs):
    probe = IndiaCodeProbe(tmp_path, sleep=0, **kwargs)
    probe.session = site
    return probe


def _manifest(tmp_path):
    return [json.loads(line) for line in (tmp_path / "manifest.jsonl").read_text().splitlines()]


class TestStateHandles:
    def test_covers_every_state_and_ut_once(self):
        assert len(STATE_HANDLES) == 36
        assert len(set(STATE_HANDLES.values())) == 36
        assert STATE_HANDLES["West Bengal"] == "38"


@pytest.mark.parametrize("names, languages", [
    (["1979-39.pdf"], [None]),
    (["1963english.pdf"], ["en"]),
    (["a.pdf", "b.pdf"], ["en", "hi"]),
    (["18of2022hindi.pdf", "18of2022Eng.pdf"], ["hi", "en"]),
    (["18of2022hindi.pdf", "x.pdf"], ["hi", "en"]),
    (["act_1960.pdf", "\u0905\u0927\u093f\u0928\u093f\u092f\u092e.pdf"], ["en", "hi"]),
    (["a.pdf", "b.pdf", "c.pdf"], [None, None, None]),
    (["act_bengali.pdf", "act_english.pdf"], [None, "en"]),
    (["wb_bengali.pdf", "x.pdf"], [None, None]),
    (["custodial_1.pdf", "mizoram.pdf"], ["en", "hi"]),
    (["Tamil Nadu 1.pdf", "tamilnadu2.pdf"], ["en", "hi"]),
    (["act_odia.pdf", "act_tamil.pdf"], [None, None]),
    (["ActEng.pdf", "ActBeng.pdf", "engineering.pdf"], ["en", None, None]),
])
def test_file_languages(names, languages):
    assert file_languages(names) == languages


class TestProbeAct:
    def test_an_act_comes_with_everything_made_under_it(self, tmp_path):
        records = _probe(tmp_path, FakeSite()).probe_act("West Bengal", "38", "614915")
        assert [(r["instrument_type"], r["is_amendment"]) for r in records] == [
            ("act", False), ("rule", False), ("notification", True)]
        act, rule, _ = records
        assert act["key"] == "INDIACODE|38|614915|act|6149150"
        assert act["instrument_date"] == "1980-01-07"
        assert rule["instrument_date"] == "2005-08-10"
        assert rule["description"] == "Library Management Rules, 2005"
        for r in records:
            assert (r["act_handle"], r["act_id"], r["actid"]) == ("614915", "197939", KEY)
            assert r["short_title"] == "The West Bengal Public Libraries Act, 1979"
            assert r["repealed"] is False
            jsonschema.validate(r, schemas.load("manifest_indiacode"))

    def test_an_unknown_handle_raises(self, tmp_path):
        with pytest.raises(LookupError, match="no item"):
            _probe(tmp_path, FakeSite()).probe_act("West Bengal", "38", "1")


class TestProbeStates:
    def test_dry_run_makes_no_request(self, tmp_path):
        site = FakeSite()
        assert [r["status"] for r in _probe(tmp_path, site).probe_states(["West Bengal"], dry_run=True)] == ["dry_run"]
        assert site.calls == []

    def test_unknown_state(self, tmp_path):
        assert _probe(tmp_path, FakeSite()).probe_states(["Narnia"])[0]["status"] == "unknown_state"

    @pytest.mark.parametrize("rpp", [2, 100])
    def test_a_whole_state_leaves_out_only_sections(self, tmp_path, rpp):
        records = _probe(tmp_path, FakeSite(), rpp=rpp).probe_states(["West Bengal"], download=False)
        assert sorted({r["item_handle"] for r in records}) == ["600000", "614000", "614915", "616069", "616440"]
        assert len(records) == 6  # one Act has two files
        orphan = next(r for r in records if r["item_handle"] == "600000")
        assert (orphan["act_handle"], orphan["short_title"], orphan["status"]) == (None, "A Lost Act", "no_pdf_found")
        for r in records:
            jsonschema.validate(r, schemas.load("manifest_indiacode"))
        assert _probe(tmp_path, FakeSite()).probe_states(["West Bengal"], download=False) == []

    def test_a_listing_that_comes_up_short_is_an_error_and_not_a_small_state(self, tmp_path):
        records = _probe(tmp_path, FakeSite(short=1)).probe_states(["West Bengal"], download=False)
        assert [r["status"] for r in records] == ["fetch_error"]
        assert "counted 6 items and listed 5" in records[0]["error"]

    def test_files_with_one_name_do_not_overwrite_each_other(self, tmp_path):
        records = _probe(tmp_path, FakeSite()).probe_states(["West Bengal"])
        dests = [r["dest"] for r in records if r["filename"] == "8.pdf"]
        assert len(set(dests)) == 2 and all((tmp_path / d).read_bytes() == PDF for d in dests)

    def test_a_run_without_files_and_then_one_with_them(self, tmp_path):
        first = _probe(tmp_path, FakeSite()).probe_states(["West Bengal"], download=False)
        second = _probe(tmp_path, FakeSite()).probe_states(["West Bengal"])
        waiting = [r["key"] for r in first if r["status"] == "pending"]
        assert [r["key"] for r in second] == waiting
        assert all(r["status"] == "downloaded" for r in second)
        last = {r["key"]: r["status"] for r in _manifest(tmp_path)}
        assert "pending" not in last.values()
        assert _probe(tmp_path, FakeSite()).probe_states(["West Bengal"]) == []

    def test_max_acts_and_title_filters(self, tmp_path):
        assert {r["act_handle"] for r in _probe(tmp_path / "a", FakeSite()).probe_states(
            ["West Bengal"], download=False, max_acts=1)} == {"614915"}
        assert {r["act_handle"] for r in _probe(tmp_path / "b", FakeSite()).probe_states(
            ["West Bengal"], download=False, query_re=re.compile("Other"))} == {"614000"}

    @pytest.mark.parametrize("items, status", [
        (STATE, "principal_present"), ([AMENDMENT | {"metadata": ACT["metadata"]}], "amendment_only"), ([], "absent")])
    def test_availability(self, tmp_path, items, status):
        records = _probe(tmp_path, FakeSite(items)).probe_states(
            ["West Bengal"], download=False, query_re=re.compile("Public Libraries"), classify_availability=True)
        assert records[-1]["status"] == status

    def test_a_failure_is_recorded_not_raised(self, tmp_path):
        class Boom:
            def get(self, url, **kwargs):
                raise RuntimeError("network exploded")

        records = _probe(tmp_path, Boom()).probe_states(["West Bengal"])
        assert records[0]["status"] == "fetch_error" and "network exploded" in records[0]["error"]


@pytest.mark.parametrize("body", [b"%PDF-1.7 cut short", b"<!DOCTYPE html><html>error"])
def test_a_file_that_is_not_whole_is_not_saved(tmp_path, body):
    records = _probe(tmp_path, FakeSite(body=body)).probe_states(["West Bengal"], max_acts=1)
    assert {r["status"] for r in records} == {"fetch_error"}
    assert not list(tmp_path.rglob("*.pdf"))


def test_an_existing_file_is_not_fetched_again(tmp_path):
    record = _probe(tmp_path, FakeSite()).probe_act("West Bengal", "38", "614915")[0]
    _probe(tmp_path, FakeSite()).download_instrument(record)
    site = FakeSite()
    assert _probe(tmp_path, site).download_instrument(record)["status"] == "skipped_exists"
    assert site.calls == []


class TestDSpaceRest:
    def test_max_items_stops_without_a_completeness_claim(self):
        api = dspace_rest.DSpaceRest("https://x.gov.in/server/api", session=FakeSite(short=9), sleep=0)
        assert len(list(api.search("dc.identifier.collection:ACT", max_items=1))) == 1

    def test_an_item_listed_without_files_does_not_read_as_having_none(self):
        api = dspace_rest.DSpaceRest("https://x.gov.in/server/api", session=FakeSite(), sleep=0)
        with pytest.raises(KeyError):
            dspace_rest.files(next(api.search("dc.identifier.collection:ACT")))
