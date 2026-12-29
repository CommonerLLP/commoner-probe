# SPDX-License-Identifier: MIT
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

from . import __version__
from . import nada as nada_mod
from .academia import AcademicJobsProbe
from .affidavit_pages import MyNetaProbe
from .answers import extract_answers
from .arcgis_rest_query import query_layer as arcgis_query_layer
from .assembly_portal import StateAssemblyCrawler
from .assembly_portal_registry import NevaPortal, iter_portals
from .assurances import AssuranceProbe
from .atr_linkage import extract_atr_linkages
from .attendance_json_api import AttendanceProbe
from .audit_pdf_index import CAG_ACCOUNTS_STATES, CAGAccountsProbe, get_state
from .bill_catalog_api import BILLS_API, BillsProbe
from .budget import RBI_STATE_FINANCES_URL, BudgetProbe
from .ckan_resource_api import CKAN_CRAWL_DELAY_SEC, CkanResourceProbe
from .committee_report_api import CommitteeProbe, resolve_committees
from .csr.dpe import SEARCHES, DpeCsrProbe
from .csr.mca import McaCsrProbe
from .datamart_file_api import fetch_file as datamart_fetch_file
from .datamart_file_api import list_path as datamart_list_path
from .dataverse import DEFAULT_HOST, DataverseProbe
from .district_handbooks import DistrictHandbooksProbe, IncompleteCatalogue
from .dmft.mines import MinesDmftProbe
from .document_listing import DocumentListingProbe
from .drupal_publication_index import PRS_CRAWL_DELAY_SEC, PrsProbe
from .dspace import DEFAULT_HANDLE_PREFIX, LegacyDSpaceProbe
from .dspace_rest import DSpaceRestProbe, IncompleteListing
from .evidence import build_dmft_evidence_bundle
from .example_topics import list_example_topics, load_example_topic_text
from .extract_debates import extract_debates
from .http_client import MAX_RESPONSE_BYTES, ChallengeDetected, make_session
from .invariants import ControlFailed
from .koha import KohaProbe
from .ministry_pdf_index import (
    MINISTRY_DDG_PORTALS,
    MinistryDDGPortal,
    MinistryDDGProbe,
    get_portal,
)
from .ministry_series import MINISTRIES, MinistrySeriesProbe
from .municipal_budget_index import (
    MAX_MENU_GUIDES,
    MUNICIPAL_BUDGET_PORTALS,
    MunicipalBudgetProbe,
    portals_for_city,
)
from .municipal_budget_index import get_portal as get_municipal_portal
from .parliament_qa_api import SansadProbe
from .pay_report_index import DoePayAllowancesProbe
from .portal_page import fetch_page as portal_fetch_page
from .question_list_api import QuestionsListProbe
from .rera import STATES as RERA_STATES
from .rera.common import MIN_SLEEP_SEC as RERA_MIN_SLEEP_SEC
from .rera.common import ReraError
from .rera.haryana import resolve_authority as resolve_haryana_authority
from .rera.tamil_nadu import resolve_kind as resolve_tamil_nadu_kind
from .rest_dataset_api import MospiClient, MospiProbe
from .sec_edgar_submissions import fetch_submissions as sec_fetch_submissions
from .sec_edgar_submissions import user_agent as sec_user_agent
from .site_mirror import SiteMirror, verify_manifest
from .spa_jwt_api import UdiseDocumentProbe
from .stats import compute_stats, print_stats
from .statute_dspace import STATE_HANDLES, IndiaCodeProbe
from .topics import load_topic
from .validate import validate_corpus
from .verbatim_pdf_api import LS_DEBATE_API, RS_DEBATE_API, DebateProbe


def _split_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [p.strip() for p in value.split(",") if p.strip()]


def parse_session_range(value: str) -> list[int]:
    out: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = [int(x.strip()) for x in part.split("-", 1)]
            out.extend(range(start, end + 1))
        else:
            out.append(int(part))
    return sorted(set(out))


def _build_resolver_if_requested(out_dir: Path, with_entities: bool, log):
    """Lazy-import to keep the CLI cold-start cheap when --with-entities is off."""
    if not with_entities:
        return None
    from .entities import EntityStore, populate_entity_store_from_mp_roster
    from .members import MPRoster
    from .resolver import Resolver
    store = EntityStore(out_dir)
    store.load()
    if not store.people:
        log("Entity store empty — fetching MP roster from sansad.in...")
        roster = MPRoster()
        try:
            roster.load_ls()
            roster.load_rs()
        except Exception as exc:  # noqa: BLE001
            log(f"Warning: MP roster fetch failed: {exc}; resolver will return 'unknown' for askers.")
        people_added, memberships_added = populate_entity_store_from_mp_roster(roster, store)
        log(f"Populated entity store: {people_added} people, {memberships_added} memberships.")
        store.save()
    else:
        log(f"Loaded existing entity store: {len(store.people)} people.")
    return Resolver(store)


def sansad_sessions_cmd(args: argparse.Namespace) -> None:
    """Which sessions exist. A lookup, not an acquisition — no --out, no manifest.

    This answers "when did the House sit", never "what can be fetched". RS
    session 264 is in the catalogue with sitting dates and returns zero
    questions from rsdoc, so a caller that reads coverage off this list will
    be wrong.
    """
    if args.house == "rs" and args.loksabha is not None:
        raise SystemExit(
            "--loksabha does not apply to the Rajya Sabha: it is a permanent House "
            "and numbers its sessions continuously since 1952, with no terms."
        )

    from .parliament_qa_api import SansadProbe

    probe = SansadProbe(None, Path(tempfile.mkdtemp(prefix="commoner-probe-sessions-")), sleep=args.sleep)
    if args.house == "ls" and args.loksabha is not None:
        known = probe.ls_portal_terms()
        if args.loksabha not in known:
            raise SystemExit(
                f"Lok Sabha {args.loksabha} is not in the session catalogue. "
                f"Known terms: {', '.join(str(k) for k in known)}."
            )
    entries = probe.session_catalog(args.house, loksabha=args.loksabha)
    if args.json:
        print(json.dumps([e.as_dict() for e in entries], indent=2))
        return
    if not entries:
        raise SystemExit(f"no sessions returned for house={args.house}")
    header = f"{'LS':>4} {'ses':>4} {'sittings':>9}  {'first':<12}{'last':<12}"
    print(header if args.house == "ls" else f"{'ses':>4} {'sittings':>9}  {'first':<12}{'last':<12}")
    for e in entries:
        lk = "" if e.loksabha is None else str(e.loksabha)
        row = f"{e.session:>4} {e.sittings:>9}  {e.first_sitting:<12}{e.last_sitting:<12}"
        print((f"{lk:>4} " + row) if args.house == "ls" else row)
        if len(e.periods) > 1:
            print(f"{'':>10}split session: {' | '.join(e.periods)}")
    print(f"\n{len(entries)} session(s). A listed session is not a promise that questions exist for it.")


def sansad_tabled_cmd(args: argparse.Namespace) -> None:
    from .topics import TopicProfile

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    topic = TopicProfile(
        name="tabled-papers",
        description="",
        search_groups=[],
        lok_sabha_ministries=[],
        rajya_sabha_ministry_likes=[],
    )
    probe = SansadProbe(topic, out, sleep=args.sleep)
    probe.log(f"tabled query={args.query!r} title_filter={args.title_filter!r} download={not args.no_download}")
    added = probe.probe_tabled(
        query=args.query,
        title_filter=args.title_filter,
        title_scoped=not args.full_text,
        size=args.size,
        max_pages=args.max_pages,
        max_records=args.max_records,
        download=not args.no_download,
    )
    probe.log(f"done added={added}")


def questions_list_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if args.reset and (out / "manifest.jsonl").exists():
        (out / "manifest.jsonl").unlink()
    if args.reset and (out / "questions_list.jsonl").exists():
        (out / "questions_list.jsonl").unlink()
    probe = QuestionsListProbe(
        out,
        house=args.house,
        loksabhas=parse_session_range(args.loksabhas) if args.loksabhas else None,
        sessions=parse_session_range(args.sessions) if args.sessions else None,
        from_date=args.from_date,
        to_date=args.to_date,
        sleep=args.sleep,
    )
    records = probe.probe(
        max_records=args.max_records,
        download=not args.no_download,
        dry_run=args.dry_run,
    )
    for rec in records:
        print(json.dumps(rec, ensure_ascii=False))
    print(f"done records={len(records)}")


def sansad_cmd(args: argparse.Namespace) -> None:
    if not args.out:
        raise SystemExit("--out is required")
    if args.all:
        if args.topic or args.member or args.entity_id or args.mp_code is not None:
            raise SystemExit("--all cannot be combined with --topic, --member, --entity-id, or --mp-code.")
        if args.house in ("both", "ls") and args.loksabha is None and not (args.from_date and args.to_date):
            raise SystemExit(
                "--all requires --from-date and --to-date for the Lok Sabha DSpace crawl, "
                "or --loksabha N --sessions RANGE for the portal question-list crawl."
            )
        if args.house in ("both", "ls") and args.loksabha is not None and not args.sessions:
            raise SystemExit("--loksabha requires an explicit --sessions range.")
        if args.house in ("both", "rs") and not args.sessions:
            raise SystemExit("--all requires an explicit --sessions range for the Rajya Sabha crawl.")
    if args.loksabha is not None and not args.all:
        raise SystemExit("--loksabha applies to --all enumeration only.")
    if args.loksabha is not None and args.house == "both":
        raise SystemExit(
            "--loksabha requires --house ls: it selects a Lok Sabha term, and "
            "--sessions would then mean two different things at once (LS-relative "
            "session numbers and continuous RS session numbers)."
        )
    if args.mp_code is not None:
        if args.member or args.entity_id:
            raise SystemExit("--mp-code cannot be combined with --member or --entity-id.")
        if args.house == "both":
            raise SystemExit(
                "--mp-code requires an explicit --house ls or --house rs: "
                "LS and RS member codes are separate numbering spaces, so one "
                "code must never be applied to both houses."
            )

    topic = None
    if args.topic:
        topic = load_topic(args.topic)
    elif not args.member and not args.entity_id and not args.all and args.mp_code is None:
        raise SystemExit("--topic is required unless --member, --entity-id, --mp-code, or --all is provided.")

    out = Path(args.out)
    if args.reset and (out / "manifest.jsonl").exists():
        (out / "manifest.jsonl").unlink()
    if args.reset and (out / "probe.log").exists():
        (out / "probe.log").unlink()
    if args.reset and (out / "_windows.jsonl").exists():
        (out / "_windows.jsonl").unlink()
    out.mkdir(parents=True, exist_ok=True)

    # We must enable entity resolution internally if --entity-id is used so we can look up the name.
    needs_entities = getattr(args, "with_entities", False) or bool(args.entity_id)
    resolver = _build_resolver_if_requested(out, needs_entities, print)

    member_name = args.member
    if args.entity_id:
        if not resolver:
            raise SystemExit("Resolver could not be initialized, cannot map entity-id to name.")
        person = resolver.store.people.get(args.entity_id)
        if not person:
            raise SystemExit(f"Entity ID {args.entity_id} not found in local store.")
        member_name = person.canonical_name

    probe = SansadProbe(
        topic,
        out,
        sleep=args.sleep,
        topic_path=args.topic,
        resolver=resolver,
        member_name=member_name,
        enumerate_all=args.all,
        mp_code=args.mp_code,
    )
    seen = probe.load_seen()
    probe.log(f"resume seen={len(seen)} topic={probe.topic.name} download={not args.no_download}")
    qtype_filter = None if args.qtype == "both" else args.qtype
    reset_windows = frozenset(args.reset_window or [])
    added = 0
    if args.house == "ls" and args.mp_code is not None:
        added += probe.probe_ls_mpcode(
            seen,
            mp_code=args.mp_code,
            from_date=args.from_date,
            to_date=args.to_date,
            qtype_filter=qtype_filter,
            max_records=args.max_records,
            download=not args.no_download,
        )
        probe.log(f"DONE added={added} total={len(seen)}")
        _exit_on_failed_runs(probe)
        return
    if args.house in ("both", "ls"):
        if args.all and args.loksabha is not None:
            added += probe.probe_ls_sessions(
                seen,
                loksabha=args.loksabha,
                sessions=parse_session_range(args.sessions),
                from_date=args.from_date,
                to_date=args.to_date,
                qtype_filter=qtype_filter,
                max_records=args.max_records,
                download=not args.no_download,
                reset_windows=reset_windows,
            )
        elif args.all:
            added += probe.probe_ls_all(
                seen,
                from_date=args.from_date,
                to_date=args.to_date,
                qtype_filter=qtype_filter,
                max_records=args.max_records,
                download=not args.no_download,
                reset_windows=reset_windows,
            )
        else:
            added += probe.probe_ls(
                seen,
                from_date=args.from_date,
                to_date=args.to_date,
                qtype_filter=qtype_filter,
                limit=args.limit,
                max_buckets=args.max_buckets,
                max_records=args.max_records,
                download=not args.no_download,
            )
    if args.house in ("both", "rs"):
        sessions = parse_session_range(args.sessions or "1-267")
        if args.all:
            added += probe.probe_rs_all(
                seen,
                sessions=sessions,
                from_date=args.from_date,
                to_date=args.to_date,
                qtype_filter=qtype_filter,
                max_records=args.max_records,
                download=not args.no_download,
                reset_windows=reset_windows,
            )
        else:
            added += probe.probe_rs(
                seen,
                sessions=sessions,
                from_date=args.from_date,
                to_date=args.to_date,
                qtype_filter=qtype_filter,
                limit=args.limit,
                max_buckets=args.max_buckets,
                max_records=args.max_records,
                download=not args.no_download,
            )
    probe.log(f"DONE added={added} total={len(seen)}")
    _exit_on_failed_runs(probe)


def _exit_on_failed_runs(probe: SansadProbe | BillsProbe) -> None:
    """Exit non-zero when a crawl's every bucket errored.

    Without this a run that reached nothing exits 0 with ``added: 0``,
    which a consumer reads as a finding about the member rather than a
    broken crawl. ``partial`` stays a success: some buckets did return.

    ``bills`` logs one bucket per House, so a House whose walk raises makes
    that run ``failed`` on its own. One live run aborted BOTH Houses 16 pages
    into a 200-row walk, left 5,411 of 9,929 bills unenumerated, printed a
    clean summary and returned 0.
    """
    failed = probe.runlog.statuses.count("failed")
    if failed:
        raise SystemExit(
            f"{failed} of {len(probe.runlog.statuses)} run(s) failed every bucket — "
            f"see status in {probe.runlog.path}"
        )


def _parse_kv_params(pairs: list[str] | None) -> dict:
    params: dict = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--param expects KEY=VALUE, got {pair!r}")
        k, v = pair.split("=", 1)
        params[k.strip()] = v.strip()
    return params


def mospi_cmd(args: argparse.Namespace) -> None:
    params = _parse_kv_params(args.param)
    client = MospiClient(sleep=args.sleep)
    if args.list_datasets:
        for name in client.list_datasets():
            print(name)
        return
    if not args.dataset:
        raise SystemExit("--dataset is required unless --list-datasets is given")
    if args.indicators:
        for ind in client.indicators(args.dataset, **params):
            print(json.dumps(ind, ensure_ascii=False))
        return
    if args.filters:
        print(json.dumps(client.filters(args.dataset, **params), ensure_ascii=False, indent=2))
        return
    if not args.out:
        raise SystemExit("--out is required for --pull / --dump-all")
    probe = MospiProbe(Path(args.out), sleep=args.sleep)
    if args.dump_all:
        records = probe.dump_all(
            args.dataset,
            params,
            years=_split_csv(args.years),
            max_rows_per_pull=args.max_rows,
        )
        for rec in records:
            print(f"{rec['key']}  rows={rec['rows']}  {rec['csv_path']}")
        return
    rec = probe.pull_to_csv(args.dataset, params, max_rows=args.max_rows)
    print(f"{rec['key']}  rows={rec['rows']}  {rec['csv_path']}")


def committees_cmd(args: argparse.Namespace) -> None:
    topic = load_topic(args.topic)
    out = Path(args.out)
    if args.reset and (out / "manifest.jsonl").exists():
        (out / "manifest.jsonl").unlink()
    if args.reset and (out / "probe.log").exists():
        (out / "probe.log").unlink()
    probe = CommitteeProbe(
        topic,
        out,
        sleep=args.sleep,
        lok_sabha_no=args.lok_sabha_no,
        topic_path=args.topic,
    )
    seen = probe.load_seen()
    requested = _split_csv(args.committees)
    probe.log(
        f"resume seen={len(seen)} topic={topic.name} ls={args.lok_sabha_no} "
        f"download={not args.no_download}"
    )
    added = 0
    if args.house in ("both", "ls"):
        added += probe.probe_ls(
            seen,
            committees=resolve_committees("ls", requested),
            from_date=args.from_date,
            to_date=args.to_date,
            max_records=args.max_records,
            download=not args.no_download,
        )
    if args.house in ("both", "rs"):
        added += probe.probe_rs(
            seen,
            committees=resolve_committees("rs", requested),
            from_date=args.from_date,
            to_date=args.to_date,
            max_records=args.max_records,
            download=not args.no_download,
        )
    probe.log(f"DONE added={added} total={len(seen)}")


def state_assembly_cmd(args: argparse.Namespace) -> None:
    if args.list_portals:
        for p in iter_portals():
            print(f"{p.portal_code}\t{p.state_code}\t{p.chamber}\t{p.state_name}")
        return

    if not args.out:
        raise SystemExit("--out is required unless --list-portals is given")
    out = Path(args.out)
    portals = iter_portals(chamber="assembly") if args.all else None
    if portals is None:
        if not args.portal or not args.state:
            raise SystemExit("--portal and --state are required unless --all or --list-portals is given")
        portals = (NevaPortal(args.portal, args.state, args.portal, "assembly"),)

    for p in portals:
        portal_out = out / p.portal_code if args.all else out
        portal_out.mkdir(parents=True, exist_ok=True)
        probe = StateAssemblyCrawler(
            portal_code=p.portal_code,
            state_code=p.state_code,
            out_dir=portal_out,
            sleep=args.sleep,
        )
        summary = probe.run(
            assembly_nos=parse_session_range(args.assemblies),
            download=not args.no_download,
            fetch_member_details=not args.no_member_details,
            sessions_limit=args.sessions_limit,
        )
        print(f"{p.portal_code}: {summary}")


def state_assembly_probe_cmd(args: argparse.Namespace) -> None:
    portals = iter_portals(chamber=None if args.include_councils else "assembly")
    codes = _split_csv(args.portals)
    if codes:
        portals = tuple(p for p in portals if p.portal_code in codes)

    out_path = Path(args.out) if args.out else None
    log_root = (out_path.parent if out_path else Path(".")) / "_probe_logs"
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)

    for p in portals:
        crawler = StateAssemblyCrawler(
            portal_code=p.portal_code,
            state_code=p.state_code,
            out_dir=log_root / p.portal_code,
            sleep=args.sleep,
        )
        try:
            result = crawler.probe_depth(max_assembly=args.max_assembly)
        except Exception as exc:  # noqa: BLE001
            result = {
                "portal_code": p.portal_code,
                "state_code": p.state_code,
                "reachable": False,
                "error": str(exc),
            }
        result["state_name"] = p.state_name
        result["chamber"] = p.chamber
        line = json.dumps(result, ensure_ascii=False)
        print(line)
        if out_path:
            with out_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


def indiacode_crawl_cmd(args: argparse.Namespace) -> None:
    if args.list_states:
        for name in sorted(STATE_HANDLES):
            print(f"{STATE_HANDLES[name]}\t{name}")
        return

    if not args.out:
        raise SystemExit("--out is required unless --list-states is given")
    out = Path(args.out)
    states = _split_csv(args.states) or (sorted(STATE_HANDLES) if args.all_states else [])
    if not states:
        raise SystemExit("--states, --all-states, or --list-states is required")
    probe = IndiaCodeProbe(out, sleep=args.sleep, rpp=args.rpp)
    records = probe.probe_states(
        states,
        download=not args.no_download,
        dry_run=args.dry_run,
        max_acts=args.max_acts,
    )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def indiacode_query_cmd(args: argparse.Namespace) -> None:
    import re

    from .statute_dspace import PUBLIC_LIBRARIES_HANDLES

    if not args.out:
        raise SystemExit("--out is required")

    out = Path(args.out)
    states = _split_csv(args.states) or (sorted(STATE_HANDLES) if args.all_states else [])
    if not states:
        raise SystemExit("--states or --all-states is required")

    query_re = None
    exclude_re = None
    known_handles = None
    classify = False

    if args.public_libraries:
        query_re = re.compile(r"publ\w{0,2}c\s+librar|सार्वजनिक पुस्तकालय", re.IGNORECASE)
        exclude_re = re.compile(r"sachidanand|khuda\s+bakhsh|raza\s+library|rampuri|harekrushna|gautam\s+buddha", re.IGNORECASE)
        known_handles = PUBLIC_LIBRARIES_HANDLES
        classify = True
    else:
        if not args.query:
            raise SystemExit("--query is required unless --public-libraries is used")
        query_re = re.compile(args.query, re.IGNORECASE)
        if args.exclude:
            exclude_re = re.compile(args.exclude, re.IGNORECASE)

    probe = IndiaCodeProbe(out, sleep=args.sleep, rpp=args.rpp)
    records = probe.probe_states(
        states,
        download=not args.no_download,
        dry_run=args.dry_run,
        max_acts=args.max_acts,
        query_re=query_re,
        exclude_re=exclude_re,
        known_handles=known_handles,
        classify_availability=classify,
    )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def dpe_csr_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    probe = DpeCsrProbe(out, sleep=args.sleep)
    records = probe.probe(searches=args.search or SEARCHES, dry_run=args.dry_run, max_pages=args.max_pages)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def _type_captcha(image: bytes) -> str:
    """Show the captcha image and return what the person types."""
    import tempfile
    import webbrowser

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "captcha.png"
        path.write_bytes(image)
        webbrowser.open(path.as_uri())
        print(f"Captcha image: {path}\nType the characters and press Enter: ",
              end="", file=sys.stderr, flush=True)
        return input()


def mca_csr_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    years = _split_csv(args.years) or []
    if not years:
        raise SystemExit("--years must contain at least one financial year, e.g. 2022-23")
    probe = McaCsrProbe(
        out, sleep=args.sleep, ask_captcha=_type_captcha if args.type_captcha else None)
    try:
        records = probe.probe_years(years, dry_run=args.dry_run)
    except ChallengeDetected as exc:
        raise SystemExit(str(exc)) from exc
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def niti_annual_report_cmd(args: argparse.Namespace) -> None:
    from .annual_report_index import NitiAnnualReportProbe

    out = Path(args.out)
    probe = NitiAnnualReportProbe(out, sleep=args.sleep)
    records = probe.probe(years=_split_csv(args.years), dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def census_cmd(args: argparse.Namespace) -> None:
    from .ogd_resource_api import CensusApiError, CensusProbe

    out = Path(args.out)
    try:
        probe = CensusProbe(out, sleep=args.sleep, api_key=args.api_key)
        records = probe.probe(
            args.surface,
            year=args.year,
            max_resources=args.max_resources,
            max_rows=args.max_rows,
            dry_run=args.dry_run,
        )
    except CensusApiError as exc:
        raise SystemExit(str(exc)) from None
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    if not args.dry_run:
        total = sum(r.get("rows") or 0 for r in records)
        year_note = f", {args.year}" if args.year else ""
        print(
            f"ORGI census: {len(records)} resources, {total} rows [{args.surface}{year_note}]",
            file=sys.stderr,
        )


def _nada_network_exit(exc: Exception) -> "SystemExit":
    """Turn a transport failure into something an operator can act on.

    Some government hosts serve an INCOMPLETE certificate chain — the leaf with
    no intermediate. curl succeeds because it chases the AIA extension; Python
    does not, so requests fails verification. Verified 2026-07-31:
    censusindia.gov.in presents only `CN=censusindia.gov.in` and openssl reports
    "unable to verify the first certificate".
    """
    text = str(exc)
    hint = ""
    if "certificate" in text.lower() or "ssl" in text.lower():
        hint = (
            "\nThe host's TLS chain does not verify. Some government hosts serve the "
            "leaf certificate without its intermediate; curl follows the AIA extension "
            "to fetch it but Python does not. Build a bundle containing the missing "
            "intermediate and point REQUESTS_CA_BUNDLE at it. Do not disable "
            "verification."
        )
    return SystemExit(f"nada: {type(exc).__name__}: {text}{hint}")


def dchb_town_cmd(args: argparse.Namespace) -> None:
    from .ogd_town_release import DchbTownError, DchbTownProbe

    out = Path(args.out)
    probe = DchbTownProbe(out)
    total_towns = 0
    total_lib = 0
    for path in args.xlsx:
        source = Path(path)
        try:
            if source.suffix.lower() == ".zip":
                # Sikkim's shape: a per-district ZIP. Taken whole because the
                # census district code lives in a sibling member, not the name.
                rows = probe.ingest_district_zip(source)
            else:
                rows = probe.ingest(source)
        except (DchbTownError, OSError) as exc:
            raise SystemExit(f"dchb-town: {path}: {exc}") from None
        # A None total means the source did not record the value for that town.
        # Counting it as zero is the conflation this adapter exists to prevent,
        # so unrecorded towns are excluded from the sum and reported separately.
        libs = sum(r["public_library_total"] or 0 for r in rows)
        rooms = sum(r["reading_room_total"] or 0 for r in rows)
        unknown = sum(1 for r in rows if r["public_library_total"] is None)
        total_towns += len(rows)
        total_lib += libs
        state = rows[0]["state_code"] if rows else "?"
        gap = f", {unknown} towns not recorded" if unknown else ""
        print(
            f"state {state}: {len(rows)} towns, {libs} public libraries, "
            f"{rooms} reading rooms (SEPARATE — never summed with libraries)"
            f"{gap}",
            file=sys.stderr,
        )
    if not total_towns:
        raise SystemExit("dchb-town: no town rows produced")
    print(f"DCHB town amenities: {total_towns} towns, {total_lib} libraries", file=sys.stderr)


def nada_cmd(args: argparse.Namespace) -> None:
    from .nada import DEFAULT_MAX_DOCS_PER_STUDY, NadaApiError, NadaClient, NadaProbe

    if args.list_collections:
        client = NadaClient(args.base_url, sleep=args.sleep)
        try:
            collections = client.collections()
        except NadaApiError as exc:
            raise SystemExit(f"nada: {exc}") from None
        except OSError as exc:
            raise _nada_network_exit(exc) from None
        for collection in collections:
            print(json.dumps(collection, ensure_ascii=False))
        return

    if not args.out:
        raise SystemExit("nada: --out is required for anything that writes a corpus")
    out = Path(args.out)
    probe = NadaProbe(out, base_url=args.base_url, sleep=args.sleep)

    if args.extract_text:
        counts = probe.extract_text(ocr=args.ocr)
        print(
            "NADA extraction: "
            + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())),
            file=sys.stderr,
        )
        return

    try:
        if args.study:
            targets = [{"idno": idno, "id": None} for idno in args.study]
            remaining = 0
        else:
            if args.max_studies is None:
                raise SystemExit(
                    "nada: --max-studies is required for an enumeration run. It has no "
                    "default that means 'all': an unbounded walk of a government "
                    "catalogue should be something you asked for, not something you "
                    "inherited. Start small — `--max-studies 3` — and raise it; "
                    "documents already on disk are not re-fetched."
                )
            targets, found = probe.client.search(
                collection=args.collection,
                query=args.query,
                max_studies=args.max_studies,
            )
            remaining = max(0, found - len(targets))
    except NadaApiError as exc:
        raise SystemExit(f"nada: {exc}") from None
    except OSError as exc:
        raise _nada_network_exit(exc) from None

    if args.dry_run:
        for target in targets:
            print(json.dumps(target, ensure_ascii=False))
        print(
            f"NADA dry run: {len(targets)} studies would be acquired "
            f"(documents per study capped at {args.max_docs_per_study})",
            file=sys.stderr,
        )
        return

    acquired = 0
    counts = {"resources": 0, "downloaded": 0, "skipped": 0, "failed": 0, "unavailable": 0}
    for target in targets:
        idno = target.get("idno")
        try:
            result = probe.acquire_study(
                idno,
                catalog_id=target.get("id"),
                download_docs=not args.no_download_docs,
                max_docs=args.max_docs_per_study,
            )
        except NadaApiError as exc:
            print(f"nada: {idno}: {exc}", file=sys.stderr)
            continue
        except OSError as exc:
            raise _nada_network_exit(exc) from None
        acquired += 1
        if result["study"]["resources_status"] == "unavailable":
            counts["unavailable"] += 1
        for record in result["resources"]:
            counts["resources"] += 1
            status = record["fetch_status"]
            if status == "downloaded":
                counts["downloaded"] += 1
            elif status == "skipped_exists":
                counts["skipped"] += 1
            elif status == "failed":
                counts["failed"] += 1

    print(
        f"NADA: {acquired} studies, "
        + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())),
        file=sys.stderr,
    )
    if remaining:
        # A bound that stops silently teaches nothing; say what is left and
        # give the exact command that continues from here.
        continue_cmd = ["commoner-probe nada", f"--out {args.out}"]
        if args.base_url != nada_mod.DEFAULT_BASE_URL:
            # Without this the suggestion silently switches back to the default
            # catalogue while keeping the same --out, mixing two instances into
            # one corpus and overwriting same-slug metadata (Codex, PR #98).
            continue_cmd.append(f"--base-url {args.base_url}")
        if args.collection:
            continue_cmd.append(f"--collection {args.collection}")
        if args.query:
            continue_cmd.append(f"--query {args.query}")
        # Suggest the NEXT STEP, not the whole catalogue. Against censusindia's
        # 40,254 studies the naive "current + remaining" suggested
        # `--max-studies 40254`, i.e. the brake politely recommending the
        # unbounded run it exists to prevent.
        next_step = min(args.max_studies * 2, args.max_studies + remaining)
        continue_cmd.append(f"--max-studies {next_step}")
        print(
            f"Stopped at the --max-studies bound: {acquired} acquired, "
            f"{remaining} more available.\nContinue with:  " + " ".join(continue_cmd),
            file=sys.stderr,
        )
    if targets and acquired == 0:
        raise SystemExit("nada: every study failed; nothing was acquired")
    if args.max_docs_per_study == DEFAULT_MAX_DOCS_PER_STUDY and counts["resources"] > (
        acquired * DEFAULT_MAX_DOCS_PER_STUDY
    ):
        print(
            "nada: some studies list more documents than --max-docs-per-study "
            f"({DEFAULT_MAX_DOCS_PER_STUDY}); the rest are listed, not fetched",
            file=sys.stderr,
        )


def mines_dmft_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    sources = _split_csv(args.sources) or []
    if not sources:
        raise SystemExit("--sources must contain at least one source, e.g. mines-gov-in")
    probe = MinesDmftProbe(
        out,
        sleep=args.sleep,
        ministry_endpoints=_split_csv(args.ministry_endpoints),
        odisha_endpoints=_split_csv(args.odisha_endpoints),
    )
    records = probe.probe_sources(sources, dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def rera_cmd(args: argparse.Namespace) -> None:
    code = args.state.strip().upper().removeprefix("IN-")
    probe_cls = RERA_STATES.get(code)
    if probe_cls is None:
        raise SystemExit(
            f"unknown --state {args.state!r}. Registered states: {', '.join(sorted(RERA_STATES))}"
        )
    if args.sleep < RERA_MIN_SLEEP_SEC:
        raise SystemExit(
            f"--sleep must be at least {RERA_MIN_SLEEP_SEC:g} seconds: RERA portal "
            "responses are large"
        )
    if not (args.list_districts or args.dry_run or args.out):
        raise SystemExit("--out is required unless you pass --list-districts or --dry-run")
    probe = probe_cls(args.out or ".", sleep=args.sleep)
    if code == "HR":
        _rera_haryana(args, probe)
        return
    if code == "TN":
        _rera_tamil_nadu(args, probe)
        return
    if args.authority:
        raise SystemExit("--authority applies only to --state HR")
    if args.kind or args.year:
        raise SystemExit("--kind and --year apply only to --state TN")
    if args.list_districts:
        for district in probe.list_districts():
            print(district)
        return
    if args.all_districts and args.district:
        raise SystemExit("pass --district or --all-districts, not both")
    if args.dry_run and args.all_districts:
        raise SystemExit(
            "--dry-run can't expand --all-districts without a request; "
            "use --list-districts to see the names"
        )
    districts = None
    if args.all_districts:
        districts = probe.list_districts()
    elif args.district:
        districts = probe.resolve_districts(args.district, live=not args.dry_run)
    _rera_report(probe.run(districts, dry_run=args.dry_run))


def _rera_haryana(args: argparse.Namespace, probe) -> None:
    if args.district or args.all_districts or args.list_districts:
        raise SystemExit(
            "--district, --all-districts, and --list-districts apply to --state KA; "
            "for --state HR, choose --authority gurugram or panchkula"
        )
    if args.kind or args.year:
        raise SystemExit("--kind and --year apply only to --state TN")
    try:
        authorities = [resolve_haryana_authority(a) for a in args.authority or []]
    except ReraError as exc:
        raise SystemExit(str(exc)) from exc
    _rera_report(probe.run(authorities or None, dry_run=args.dry_run))


def _rera_tamil_nadu(args: argparse.Namespace, probe) -> None:
    if args.district or args.all_districts or args.list_districts or args.authority:
        raise SystemExit(
            "--district, --all-districts, --list-districts, and --authority apply to other "
            "states; for --state TN, choose --kind building or layout and optionally --year"
        )
    if args.year is not None and not (args.year.isdigit() and len(args.year) == 4):
        raise SystemExit(f"--year must be a four-digit year, not {args.year!r}")
    try:
        kinds = [resolve_tamil_nadu_kind(k) for k in args.kind or []]
    except ReraError as exc:
        raise SystemExit(str(exc)) from exc
    _rera_report(probe.run(kinds or None, year=args.year, dry_run=args.dry_run))


def _rera_report(records: list[dict]) -> None:
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    failed = [r for r in records if r["status"] == "error"]
    if failed:
        for record in failed:
            print(f"error: {record['key']}: {record['error']}", file=sys.stderr)
        raise SystemExit(1)


def doe_pay_allowances_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    probe = DoePayAllowancesProbe(out, sleep=args.sleep)
    records = probe.probe(years=_split_csv(args.years), dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def ministry_ddg_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if args.listing_url:
        if not args.ministry_name:
            raise SystemExit("--ministry-name is required when passing --listing-url directly")
        portal = MinistryDDGPortal(
            ministry_code=args.ministry_code,
            ministry_name=args.ministry_name,
            listing_url=args.listing_url,
        )
    else:
        portal = get_portal(args.ministry_code)
    probe = MinistryDDGProbe(
        out,
        portal=portal,
        sleep=args.sleep,
        wayback=args.wayback,
        wayback_save=args.wayback_save,
    )
    records = probe.probe(years=_split_csv(args.years), dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    failed = [record for record in records if record["status"] == "error"]
    if failed:
        raise SystemExit(f"{len(failed)} of {len(records)} documents did not arrive. Run the command again")


def cag_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if args.state and args.state.lower() != "all":
        states = [get_state(args.state)]
    else:
        states = list(CAG_ACCOUNTS_STATES)
    probe = CAGAccountsProbe(out, sleep=args.sleep)
    for state in states:
        records = probe.probe(
            state,
            years=_split_csv(args.years),
            volumes=_split_csv(args.volumes),
            dry_run=args.dry_run,
        )
        for record in records:
            print(json.dumps(record, ensure_ascii=False))


def courts_cmd(args: argparse.Namespace) -> None:
    from .case_law_api import (
        CourtProbe,
        ECourtsUnavailable,
        IndianKanoonError,
        build_query,
        ecourts_command,
        ecourts_record,
        run_ecourts,
    )

    if args.ecourts:
        if not args.out and not args.dry_run:
            raise SystemExit("--out is required for --ecourts")
        ecourts_args = args.ecourts_arg or []
        try:
            rows = run_ecourts(ecourts_args, command=args.ecourts_cmd)
        except ECourtsUnavailable as exc:
            raise SystemExit(str(exc)) from exc
        cmd = ecourts_command(args.ecourts_cmd)
        records = [ecourts_record(raw, args=ecourts_args, command=cmd) for raw in rows]
        # A dry run prints and writes nothing. This branch used to create the
        # out dir and append to manifest.jsonl unconditionally, so --dry-run
        # against an existing corpus mutated it — the opposite of the flag's
        # advertised contract, and the Indian Kanoon branch already honoured it.
        if not args.dry_run:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            with (out / "manifest.jsonl").open("a", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
        for record in records:
            print(json.dumps(record, ensure_ascii=False))
        return

    if not args.query:
        raise SystemExit("--query is required (or use --ecourts)")
    query = build_query(
        args.query,
        doctypes=args.doctypes,
        from_date=args.from_date,
        to_date=args.to_date,
        sort_by=args.sort_by,
    )
    try:
        probe = CourtProbe(Path(args.out or "."), sleep=args.sleep)
        records = probe.probe(
            query,
            max_records=args.max_records,
            max_pages=args.max_pages,
            download=args.download,
            dry_run=args.dry_run or not args.out,
        )
    except IndianKanoonError as exc:
        raise SystemExit(str(exc)) from exc
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def render_cmd(args: argparse.Namespace) -> None:
    from .browser import DEFAULT_MIN_TEXT_CHARS, BrowserProbe, BrowserUnavailable

    probe = BrowserProbe(
        Path(args.out or "."),
        engine=args.engine,
        timeout_ms=int(args.timeout * 1000),
    )
    try:
        record = probe.capture(
            args.url,
            wait_for=args.wait_for,
            require_text=args.require_text or (),
            min_text_chars=args.min_text_chars or DEFAULT_MIN_TEXT_CHARS,
            dry_run=args.dry_run or not args.out,
        )
    except BrowserUnavailable as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(record, ensure_ascii=False))
    # A shell capture is a failed acquisition, and the exit code has to say so
    # — otherwise a shell scrolls past in a pipeline as a clean run.
    if record["status"] in ("shell_only", "error"):
        raise SystemExit(1)


def attendance_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    loksabhas = [int(x) for x in (_split_csv(args.loksabhas) or ["18"])]
    sessions = {int(x) for x in _split_csv(args.sessions)} if args.sessions else None
    probe = AttendanceProbe(out, sleep=args.sleep, loksabhas=loksabhas, sessions=sessions)
    records = probe.probe(max_records=args.max_records, dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def document_listing_cmd(args: argparse.Namespace) -> None:
    failed = 0
    try:
        probe = DocumentListingProbe(Path(args.out), args.url, max_bytes=args.max_bytes, sleep=args.sleep)
        for record in probe.probe(match=args.match, download=args.download, dry_run=args.dry_run):
            print(json.dumps(record, ensure_ascii=False), flush=True)
            failed += record["status"] == "error"
    except (ValueError, OSError, LookupError, re.error, ChallengeDetected) as exc:
        raise SystemExit(f"document-listing: {exc}") from exc
    if failed or set(probe.runlog.statuses) - {"complete"}:
        raise SystemExit(f"document-listing: a file did not arrive. Run the command again. See {probe.runlog.path}")


def dataverse_cmd(args: argparse.Namespace) -> None:
    failed = 0
    try:
        probe = DataverseProbe(Path(args.out), args.doi, host=args.host, max_bytes=args.max_bytes, sleep=args.sleep)
        for record in probe.probe(args.files, download=bool(args.files or args.all), force=args.force,
                                  dry_run=args.dry_run):
            print(json.dumps(record, ensure_ascii=False), flush=True)
            failed += record["status"] == "error"
    except (ValueError, OSError, ChallengeDetected) as exc:
        raise SystemExit(f"dataverse: {exc}") from exc
    if failed or set(probe.runlog.statuses) - {"complete"}:
        raise SystemExit(f"dataverse: a file did not arrive. Run the command again. See {probe.runlog.path}")


def dspace_cmd(args: argparse.Namespace) -> None:
    failed = 0
    try:
        probe = DSpaceRestProbe(Path(args.out), args.base_url, args.portal_name, sleep=args.sleep)
        for record in probe.probe(args.query or "", scope=args.scope, download=args.download,
                                  dry_run=args.dry_run, max_records=args.max_records,
                                  page_size=args.page_size):
            print(json.dumps(record, ensure_ascii=False), flush=True)
            failed += record["status"] == "error"
    except (ValueError, IncompleteListing) as exc:
        raise SystemExit(str(exc)) from exc
    if failed:
        raise SystemExit(f"{failed} items have a file that did not arrive. Run the command again")


def legacy_dspace_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    probe = LegacyDSpaceProbe(
        out,
        base_url=args.base_url,
        portal_name=args.portal_name,
        handle_prefix=args.handle_prefix,
        sleep=args.sleep,
        rpp=args.rpp,
    )
    records = probe.probe(
        browse_type=args.browse_type,
        max_records=args.max_records,
        download=args.download,
        dry_run=args.dry_run,
    )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def koha_cmd(args: argparse.Namespace) -> None:
    emit = None if args.dry_run else lambda record: print(json.dumps(record, ensure_ascii=False))
    probe = KohaProbe(
        Path(args.out),
        base_url=args.base_url,
        portal_name=args.portal_name,
        per_page=args.per_page,
        embeds=args.embed,
        sleep=args.sleep,
        log=lambda line: print(line, file=sys.stderr),
        emit=emit,
    )
    result = probe.probe(marc=args.marc, max_records=args.max_records, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps({
            "held_items_total": result.held_items_total_first,
            "derived_pages": result.derived_pages,
            "items": result.records,
        }, ensure_ascii=False))
    if result.failed_units or result.marc_skipped:
        raise SystemExit(1)


def myneta_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    constituency_ids = [int(x) for x in _split_csv(args.constituency_ids)] if args.constituency_ids else None
    probe = MyNetaProbe(out, sleep=args.sleep)
    records = probe.probe(
        constituency_ids=constituency_ids,
        max_records=args.max_records,
        dry_run=args.dry_run,
    )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def prs_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    probe = PrsProbe(out, sleep=args.sleep)
    if args.surface == "bill-track":
        records = probe.probe_billtrack(
            max_records=args.max_records,
            dry_run=args.dry_run,
        )
    elif args.surface in ("report-summaries", "vital-stats"):
        records = probe.probe_publications(
            surface=args.surface,
            max_records=args.max_records,
            download=args.download,
            dry_run=args.dry_run,
        )
    else:
        houses = ["ls", "rs"] if args.house == "both" else [args.house]
        loksabhas = [int(x) for x in (_split_csv(args.loksabhas) or ["18"])]
        records = probe.probe_mptrack(
            houses=houses,
            loksabhas=loksabhas,
            max_records=args.max_records,
            download=args.download,
            dry_run=args.dry_run,
        )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def abhilekh_patal_cmd(args: argparse.Namespace) -> None:
    from .catalogue_search_api import DEFAULT_SLEEP, AbhilekhPatalProbe, ChallengeBlocked

    probe = AbhilekhPatalProbe(
        Path(args.out),
        sleep=DEFAULT_SLEEP if args.sleep is None else args.sleep,
        user_agent=args.user_agent,
    )
    try:
        for record in probe.probe(
            query=args.query,
            max_records=args.max_records,
            max_pages=args.max_pages,
            dry_run=args.dry_run,
        ):
            print(json.dumps(record, ensure_ascii=False))
    except ChallengeBlocked as exc:
        raise SystemExit(str(exc)) from exc


def doctor_cmd(args: argparse.Namespace) -> None:
    from .doctor import version_report

    report = version_report(requirements=tuple(args.requirements or ()))
    print(report.report)
    if not report.agrees:
        raise SystemExit(1)


def wayback_recover_cmd(args: argparse.Namespace) -> None:
    from .wayback_recover import IndexUnavailable, recover

    urls = list(args.url or [])
    if args.urls:
        urls += [ln.strip() for ln in Path(args.urls).read_text().splitlines() if ln.strip()]
    throttled = 0
    try:
        for record in recover(
            Path(args.out),
            urls=urls or None,
            host=args.host,
            match=args.match,
            prefer=args.prefer,
            verify=args.verify,
        ):
            print(json.dumps(record, ensure_ascii=False))
            throttled += record["status"] == "throttled"
    except IndexUnavailable as exc:
        raise SystemExit(str(exc)) from exc
    if throttled:
        raise SystemExit(f"wayback-recover: the Internet Archive refused {throttled} file(s). "
                         "Wait some hours, then run the command again.")


def shrug_cmd(args: argparse.Namespace) -> None:
    from .shrug_catalogue_api import PRESETS, ShrugCatalogueError, catalogue, fetch_preset

    try:
        if args.list_tables:
            for label, table in sorted(catalogue().items()):
                print(f"{table.module_label}\t{label}\t{table.filetype}")
            return
        if args.list_presets:
            for name, patterns in PRESETS.items():
                print(f"{name}\t{len(patterns)} pattern(s)")
            return
        for record in fetch_preset(args.preset, Path(args.out)):
            print(json.dumps(record, ensure_ascii=False))
    except ShrugCatalogueError as exc:
        raise SystemExit(str(exc)) from exc


def go_register_cmd(args: argparse.Namespace) -> None:
    from .go_issue_register import (
        AP_GOIR,
        ControlRequired,
        GoIssueRegister,
        GoQuery,
        document_kind,
        reachable,
    )

    base = args.base_url or AP_GOIR
    if args.reachable:
        print(json.dumps(reachable(base), ensure_ascii=False))
        return
    # The default control is a School Education order that ANDHRA holds. Run
    # against another state's deployment it fails before the caller's query ever
    # runs, and `--no-control` answers that by removing the safeguard rather than
    # replacing it. A different deployment needs a record IT holds.
    control = None
    # All THREE fields, not the department alone. `GoQuery` reads an empty
    # `go_no` as a broad date-range search, so a control missing the number is
    # satisfied by any order that department issued that day — and it then
    # licenses a false empty result for the caller's real query.
    given = [n for n in ("control_department", "control_date", "control_go_no")
             if getattr(args, n)]
    if given and len(given) < 3:
        missing = [n for n in ("control_department", "control_date", "control_go_no")
                   if not getattr(args, n)]
        raise SystemExit(
            "a control must name ONE record: --control-department, --control-date and "
            f"--control-go-no. Missing {', '.join('--' + m.replace('_', '-') for m in missing)}. "
            "An empty order number searches the whole date range, so any order that "
            "department issued that day would pass the control.")
    if len(given) == 3:
        control = GoQuery(department=args.control_department,
                          from_date=args.control_date, to_date=args.control_date,
                          go_no=args.control_go_no,
                          go_type=args.control_go_type)
    elif args.base_url and not args.no_control:
        raise SystemExit(
            f"{base} is not the deployment the default control was measured against. "
            "That control asks Andhra Pradesh for School Education GO 19 of "
            "13-05-2025, and no other state holds it. Pass a record this deployment "
            "holds with --control-department, --control-date and --control-go-no. "
            "--no-control removes the check instead of replacing it, and an empty "
            "result then establishes nothing.")
    register = GoIssueRegister(base, timeout=args.timeout)
    if not args.no_control:
        register.run_control(control)
    query = GoQuery(department=args.department, from_date=args.from_date,
                    to_date=args.to_date, go_no=args.go_no or "",
                    go_type=args.go_type, text=args.text or "")
    try:
        rows = register.search(query)
    except ControlRequired as exc:
        raise SystemExit(str(exc)) from exc
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for row in rows:
        record = {"go_no": row.go_no, "order_date": row.order_date,
                  "cells": list(row.cells), "files": [list(f) for f in row.files]}
        if args.download:
            saved = []
            for gid, file_type in row.files:
                data = register.document(gid, file_type)
                kind = document_kind(data)
                name = row.document_name(args.department, gid, file_type, suffix=kind)
                (out / name).write_bytes(data)
                saved.append({"file": name, "document_kind": kind, "bytes": len(data)})
            record["documents"] = saved
        print(json.dumps(record, ensure_ascii=False))


def wayback_cmd(args: argparse.Namespace) -> None:
    from .wayback import IndexUnavailable, WaybackCaptureProbe

    probe = WaybackCaptureProbe(Path(args.out), sleep=args.sleep)
    try:
        for record in probe.probe(
            url=args.url,
            from_date=args.from_date,
            to_date=args.to_date,
            match_prefix=args.prefix,
            collapse_digest=args.collapse_digest,
            only_ok=args.only_ok,
            max_records=args.max_records,
            dry_run=args.dry_run,
        ):
            print(json.dumps(record, ensure_ascii=False))
    except IndexUnavailable as exc:
        raise SystemExit(str(exc)) from exc


def budget_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    sources = _split_csv(args.sources) or ["union-budget"]
    demands = _split_csv(args.demands) or ["101"]
    probe = BudgetProbe(
        out,
        sleep=args.sleep,
        demands=demands,
        rbi_url=args.rbi_url,
    )
    records = probe.probe_sources(sources, dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def ckan_cmd(args: argparse.Namespace) -> None:
    probe = CkanResourceProbe(
        Path(args.out),
        args.base_url,
        sleep=args.sleep,
        formats=set(_split_csv(args.formats) or []) or None,
    )
    for record in probe.probe(args.dataset, dry_run=args.dry_run):
        print(json.dumps(record, ensure_ascii=False))


def datamart_cmd(args: argparse.Namespace) -> None:
    session = make_session()
    if args.list:
        for entry in datamart_list_path(session, args.list):
            kind = "dir " if entry.is_directory else "file"
            print(f"{kind}\t{entry.content_length}\t{entry.last_modified}\t{entry.path}")
        return
    if not args.path:
        raise SystemExit("give --path (a file to fetch) or --list (a directory to list)")
    if not args.out:
        raise SystemExit("--out is required with --path")
    for path in args.path:
        record = datamart_fetch_file(
            session, path, Path(args.out), max_bytes=int(args.max_mb * 1024 * 1024), refresh=args.refresh
        )
        print(json.dumps(record, ensure_ascii=False))


def arcgis_query_cmd(args: argparse.Namespace) -> None:
    geometry = None
    if args.bbox:
        geometry = dict(zip(("xmin", "ymin", "xmax", "ymax"), args.bbox))
    result = arcgis_query_layer(
        make_session(),
        args.layer_url,
        where=args.where,
        out_fields=args.out_fields,
        geometry=geometry,
        return_geometry=not args.no_geometry,
        out_sr=args.out_sr,
        page_size=args.page_size,
        out_dir=Path(args.out),
    )
    print(json.dumps({"features": len(result["features"]), "pages": result["pages"], "out": args.out}))


def sec_submissions_cmd(args: argparse.Namespace) -> None:
    # Default rate limit is 1 request/s, inside SEC's 10 requests/s cap.
    session = make_session(user_agent=sec_user_agent(args.contact))
    record = sec_fetch_submissions(session, args.cik, Path(args.out), contact=args.contact)
    print(json.dumps({"cik": record["cik"], "name": record["entity_name"], "out": args.out}))


def portal_page_cmd(args: argparse.Namespace) -> None:
    session = make_session()
    record = portal_fetch_page(session, args.url, Path(args.out), expect=args.expect)
    print(json.dumps({"url": args.url, "bytes": record["bytes"], "sha256": record["sha256"], "out": args.out}))


def municipal_budget_cmd(args: argparse.Namespace) -> None:
    if args.list_portals:
        for portal in MUNICIPAL_BUDGET_PORTALS:
            print(f"{portal.code}\t{portal.city}\t{portal.body}\t{portal.template}")
        return
    if not args.out:
        raise SystemExit("--out is required")
    portals = []
    for code in _split_csv(args.portal) or []:
        try:
            portals.append(get_municipal_portal(code))
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
    for city in _split_csv(args.city) or []:
        found = portals_for_city(city)
        if not found:
            known = ", ".join(sorted({p.city for p in MUNICIPAL_BUDGET_PORTALS}))
            raise SystemExit(f"no municipal budget portals for city {city!r}; known cities: {known}")
        portals.extend(found)
    seen: set[str] = set()
    for portal in portals:
        if portal.code in seen:
            continue
        seen.add(portal.code)
        probe = MunicipalBudgetProbe(
            Path(args.out),
            portal=portal,
            sleep=args.sleep,
            max_menu_guides=args.max_menu_guides,
        )
        for record in probe.probe(dry_run=args.dry_run):
            print(json.dumps(record, ensure_ascii=False))


def udise_docs_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    probe = UdiseDocumentProbe(out, sleep=args.sleep, log=print)
    records = probe.probe(
        folders=_split_csv(args.folders),
        dry_run=args.dry_run,
        max_records=args.max_records,
    )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    failed = [r for r in records if r["fetch_status"] in ("error", "not_pdf")]
    if failed:
        raise SystemExit(
            f"{len(failed)} of {len(records)} document(s) did not return a PDF — "
            f"see fetch_status in {probe.manifest}"
        )
def mirror_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if args.verify:
        problems = verify_manifest(out)
        for line in problems:
            print(line)
        print(f"{len(problems)} problem(s)")
        if problems:
            raise SystemExit(f"{len(problems)} file(s) do not match the manifest")
        return
    if not args.url:
        raise SystemExit("mirror needs a URL (or --verify)")
    mirror = SiteMirror(
        args.url,
        out,
        rate_limit_sec=args.sleep,
        deadline_sec=args.deadline,
        log=print,
    )
    stats = mirror.run(max_pages=args.max_pages)
    print(json.dumps(stats, ensure_ascii=False))


def bills_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    houses = [args.house] if args.house != "both" else ["ls", "rs"]
    probe = BillsProbe(
        out,
        sleep=args.sleep,
        houses=houses,
        bill_type=args.bill_type,
        api_url=args.api_url,
    )
    records = probe.probe(max_records=args.max_records, dry_run=args.dry_run,
                          download=args.download, retry_failed=args.retry_failed)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    _exit_on_failed_runs(probe)


def _add_indiacode_crawl_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", help="Output corpus directory; required unless --list-states")
    parser.add_argument("--states", help="Comma-separated state names, e.g. 'West Bengal,Sikkim'")
    parser.add_argument("--all-states", action="store_true", help="Probe every registered state (see --list-states)")
    parser.add_argument("--list-states", action="store_true", help="Print the registered state -> parent-handle table and exit")
    parser.add_argument("--max-acts", type=int, help="Stop after N Acts per state (smoke-test brake)")
    parser.add_argument("--no-download", action="store_true", help="Record instruments without downloading PDFs")
    parser.add_argument("--rpp", type=int, default=100, help="Results per browse page (India Code enumeration)")
    parser.add_argument("--sleep", type=float, default=1.0)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Emit one planning record per state without fetching.",
    )


def debates_cmd(args: argparse.Namespace) -> None:
    if args.official and args.house != "rs":
        raise SystemExit("debates: --official is for the Rajya Sabha. Add --house rs")
    out = Path(args.out)
    loksabhas = [int(x) for x in (_split_csv(args.loksabhas) or ["18"])]
    sessions = [int(x) for x in (_split_csv(args.sessions) or [])] or None
    probe = DebateProbe(
        out,
        sleep=args.sleep,
        loksabhas=loksabhas,
        sessions=sessions,
        from_date=args.from_date,
        to_date=args.to_date,
        house=args.house,
        api_url=args.api_url,
        rs_api_url=args.rs_api_url,
        rs_official=args.official,
    )
    records = probe.probe(
        max_records=args.max_records,
        download=args.download,
        dry_run=args.dry_run,
    )
    for record in records:
        print(json.dumps(record, ensure_ascii=False))


def assurances_cmd(args: argparse.Namespace) -> None:
    probe = AssuranceProbe(
        Path(args.out), house=args.house, sleep=args.sleep,
        loksabhas=[int(x) for x in _split_csv(args.loksabhas) or []] or None,
        sessions=[int(x) for x in _split_csv(args.sessions) or []] or None,
    )
    failed_files = 0
    try:
        for record in probe.probe(download=args.download, dry_run=args.dry_run,
                                  max_records=args.max_records):
            print(json.dumps(record, ensure_ascii=False), flush=True)
            failed_files += "error" in record
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if failed_files:
        raise SystemExit(f"{failed_files} assurances have a file that did not arrive. Run the command again. "
                         f"See {probe.runlog.path}")
    if set(probe.runlog.statuses) - {"complete"}:
        raise SystemExit(f"some sessions did not answer. See {probe.runlog.path}")


def district_handbooks_cmd(args: argparse.Namespace) -> None:
    from .nada import NadaApiError

    probe = DistrictHandbooksProbe(Path(args.out), sleep=args.sleep)
    try:
        for record in probe.probe(
            years=[int(y) for y in _split_csv(args.years) or []] or None, state=args.state,
            district=args.district, max_books=args.max_books, compare_orgi=args.compare_orgi,
            dry_run=args.dry_run,
        ):
            print(json.dumps(record, ensure_ascii=False), flush=True)
    except (ValueError, LookupError, IncompleteCatalogue, ControlFailed, NadaApiError) as exc:
        raise SystemExit(f"district-handbooks: {exc}") from exc


def ministry_series_cmd(args: argparse.Namespace) -> None:
    probe = MinistrySeriesProbe(Path(args.out), MINISTRIES[args.ministry], sleep=args.sleep, vantage=args.vantage)
    counts: Counter[str] = Counter()
    try:
        for record in probe.probe(wayback=args.wayback, download=args.download, dry_run=args.dry_run):
            print(json.dumps(record, ensure_ascii=False), flush=True)
            counts[f"{record['found_in']} {record['access']}"] += 1
    except LookupError as exc:
        raise SystemExit(f"ministry-series: {exc}") from exc
    print(f"ministry-series: {dict(sorted(counts.items()))}", file=sys.stderr)


def academic_jobs_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    probe = AcademicJobsProbe(
        out,
        sleep=args.sleep,
        institutions=_split_csv(args.institutions),
        registry_path=args.registry,
    )
    records = probe.probe(download=not args.no_download, dry_run=args.dry_run)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    # All "host" means that the matcher never fired, not that every employer is the host.
    counts = Counter(record["named_institution_status"] for record in records)
    print(f"named institution: {dict(sorted(counts.items()))}", file=sys.stderr)


def extract_debates_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if not (out / "manifest.jsonl").exists():
        raise SystemExit(f"no manifest at {out}/manifest.jsonl — run 'debates' first")
    extract_debates(out, refresh=args.refresh, log_fn=print)


def extract_answers_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if (out / "questions.jsonl").exists():
        # NeVA state-assembly corpus layout (no manifest.jsonl).
        from .two_column_pdf_qa import extract_neva_answers

        extract_neva_answers(
            out, log_fn=print, ocr=args.ocr, ocr_pages=args.ocr_pages
        )
        return
    if not (out / "manifest.jsonl").exists():
        raise SystemExit(
            f"no manifest at {out}/manifest.jsonl and no questions.jsonl — "
            "run 'sansad' or 'state-assembly' first"
        )
    extract_answers(out, refresh=args.refresh, log_fn=print)


def extract_atr_linkage_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if not (out / "manifest.jsonl").exists():
        raise SystemExit(f"no manifest at {out}/manifest.jsonl — run 'committees' first")
    extract_atr_linkages(out, log_fn=print)


def stats_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if not out.is_dir():
        raise SystemExit(f"directory not found: {out}")
    stats = compute_stats(out)
    print_stats(stats, json_output=args.json)


def validate_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if not out.is_dir():
        raise SystemExit(f"directory not found: {out}")
    ok = validate_corpus(out, log=print, max_errors=args.max_errors)
    if not ok:
        raise SystemExit(1)


def evidence_dmft_cmd(args: argparse.Namespace) -> None:
    terms = tuple(_split_csv(args.terms) or [])
    bundle = build_dmft_evidence_bundle(
        mines_dmft_dir=args.mines_dmft_dir,
        sansad_dir=args.sansad_dir,
        ministry=args.ministry,
        terms=terms or None,
    )
    text = json.dumps(bundle, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


def init_topic_cmd(args: argparse.Namespace) -> None:
    out = Path(args.out)
    if out.exists() and not args.force:
        raise SystemExit(f"output already exists: {out} (pass --force to overwrite)")
    try:
        topic_text = load_example_topic_text(args.name)
    except KeyError:
        available = ", ".join(list_example_topics())
        raise SystemExit(
            f"unknown built-in topic '{args.name}'. available topics: {available}"
        ) from None
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(topic_text, encoding="utf-8")
    print(f"wrote built-in topic '{args.name}' to {out}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="commoner-probe")
    # Every published CLI answers this, and a bug report is unusable without
    # it. Reads the installed version, so it reports what is actually running.
    parser.add_argument(
        "--version",
        action="version",
        version=f"commoner-probe {__version__}",
    )
    # Placed before the subparsers so it reads `commoner-probe --traceback
    # sansad ...`; every subcommand also accepts it after the name via the
    # parent below, because that is where operators reach for it.
    parser.add_argument(
        "--traceback",
        action="store_true",
        help="Print the full stack instead of a one-line error",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sansad = sub.add_parser("sansad", help="Probe Lok Sabha / Rajya Sabha parliamentary questions")
    sansad.add_argument("--topic", help="Path to topic profile JSON (required unless --member, --entity-id, or --all given)")
    sansad.add_argument("--member", help="Member name for per-member retrieval mode (name-prefix matching; identity-UNSAFE where names collide — prefer --mp-code)")
    sansad.add_argument("--entity-id", help="Stable entity ID for per-member retrieval mode")
    sansad.add_argument(
        "--mp-code",
        type=int,
        help=(
            "Stable member code for identity-safe per-member retrieval. "
            "Requires an explicit --house ls or --house rs (LS and RS member "
            "codes are separate numbering spaces). RS retrieval is code-pinned "
            "in the API whereclause; LS retrieval resolves the code against "
            "the sansad.in roster and exact-name-joins the question list, "
            "scoped to the member's lastLoksabha."
        ),
    )
    sansad.add_argument(
        "--all",
        action="store_true",
        help=(
            "Full-corpus enumeration: every question, no topic/member filter. "
            "Requires --from-date/--to-date for LS (crawled in per-month windows) "
            "and an explicit --sessions range for RS (one window per session). "
            "Windows are tracked in _windows.jsonl; a window whose run recorded "
            "errors is marked suspect and re-crawled on the next run."
        ),
    )
    # required is enforced in sansad_cmd, not by argparse, so the parent
    # parser tolerates the `sansad tabled` child invocation (same pattern
    # as the indiacode crawl/query split).
    sansad.add_argument("--out", help="Output corpus directory (required)")
    sansad.add_argument("--house", choices=["both", "ls", "rs"], default="both")
    sansad.add_argument("--from-date")
    sansad.add_argument("--to-date")
    sansad.add_argument(
        "--qtype",
        choices=["both", "starred", "unstarred"],
        default="both",
        help="Filter to starred or unstarred questions at crawl time.",
    )
    sansad.add_argument(
        "--sessions",
        default=None,
        help="Session numbers, e.g. 230-267. Rajya Sabha: continuous since 1952 "
             "(default 1-267; must be explicit with --all). Lok Sabha: LS-relative "
             "session numbers within the --loksabha term.",
    )
    sansad.add_argument(
        "--loksabha",
        type=int,
        default=None,
        help="Lok Sabha term number, e.g. 18. With --all --house ls, enumerates via the "
             "portal question list one session at a time instead of eLibrary DSpace "
             "calendar months: ~5 requests per session, and the record carries the "
             "answer PDF URL that the DSpace record omits. Requires --sessions.",
    )
    sansad.add_argument("--limit", type=int, help="Max raw API records per bucket")
    sansad.add_argument("--max-buckets", type=int, help="First N search/ministry buckets (smoke-test brake)")
    sansad.add_argument("--max-records", type=int, help="Stop after N new records per house crawl (smoke-test brake)")
    sansad.add_argument("--sleep", type=float, default=0.25)
    sansad.add_argument("--no-download", action="store_true")
    sansad.add_argument("--reset", action="store_true")
    sansad.add_argument(
        "--reset-window",
        action="append",
        metavar="WINDOW_ID",
        help=(
            "Force re-crawl of one enumeration window regardless of recorded "
            "state, e.g. ls:2024-07-01..2024-07-31 or rs:267. Repeatable."
        ),
    )
    sansad.add_argument(
        "--with-entities",
        action="store_true",
        help=(
            "Resolve asker names to stable entity_ids. First run fetches MP "
            "rosters from sansad.in and populates entities/; subsequent runs "
            "reuse the local store."
        ),
    )
    sansad.set_defaults(func=sansad_cmd)

    sansad_sub = sansad.add_subparsers(dest="sansad_command")
    tabled = sansad_sub.add_parser(
        "tabled",
        help="Probe tabled papers / arbitrary-title records (Papers Laid on the Table).",
    )
    tabled.add_argument("--query", required=True, help="Title search query (Solr syntax, e.g. '\"Delhi Public Library\" review')")
    tabled.add_argument("--out", required=True, help="Output corpus directory")
    tabled.add_argument("--title-filter", help="Keep only items whose title matches this regex (case-insensitive)")
    tabled.add_argument("--full-text", action="store_true", help="Search full text instead of scoping the query to titles")
    tabled.add_argument("--size", type=int, default=100, help="Results per search page")
    tabled.add_argument("--max-pages", type=int, help="Stop after N search pages (smoke-test brake)")
    tabled.add_argument("--max-records", type=int, help="Stop after N new records (smoke-test brake)")
    tabled.add_argument("--sleep", type=float, default=0.25)
    tabled.add_argument("--no-download", action="store_true", help="Record metadata without downloading bitstreams")
    tabled.set_defaults(func=sansad_tabled_cmd)

    sessions = sansad_sub.add_parser(
        "sessions",
        help="List which sessions exist, for either House. Read-only lookup, no --out.",
    )
    sessions.add_argument("--house", choices=["ls", "rs"], required=True)
    sessions.add_argument(
        "--loksabha",
        type=int,
        help="Lok Sabha term, e.g. 17. Omit to list every term. Rejected for --house rs, "
             "which is permanent and numbers its sessions continuously since 1952.",
    )
    sessions.add_argument("--json", action="store_true", help="Emit JSON; one schema for both Houses")
    sessions.add_argument("--sleep", type=float, default=0.25)
    sessions.set_defaults(func=sansad_sessions_cmd)

    questions_list = sub.add_parser(
        "questions-list",
        help="Acquire pre-admission daily List of Questions and Bulletin PDFs from sansad.in.",
    )
    questions_list.add_argument("--out", required=True, help="Output corpus directory")
    questions_list.add_argument("--house", choices=["both", "ls", "rs"], default="both")
    questions_list.add_argument("--from-date", required=True, help="Earliest sitting date (YYYY-MM-DD)")
    questions_list.add_argument("--to-date", required=True, help="Latest sitting date (YYYY-MM-DD)")
    questions_list.add_argument("--loksabhas", help="Lok Sabha numbers, e.g. 18 or 17-18 (default 18)")
    questions_list.add_argument("--sessions", help="Session numbers, e.g. 270-271")
    questions_list.add_argument("--max-records", type=int, help="Stop after N new document records")
    questions_list.add_argument("--sleep", type=float, default=0.25)
    questions_list.add_argument("--no-download", action="store_true", help="Record metadata without downloading PDFs")
    questions_list.add_argument("--dry-run", action="store_true", help="Enumerate scoped dates without API document calls")
    questions_list.add_argument("--reset", action="store_true")
    questions_list.set_defaults(func=questions_list_cmd)

    cc = sub.add_parser("committees", help="Probe standing-committee reports")
    cc.add_argument("--topic", required=True, help="Path to topic profile JSON")
    cc.add_argument("--out", required=True, help="Output corpus directory")
    cc.add_argument("--house", choices=["both", "ls", "rs"], default="both")
    cc.add_argument(
        "--committees",
        help="Comma-separated committee slugs; default = all for the chosen house(s). "
        "RS aliases: culture -> transport (Transport, Tourism and Culture), "
        "environment -> science (Science and Technology, Environment, Forests and Climate Change)",
    )
    cc.add_argument("--lok-sabha-no", type=int, default=18, help="Lok Sabha number for LS reports (default 18)")
    cc.add_argument("--from-date")
    cc.add_argument("--to-date")
    cc.add_argument("--max-records", type=int, help="Stop after N new records per house crawl (smoke-test brake)")
    cc.add_argument("--sleep", type=float, default=0.25)
    cc.add_argument("--no-download", action="store_true")
    cc.add_argument("--reset", action="store_true")
    cc.set_defaults(func=committees_cmd)


    extract_deb = sub.add_parser(
        "extract-debates",
        help="Extract structured speeches from Lok Sabha debate PDFs into speeches.jsonl",
    )
    extract_deb.add_argument("--out", required=True, help="Corpus directory containing manifest.jsonl + downloaded PDFs")
    extract_deb.add_argument("--refresh", action="store_true", help="Force re-extraction even if speeches.jsonl exists")
    extract_deb.set_defaults(func=extract_debates_cmd)


    extract = sub.add_parser(
        "extract-answers",
        help="Extract structured question/answer and recommendation/response pairs from PDFs into answers.jsonl",
    )
    extract.add_argument("--out", required=True, help="Corpus directory containing manifest.jsonl + downloaded PDFs")
    extract.add_argument(
        "--refresh",
        action="store_true",
        help=(
            "Force re-extraction even if answers.jsonl exists. Sansad corpora only "
            "— a NeVA corpus (questions.jsonl) always re-extracts, except that an "
            "interrupted run resumes from where it stopped"
        ),
    )
    extract.add_argument(
        "--ocr",
        action="store_true",
        help=(
            "NeVA corpora only: re-read a document by rasterizing and running "
            "tesseract when its text layer either fails the reference check or "
            "yields no Q/A split. The result is accepted only if it recovers the "
            "reference, or splits where the text layer could not — never if it "
            "would cost a split the text layer already had. Needs poppler + "
            "tesseract with the `guj` model; costs about a second per page"
        ),
    )
    extract.add_argument(
        "--ocr-pages",
        type=int,
        default=1,
        help="Pages per document to OCR with --ocr (default 1 — the reference line is on page 1)",
    )
    extract.set_defaults(func=extract_answers_cmd)

    state_assembly = sub.add_parser(
        "state-assembly",
        help="Probe a NeVA state assembly portal (questions, members, papers to be laid).",
    )
    state_assembly.add_argument("--portal", help="Portal subdomain, e.g. gujarat")
    state_assembly.add_argument("--state", help="CMS state code, e.g. GJ")
    state_assembly.add_argument("--out", help="Output corpus directory (one subdirectory per portal when --all); required unless --list-portals")
    state_assembly.add_argument("--assemblies", default="15", help="Assembly numbers, e.g. 15 or 14-15")
    state_assembly.add_argument("--sleep", type=float, default=0.5)
    state_assembly.add_argument("--no-download", action="store_true")
    state_assembly.add_argument("--no-member-details", action="store_true", help="Skip per-member detail pages")
    state_assembly.add_argument("--sessions-limit", type=int, help="Stop after N sessions per assembly (smoke-test)")
    state_assembly.add_argument(
        "--all", action="store_true",
        help="Crawl every registered assembly portal (see --list-portals) instead of a single --portal/--state.",
    )
    state_assembly.add_argument(
        "--list-portals", action="store_true",
        help="Print the registered portal_code/state_code/chamber/state_name table and exit.",
    )
    state_assembly.set_defaults(func=state_assembly_cmd)

    state_assembly_probe = sub.add_parser(
        "state-assembly-probe",
        help="Data-depth coverage probe across registered NeVA portals (sessions/questions/papers/members counts).",
    )
    state_assembly_probe.add_argument("--out", help="Append one JSONL coverage record per portal to this file (also printed to stdout).")
    state_assembly_probe.add_argument("--portals", help="Comma-separated portal_codes to limit the probe to; default = all.")
    state_assembly_probe.add_argument("--include-councils", action="store_true", help="Include the 6 Legislative Council portals.")
    state_assembly_probe.add_argument("--max-assembly", type=int, default=20, help="Highest assembly number to scan per portal.")
    state_assembly_probe.add_argument("--sleep", type=float, default=0.5)
    state_assembly_probe.set_defaults(func=state_assembly_probe_cmd)

    dpe_csr = sub.add_parser(
        "dpe-csr",
        help="Download DPE CPSE CSR documents via WordPress REST API.",
    )
    dpe_csr.add_argument("--out", required=True, help="Output directory")
    dpe_csr.add_argument(
        "--search",
        action="append",
        help="Search query for the Document Repository endpoint. Repeat it to merge several "
        "searches (default: 'csr' and 'corporate social responsibility').",
    )
    dpe_csr.add_argument("--max-pages", type=int, default=10, help="Max pages to fetch (default: 10).")
    dpe_csr.add_argument("--sleep", type=float, default=1.0)
    dpe_csr.add_argument(
        "--dry-run",
        action="store_true",
        help="Print manifest records without writing manifest.jsonl.",
    )
    dpe_csr.set_defaults(func=dpe_csr_cmd)

    mca_csr = sub.add_parser(
        "mca-csr",
        help="Download MCA CDM CSR company-spend CSV exports.",
    )
    mca_csr.add_argument("--out", required=True, help="Output directory")
    mca_csr.add_argument(
        "--years",
        required=True,
        help="Comma-separated financial years, e.g. 2022-23 or FY 2022-23",
    )
    mca_csr.add_argument("--sleep", type=float, default=2.0)
    mca_csr.add_argument(
        "--type-captcha",
        action="store_true",
        help="Open each captcha image and wait for you to type it. MCA asks for one per year.",
    )
    mca_csr.add_argument(
        "--dry-run",
        action="store_true",
        help="Print manifest records without opening a network session or writing manifest.jsonl.",
    )
    mca_csr.set_defaults(func=mca_csr_cmd)

    niti_ar = sub.add_parser(
        "niti-annual-report",
        help="Download NITI Aayog Annual Reports (English) with a provenance manifest.",
    )
    niti_ar.add_argument("--out", required=True, help="Output directory")
    niti_ar.add_argument(
        "--years",
        help="Comma-separated fiscal years, e.g. 2024-25,2023-24. Default: all available",
    )
    niti_ar.add_argument("--sleep", type=float, default=3.0)
    niti_ar.add_argument(
        "--dry-run", action="store_true", help="List reports without downloading"
    )
    niti_ar.set_defaults(func=niti_annual_report_cmd)

    dchb_town = sub.add_parser(
        "dchb-town",
        help="Read DCHB Town Release spreadsheets into urban amenity rows (public libraries).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Read one or more District Census Handbook Town Release spreadsheets\n"
            "(DH_2011_DCHB_Town_Release_<statecode>00.xlsx) into typed town rows.\n\n"
            "These files are STATE-level and ship inside every DCHB record in ORGI's\n"
            "NADA catalogue, so acquire them with `commoner-probe nada` first. About 36\n"
            "files cover India — the ~640 district PDFs are not needed for this.\n\n"
            "The values are COUNTS of facilities. The rural Village Amenities equivalent\n"
            "is an availability FLAG per village. Adding the two gives the widely-cited\n"
            "and wrong '~75,000 public libraries', because the rural figure counts\n"
            "villages that HAVE a library rather than libraries. Every row emitted here\n"
            "declares measure=count so the two cannot be confused silently."
        ),
        epilog=(
            "Examples:\n"
            "  # 1. Acquire a state's DCHB record (any district of that state will do)\n"
            "  commoner-probe nada --base-url https://censusindia.gov.in/nada \\\n"
            "      --out data/dchb --study DH_2011_2725_PART_A_DCHB_PUNE\n\n"
            "  # 2. Read the Town Release it shipped\n"
            "  commoner-probe dchb-town --out data/census-towns \\\n"
            "      data/dchb/docs/DH_2011_2725_PART_A_DCHB_PUNE/DH_2011_DCHB_Town_Release_2700.xlsx\n\n"
            "  # 3. Several states at once\n"
            "  commoner-probe dchb-town --out data/census-towns data/dchb/**/DH_2011_DCHB_Town_Release_*.xlsx\n"
        ),
    )
    dchb_town.add_argument("--out", required=True, help="Output directory")
    dchb_town.add_argument(
        "xlsx", nargs="+",
        help="Town Release .xlsx files, and/or Sikkim's per-district DCHB .zip "
             "(the latter needs: pip install commoner-probe[xls])",
    )
    dchb_town.set_defaults(func=dchb_town_cmd)

    nada = sub.add_parser(
        "nada",
        help="Acquire survey documentation from a NADA instance (questionnaires, methodology).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Acquire studies and their documents from a NADA (National Data Archive) "
            "instance. NADA is World Bank software, so one adapter serves many "
            "catalogues; pick one with --base-url. Verified instances:\n"
            "  https://microdata.gov.in/NADA    MoSPI, 187 studies (NSS, ASI, PLFS, ...)\n"
            "  https://censusindia.gov.in/nada  ORGI, 40,254 studies\n\n"
            "Acquires: DDI metadata (which carries the written sample design), the "
            "questionnaire / report / technical-document PDFs, and the variable and "
            "data-file listings.\n\n"
            "Does NOT acquire the microdata files themselves: those are login-gated, "
            "and this tool holds no credentials and implements no login. That is a "
            "deliberate posture, not a missing flag."
        ),
        epilog=(
            "Examples:\n"
            "  # 1. What collections does this instance carry?\n"
            "  commoner-probe nada --list-collections\n\n"
            "  # 2. See what a bounded search would fetch, without fetching it\n"
            "  commoner-probe nada --out data/nada --query NSS --max-studies 3 --dry-run\n\n"
            "  # 3. Acquire those three studies with their questionnaires and reports\n"
            "  commoner-probe nada --out data/nada --query NSS --max-studies 3\n\n"
            "  # 4. Extract text from what was downloaded (second pass, no network)\n"
            "  commoner-probe nada --out data/nada --extract-text\n\n"
            "Another NADA instance:\n"
            "  commoner-probe nada --base-url https://censusindia.gov.in/nada \\\n"
            "      --out data/census-nada --max-studies 5\n"
        ),
    )
    nada.add_argument("--out", help="Output directory (required unless --list-collections)")
    nada.add_argument(
        "--base-url",
        default=nada_mod.DEFAULT_BASE_URL,
        help="NADA instance root (default: %(default)s)",
    )
    nada.add_argument(
        "--list-collections", action="store_true", help="List the instance's collections and exit"
    )
    nada.add_argument("--collection", help="Restrict enumeration to one collection, e.g. PLFS")
    nada.add_argument("--query", help="Free-text catalogue search, e.g. NSS")
    nada.add_argument(
        "--study", action="append", help="Acquire one study by its DDI idno (repeatable)"
    )
    nada.add_argument(
        "--max-studies",
        type=int,
        help=(
            "REQUIRED for an enumeration run: how many studies to acquire. There is no "
            "default meaning 'all' and no --all flag — walking a whole government "
            "catalogue should be a number you chose. Re-running with a larger bound "
            "resumes rather than restarts"
        ),
    )
    nada.add_argument(
        "--max-docs-per-study",
        type=int,
        default=nada_mod.DEFAULT_MAX_DOCS_PER_STUDY,
        help="Documents to download per study (default: %(default)s); the rest are listed",
    )
    nada.add_argument(
        "--no-download-docs", action="store_true", help="List documents without downloading them"
    )
    nada.add_argument(
        "--dry-run", action="store_true", help="Report what would be acquired; fetch nothing"
    )
    nada.add_argument(
        "--extract-text",
        action="store_true",
        help="Second pass: extract text from already-downloaded documents. Makes no network calls",
    )
    nada.add_argument(
        "--ocr",
        action="store_true",
        help="In the extraction pass, allow the OCR rung when the text layer yields nothing",
    )
    nada.add_argument("--sleep", type=float, default=2.0, help="Seconds between requests (default: %(default)s)")
    nada.set_defaults(func=nada_cmd)

    census = sub.add_parser(
        "census",
        help="Acquire ORGI / Census of India products from the data.gov.in API.",
    )
    census.add_argument("--out", required=True, help="Output directory")
    census.add_argument(
        "--surface",
        required=True,
        choices=("pca", "village-amenities", "town-amenities", "town-directory"),
        help=(
            "Census product. `pca` (Primary Census Abstract) carries population, "
            "households, age 0-6 and Scheduled Caste / Scheduled Tribe counts down to "
            "ward level; `village-amenities` and `town-amenities` are settlement "
            "facility tables; `town-directory` is a place INDEX with no amenity columns"
        ),
    )
    census.add_argument("--year", help="Census vintage, e.g. 2011 (the catalogue carries 2001 and 2011)")
    census.add_argument(
        "--max-records", dest="max_resources", type=int, help="Stop after N resources"
    )
    census.add_argument(
        "--max-rows", type=int, help="Stop after N rows per resource (smoke-test brake)"
    )
    census.add_argument(
        "--api-key",
        help=(
            "data.gov.in key. Defaults to $DATA_GOV_IN_KEY, then the org's shared secrets "
            "file. The public sample key is refused for real runs: it is shared and "
            "rate-limited, so a corpus pass would throttle part-way and read as a flaky source"
        ),
    )
    census.add_argument("--sleep", type=float, default=1.0)
    census.add_argument(
        "--dry-run", action="store_true", help="List resources without downloading rows"
    )
    census.set_defaults(func=census_cmd)

    mines_dmft = sub.add_parser(
        "mines-dmft",
        help="Download Ministry of Mines / Odisha DMFT raw source files.",
    )
    mines_dmft.add_argument("--out", required=True, help="Output directory")
    mines_dmft.add_argument(
        "--sources",
        default="mines-gov-in,odisha",
        help="Comma-separated sources: mines-gov-in, odisha",
    )
    mines_dmft.add_argument("--sleep", type=float, default=1.0)
    mines_dmft.add_argument(
        "--ministry-endpoints",
        help="Optional comma-separated Ministry endpoint filenames for focused runs.",
    )
    mines_dmft.add_argument(
        "--odisha-endpoints",
        help="Optional comma-separated Odisha endpoint filenames for focused runs.",
    )
    mines_dmft.add_argument(
        "--dry-run",
        action="store_true",
        help="Print manifest records without opening network sessions or writing manifest.jsonl.",
    )
    mines_dmft.set_defaults(func=mines_dmft_cmd)

    rera = sub.add_parser(
        "rera",
        help=(
            "Download a state RERA project listing "
            "(KA: Bengaluru Urban by default; HR: Gurugram by default; "
            "TN: registered buildings by default)."
        ),
    )
    rera.add_argument(
        "--state",
        required=True,
        help="State code. Registered: " + ", ".join(sorted(RERA_STATES)) + ".",
    )
    rera.add_argument(
        "--out", help="Output directory (not needed with --list-districts or --dry-run)"
    )
    rera.add_argument(
        "--district",
        action="append",
        help="District to fetch; repeat for several. Default: Bengaluru Urban.",
    )
    rera.add_argument(
        "--authority",
        action="append",
        help=(
            "Haryana only: authority to fetch, gurugram or panchkula (the rest of "
            "Haryana); repeat for both. Default: gurugram."
        ),
    )
    rera.add_argument(
        "--kind",
        action="append",
        help=(
            "Tamil Nadu only: listing to fetch, building or layout (the layout list is "
            "about 11 MB); repeat for both. Default: building."
        ),
    )
    rera.add_argument(
        "--year",
        help=(
            "Tamil Nadu only: registration year, such as 2025. Default: the portal's "
            "current year. An older year posts the page's token back, which needs "
            "commoner-probe[http]."
        ),
    )
    rera.add_argument(
        "--all-districts",
        action="store_true",
        help="Fetch every district in the portal's own list (reads the 6.5 MB form page first).",
    )
    rera.add_argument(
        "--list-districts",
        action="store_true",
        help="Print the portal's district names, one per line, and exit.",
    )
    rera.add_argument(
        "--sleep",
        type=float,
        default=RERA_MIN_SLEEP_SEC,
        help=f"Seconds between requests (minimum {RERA_MIN_SLEEP_SEC:g}).",
    )
    rera.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the requests that would be made, without a network session or any output file.",
    )
    rera.set_defaults(func=rera_cmd)

    doe = sub.add_parser(
        "doe-pay-allowances",
        help=(
            "Download the DoE 'Annual Report on Pay and Allowances of Central "
            "Government Civilian Employees' series (doe.gov.in)."
        ),
    )
    doe.add_argument("--out", required=True, help="Output directory")
    doe.add_argument(
        "--years",
        help="Comma-separated report years to fetch, e.g. 2022-23,2023-24; default = all listed",
    )
    doe.add_argument(
        "--sleep",
        type=float,
        default=3.0,
        help="Pause between requests; doe.gov.in's WAF resets back-to-back requests (default: 3.0).",
    )
    doe.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch the listing page and print manifest records without downloading PDFs.",
    )
    doe.set_defaults(func=doe_pay_allowances_cmd)

    mospi = sub.add_parser(
        "mospi",
        help="Probe MoSPI eSankhyiki statistics API (PLFS/AISHE/UDISE/ASI/NAS/HCES). India egress required.",
    )
    mospi.add_argument("--list-datasets", action="store_true", help="Print registered datasets and exit")
    mospi.add_argument("--dataset", help="Dataset name, e.g. PLFS, UDISE, AISHE, HCES, NAS, ASI")
    mospi.add_argument("--indicators", action="store_true", help="Print the dataset's indicator list as JSONL")
    mospi.add_argument("--filters", action="store_true", help="Print valid filter values for the given --param selection")
    mospi.add_argument("--pull", action="store_true", help="Pull tidy rows to CSV with a provenance manifest row (default action)")
    mospi.add_argument("--dump-all", action="store_true", help="One pull per available year (all states per pull)")
    mospi.add_argument(
        "--param",
        action="append",
        metavar="KEY=VALUE",
        help="Query param, repeatable — e.g. --param indicator_code=41 --param state_code=8. Codes come from --filters; never guess them.",
    )
    mospi.add_argument("--years", help="Comma-separated years for --dump-all (default: every year the filter endpoint offers)")
    mospi.add_argument("--out", help="Output corpus directory (required for --pull / --dump-all)")
    mospi.add_argument("--max-rows", type=int, help="Stop after N rows per pull (smoke-test brake)")
    mospi.add_argument("--sleep", type=float, default=0.5)
    mospi.set_defaults(func=mospi_cmd)

    ddg = sub.add_parser(
        "ministry-ddg",
        help=(
            "Download a ministry's own 'Detailed Demands for Grants' (DDG) series "
            f"from its listing page. Registry: {', '.join(p.ministry_code for p in MINISTRY_DDG_PORTALS)}."
        ),
    )
    ddg.add_argument("--out", required=True, help="Output directory")
    ddg.add_argument(
        "--ministry-code",
        required=True,
        help="Registry code (see --help), or a new short slug when paired with --listing-url",
    )
    ddg.add_argument(
        "--listing-url",
        help="DDG listing-page URL for a ministry not yet in the registry (requires --ministry-name)",
    )
    ddg.add_argument(
        "--ministry-name",
        help="Human-readable ministry/department name, required with --listing-url",
    )
    ddg.add_argument(
        "--years",
        help="Comma-separated fiscal years to fetch, e.g. 2025-26,2026-27; default = all listed",
    )
    ddg.add_argument("--sleep", type=float, default=2.0, help="Pause between requests (default: 2.0)")
    ddg.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch the listing page and print manifest records without downloading PDFs.",
    )
    ddg.add_argument(
        "--wayback",
        action="store_true",
        help=(
            "Record each document's Internet Archive state in its manifest row "
            "(read-only: checks the capture index, never creates a capture)."
        ),
    )
    ddg.add_argument(
        "--wayback-save",
        dest="wayback_save",
        action="store_true",
        help=(
            "Also fire Save Page Now for each document URL. This WRITES to a public, "
            "effectively permanent archive — a separate opt-in, never implied by --wayback."
        ),
    )
    ddg.set_defaults(func=ministry_ddg_cmd)

    cag = sub.add_parser(
        "cag",
        help=(
            "Download CAG State Finance Accounts (Vol-II by default) from "
            "cag.gov.in's State-Accounts portal. Registry: "
            f"{len(CAG_ACCOUNTS_STATES)} States with a verified Vol-II."
        ),
    )
    cag.add_argument("--out", required=True, help="Output directory")
    cag.add_argument(
        "--state",
        default="all",
        help="State name or defuat_state_id, or 'all' (default) for the whole registry",
    )
    cag.add_argument(
        "--years",
        help="Comma-separated fiscal years to keep, e.g. 2023-24,2024-25 (default: all on the tab)",
    )
    cag.add_argument(
        "--volumes",
        default="II",
        help="Comma-separated volumes to keep: II (default), I, or I,II",
    )
    cag.add_argument("--sleep", type=float, default=2.0, help="Pause between requests (default: 2.0)")
    cag.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch the listing page(s) and print manifest records without downloading PDFs.",
    )
    cag.set_defaults(func=cag_cmd)

    courts = sub.add_parser(
        "courts",
        help=(
            "Search India court records. Default provider is the Indian Kanoon API "
            "(needs INDIAN_KANOON_TOKEN in the environment — paid, third-party). "
            "--ecourts instead runs a separately installed GPL-3.0 eCourts tool "
            "out-of-process; it is deliberately not a dependency of this MIT package."
        ),
    )
    courts.add_argument("--query", help="Indian Kanoon query text")
    courts.add_argument("--out", help="Output corpus directory; omit for a metadata preview with no writes")
    courts.add_argument("--doctypes", help="Court filter, e.g. supremecourt, delhi (API 'doctypes:' token)")
    courts.add_argument("--from-date", dest="from_date", help="DD-MM-YYYY (API format, not normalised)")
    courts.add_argument("--to-date", dest="to_date", help="DD-MM-YYYY (API format, not normalised)")
    courts.add_argument("--sort-by", dest="sort_by", choices=["mostrecent", "leastrecent"])
    courts.add_argument("--max-records", type=int, help="Stop after N results")
    courts.add_argument("--max-pages", type=int, default=1, help="Result pages per API call (API caps at 100)")
    courts.add_argument(
        "--download",
        action="store_true",
        help="Also fetch each result's original source file (a separate billed API call per document)",
    )
    courts.add_argument("--sleep", type=float, default=1.0)
    courts.add_argument("--dry-run", action="store_true", help="Print manifest records without writing them")
    courts.add_argument(
        "--ecourts",
        action="store_true",
        help="Run the external eCourts tool instead, and stamp its output with provenance",
    )
    courts.add_argument("--ecourts-cmd", dest="ecourts_cmd", help=f"Override ${'COMMONER_PROBE_ECOURTS_CMD'}")
    courts.add_argument(
        "--ecourts-arg",
        action="append",
        help="Argument passed through to the eCourts tool, repeatable",
    )
    courts.set_defaults(func=courts_cmd)

    render = sub.add_parser(
        "render",
        help=(
            "Fallback acquisition for JS-rendered portals a plain GET cannot read. "
            "Captures via headless browser and refuses to record success when it "
            "only got an empty app shell. Costly — not the default path."
        ),
    )
    render.add_argument("--url", required=True, help="Page to capture")
    render.add_argument("--out", help="Output corpus directory; omit for a dry run with no writes")
    render.add_argument("--wait-for", dest="wait_for", help="CSS selector to await before snapshotting")
    render.add_argument(
        "--require-text",
        action="append",
        help=(
            "Text the real page must contain, repeatable. The strong check — "
            "a length floor is a heuristic, a known string is a fact."
        ),
    )
    render.add_argument(
        "--min-text-chars",
        type=int,
        help="Visible-text floor after script/style removal (default 4000)",
    )
    render.add_argument("--engine", default="chromium", choices=["chromium", "firefox", "webkit"])
    render.add_argument("--timeout", type=float, default=45.0, help="Seconds per navigation step")
    render.add_argument("--dry-run", action="store_true", help="Print the record without writing anything")
    render.set_defaults(func=render_cmd)

    attendance = sub.add_parser(
        "attendance",
        help="Probe Lok Sabha member-wise sitting attendance (sansad.in native API).",
    )
    attendance.add_argument("--out", required=True, help="Output directory")
    attendance.add_argument("--loksabhas", default="18", help="Comma-separated Lok Sabha numbers, e.g. 17,18")
    attendance.add_argument(
        "--sessions",
        help="Comma-separated session numbers to limit to; default = all sessions in the catalog",
    )
    attendance.add_argument("--max-records", type=int, help="Stop after N new records (smoke-test brake)")
    attendance.add_argument("--sleep", type=float, default=0.5)
    attendance.add_argument(
        "--dry-run",
        action="store_true",
        help="List candidate (loksabha, session) windows without fetching attendance.",
    )
    attendance.set_defaults(func=attendance_cmd)

    myneta = sub.add_parser(
        "myneta",
        help="Probe ADR/MyNeta Lok Sabha 2024 candidate affidavit summaries (myneta.info).",
    )
    myneta.add_argument("--out", required=True, help="Output directory")
    myneta.add_argument(
        "--constituency-ids",
        help="Comma-separated MyNeta constituency_id values to limit to; default = all 543",
    )
    myneta.add_argument("--max-records", type=int, help="Stop after N new candidate records (smoke-test brake)")
    myneta.add_argument("--sleep", type=float, default=1.0)
    myneta.add_argument(
        "--dry-run",
        action="store_true",
        help="List candidate IDs per constituency without fetching affidavit pages.",
    )
    myneta.set_defaults(func=myneta_cmd)

    prs = sub.add_parser(
        "prs",
        help="Probe PRS Legislative Research surfaces for internal research.",
    )
    prs.add_argument("--out", required=True, help="Output corpus directory")
    prs.add_argument(
        "--surface",
        choices=["mp-track", "bill-track", "report-summaries", "vital-stats"],
        default="mp-track",
        help=(
            "PRS surface to acquire. mp-track: per-MP participation CSV "
            "(--house/--loksabhas apply). bill-track: the full Bills listing, "
            "one row per bill, single request, metadata only. "
            "report-summaries / vital-stats: the policy publication listings, "
            "one row per item; --download also fetches each PDF."
        ),
    )
    prs.add_argument("--house", choices=["ls", "rs", "both"], default="ls")
    prs.add_argument("--loksabhas", default="18", help="Comma-separated Lok Sabha numbers, e.g. 17,18")
    prs.add_argument("--max-records", type=int, help="Stop after N new rows (smoke-test brake)")
    prs.add_argument(
        "--download",
        action="store_true",
        help="Retain the source CSV under csv/prs-mp-track and stamp sha256.",
    )
    prs.add_argument(
        "--sleep",
        type=float,
        default=PRS_CRAWL_DELAY_SEC,
        help=f"Pause between PRS requests; robots.txt declares Crawl-delay {PRS_CRAWL_DELAY_SEC:g}.",
    )
    prs.add_argument(
        "--dry-run",
        action="store_true",
        help="Discover source CSV URLs without fetching CSV rows or writing manifest.jsonl.",
    )
    prs.set_defaults(func=prs_cmd)

    document_listing = sub.add_parser(
        "document-listing",
        help="List the documents of a government web page, across all its pages, and save them if asked.",
        epilog="example: document-listing --out data/external-debt --url https://dea.gov.in/reports-external-debt",
    )
    document_listing.add_argument("--out", required=True, help="Output directory")
    document_listing.add_argument("--url", required=True, help="The first page of the list")
    document_listing.add_argument("--match", metavar="REGEX", help="Keep only the titles that fit this pattern")
    document_listing.add_argument("--download", action="store_true", help="Save the files. Without this, only list them")
    document_listing.add_argument("--max-bytes", type=int, default=MAX_RESPONSE_BYTES,
                                  help="Refuse a file larger than this (default: 536870912)")
    document_listing.add_argument("--sleep", type=float, default=2.0, help="Seconds between requests")
    document_listing.add_argument("--dry-run", action="store_true", help="Print the records without writing anything")
    document_listing.set_defaults(func=document_listing_cmd)

    dataverse = sub.add_parser(
        "dataverse",
        help="Record the files of one Dataverse dataset, and save them if asked. Checks each checksum.",
        epilog="example: dataverse --out data/pisa --doi doi:10.7910/DVN/VCIN8G --all",
    )
    dataverse.add_argument("--out", required=True, help="Output directory")
    dataverse.add_argument("--doi", required=True, help="The dataset's DOI, e.g. doi:10.7910/DVN/VCIN8G")
    dataverse.add_argument("--host", default=DEFAULT_HOST, help=f"The repository (default: {DEFAULT_HOST})")
    chosen = dataverse.add_mutually_exclusive_group()
    chosen.add_argument("--files", nargs="+", metavar="FILE", help="Save these files, by name or by id")
    chosen.add_argument("--all", action="store_true", help="Save every file. Without this or --files, only list them")
    dataverse.add_argument("--max-bytes", type=int, default=MAX_RESPONSE_BYTES,
                           help="Refuse a file larger than this (default: 536870912)")
    dataverse.add_argument("--force", action="store_true", help="Fetch again, even when the file on disk is right")
    dataverse.add_argument("--sleep", type=float, default=1.0, help="Seconds between downloads")
    dataverse.add_argument("--dry-run", action="store_true", help="Print the records without writing anything")
    dataverse.set_defaults(func=dataverse_cmd)

    dspace = sub.add_parser(
        "dspace",
        help="Record items, and files if asked, from a DSpace 7 or later repository's REST API.",
        epilog=(
            "example: dspace --out data/elibrary --base-url https://elibrary.sansad.in "
            "--portal-name elibrary --query 'dc.date.issued:2000-08-11 AND "
            "dc.identifier.questionnumber:3127' --download"
        ),
    )
    dspace.add_argument("--out", required=True, help="Output directory")
    dspace.add_argument("--base-url", required=True, help="Repository root, e.g. https://elibrary.sansad.in")
    dspace.add_argument("--portal-name", required=True, help="Short slug for this repository, e.g. elibrary")
    dspace.add_argument("--query", help="Solr query, e.g. 'dc.date.issued:2000-08-11'")
    dspace.add_argument("--scope", help="UUID or handle of one community or collection")
    dspace.add_argument("--max-records", type=int, help="Stop after N new records")
    dspace.add_argument("--page-size", type=int, default=100, help="Items per listing page (default: 100)")
    dspace.add_argument("--sleep", type=float, default=1.0, help="Seconds between requests")
    dspace.add_argument("--download", action="store_true", help="Save the files too")
    dspace.add_argument("--dry-run", action="store_true", help="Print the records without writing anything")
    dspace.set_defaults(func=dspace_cmd)

    legacy_dspace = sub.add_parser(
        "legacy-dspace",
        help=(
            "Probe a legacy DSpace (XMLUI/JSPUI) portal with no working REST API "
            "via its browse index and item/bitstream pages."
        ),
    )
    legacy_dspace.add_argument("--out", required=True, help="Output directory")
    legacy_dspace.add_argument("--base-url", required=True, help="Portal base URL, e.g. https://aladigitallibrary.in")
    legacy_dspace.add_argument("--portal-name", required=True, help="Short slug for this portal, e.g. assam-ala")
    legacy_dspace.add_argument(
        "--handle-prefix",
        default=DEFAULT_HANDLE_PREFIX,
        help=f"DSpace handle prefix (default: {DEFAULT_HANDLE_PREFIX})",
    )
    legacy_dspace.add_argument(
        "--browse-type",
        default="dateissued",
        help="Browse index type to paginate, e.g. dateissued, title (default: dateissued)",
    )
    legacy_dspace.add_argument("--rpp", type=int, default=100, help="Results per browse page")
    legacy_dspace.add_argument("--max-records", type=int, help="Stop after N new records (smoke-test brake)")
    legacy_dspace.add_argument("--sleep", type=float, default=1.0)
    legacy_dspace.add_argument("--download", action="store_true", help="Download bitstream PDFs (metadata-only by default)")
    legacy_dspace.add_argument(
        "--dry-run",
        action="store_true",
        help="List candidate handles from the browse index without fetching item pages.",
    )
    legacy_dspace.set_defaults(func=legacy_dspace_cmd)

    koha = sub.add_parser(
        "koha",
        help="Enumerate held items through a Koha public REST API and optionally fetch MARC.",
    )
    koha.add_argument("--out", required=True, help="Output corpus directory")
    koha.add_argument("--base-url", required=True, help="Koha portal base URL")
    koha.add_argument("--portal-name", required=True, help="Short lowercase slug for this portal")
    koha.add_argument(
        "--per-page",
        type=int,
        choices=range(1, 1001),
        default=1000,
        metavar="N",
        help="Held items per API page, from 1 to 1000 (default: 1000)",
    )
    koha.add_argument(
        "--embed",
        action="append",
        default=["biblio"],
        metavar="FIELD",
        help="Repeatable x-koha-embed field (default: biblio)",
    )
    koha.add_argument(
        "--marc",
        action="store_true",
        help="Fetch MARC-in-JSON once per distinct held biblio",
    )
    koha.add_argument(
        "--max-records",
        type=int,
        help="Stop after N new held-item rows; does not bound MARC",
    )
    koha.add_argument("--sleep", type=float, default=1.0)
    koha.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch page 1, print live held-item counts and five rows, and write nothing",
    )
    koha.set_defaults(func=koha_cmd)

    nai = sub.add_parser(
        "abhilekh-patal",
        help=(
            "Probe the National Archives of India catalogue (Abhilekh Patal). "
            "Catalogue metadata only — the scans are behind a paid ordering "
            "flow. Requires India-region egress."
        ),
    )
    nai.add_argument("--out", required=True, help="Output corpus directory")
    nai.add_argument("--query", required=True, help="Catalogue search term")
    nai.add_argument("--max-records", type=int, help="Stop after N new records")
    nai.add_argument("--max-pages", type=int, help="Stop after N result pages (10 records each)")
    nai.add_argument("--sleep", type=float, help="Pause between requests (default 2s)")
    nai.add_argument(
        "--user-agent",
        help=(
            "Identity to present. The site's WAF challenges every "
            "commoner-probe User-Agent, so acquisition requires choosing one "
            "deliberately; whatever is used is stamped into each record."
        ),
    )
    nai.add_argument("--dry-run", action="store_true", help="Print records without writing anything")
    nai.set_defaults(func=abhilekh_patal_cmd)

    wayback = sub.add_parser(
        "wayback",
        help=(
            "List a URL's Internet Archive capture history from the CDX index "
            "(what the archive already holds, and when the page changed)."
        ),
    )
    wayback.add_argument("--out", required=True, help="Output corpus directory")
    wayback.add_argument("--url", required=True, help="URL, host, or path to query")
    wayback.add_argument(
        "--prefix",
        action="store_true",
        help="Match everything under the URL rather than that exact URL.",
    )
    wayback.add_argument("--from-date", dest="from_date", help="Earliest capture; a year, year-month, or full 14-digit stamp")
    wayback.add_argument("--to-date", dest="to_date", help="Latest capture; same formats as --from-date")
    wayback.add_argument(
        "--collapse-digest",
        action="store_true",
        help="Drop consecutive captures with unchanged content — when the page CHANGED, not when it was crawled.",
    )
    wayback.add_argument(
        "--only-ok",
        action="store_true",
        help="Keep HTTP 200 captures only, dropping redirects and error pages.",
    )
    wayback.add_argument("--max-records", type=int, help="Stop after N captures")
    wayback.add_argument("--sleep", type=float, default=1.0, help="Pause between CDX requests")
    wayback.add_argument("--dry-run", action="store_true", help="Print records without writing anything")
    wayback.set_defaults(func=wayback_cmd)

    doctor = sub.add_parser(
        "doctor",
        help=(
            "Compare the source version, the installed metadata and any declared "
            "pin. Exits 1 when two KNOWN numbers disagree, and when a "
            "--requirements file declares this package without an exact pin."
        ),
        epilog=(
            "Examples:\n"
            "  commoner-probe doctor\n"
            "  commoner-probe doctor --requirements path/to/consumer/requirements.txt\n"
            "\n`importlib.metadata` serves the version recorded at INSTALL time, not the "
            "one in the tree in front of you, so a stale editable install silently "
            "invalidates every version gate built on it. One venv shared across "
            "worktrees reports whichever tree was installed last."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    doctor.add_argument("--requirements", action="append",
                       help="A requirements file to read a pin from; repeatable")
    doctor.set_defaults(func=doctor_cmd)

    wayback_recover = sub.add_parser(
        "wayback-recover",
        help=(
            "Recover the BYTES of documents whose live URLs are gone, choosing the "
            "largest COMPLETE capture rather than the newest."
        ),
        epilog=(
            "Examples:\n"
            "  # one dead PDF, verified complete\n"
            "  commoner-probe wayback-recover --out data/pab --url "
            "https://dsel.education.gov.in/sites/default/files/AN_PAB_2018_2019.pdf\n"
            "  # every PDF the archive holds under one host\n"
            "  commoner-probe wayback-recover --out data/pab --host "
            "dsel.education.gov.in --match '\\.pdf$'\n"
            "\nThe newest capture is often a truncated re-crawl, so `--prefer largest` "
            "is the default and a PDF is checked for its %%EOF before it is accepted."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    wayback_recover.add_argument("--out", required=True, help="Output corpus directory")
    wayback_recover.add_argument("--url", action="append", help="A URL to recover; repeatable")
    wayback_recover.add_argument("--urls", help="File of URLs, one per line")
    wayback_recover.add_argument("--host", help="Recover everything the index holds under this host")
    wayback_recover.add_argument("--match", help="Regex the URL must match (host mode)")
    wayback_recover.add_argument("--prefer", choices=("largest", "newest"), default="largest",
                                 help="Which capture to try first. Default: largest")
    wayback_recover.add_argument("--verify", choices=("pdf", "none"), default="pdf",
                                 help="Completeness check applied to the bytes. Default: pdf")
    wayback_recover.set_defaults(func=wayback_recover_cmd)

    shrug = sub.add_parser(
        "shrug",
        help="List the SHRUG catalogue, or fetch a named preset with a sha256 manifest.",
        epilog=(
            "Examples:\n"
            "  commoner-probe shrug --list-presets\n"
            "  commoner-probe shrug --out data/shrug --preset caste\n"
            "\nA shrid is not a village: it can contain several Census villages, so a "
            "per-unit rate on these rows is per shrid. The public-library variable "
            "exists only in the 2011 village directory."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    shrug.add_argument("--out", help="Output corpus directory (required to fetch)")
    shrug.add_argument("--preset", help="Preset to fetch, such as caste or census-directories")
    shrug.add_argument("--list-tables", action="store_true", help="Print the live catalogue")
    shrug.add_argument("--list-presets", action="store_true", help="Print the preset names")
    shrug.set_defaults(func=shrug_cmd)

    go_register = sub.add_parser(
        "go-register",
        help="Search a NIC Government Orders Issue Register and fetch the order documents.",
        epilog=(
            "Examples:\n"
            "  # is the host reachable at all? never judge this from a HEAD\n"
            "  commoner-probe go-register --reachable\n"
            "  # School Education orders of one day, with their PDFs\n"
            "  commoner-probe go-register --out data/goir --department SE \\\n"
            "      --from-date 13-05-2025 --to-date 13-05-2025 --download\n"
            "\nDates are dd-mm-yyyy with HYPHENS. A slashed or impossible date returns "
            "the blank search form with HTTP 200, which is indistinguishable from no such "
            "order. A positive control therefore runs before any empty result is reported."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    go_register.add_argument("--out", default=".", help="Directory for the order documents")
    go_register.add_argument("--base-url", dest="base_url", help="Another state's deployment")
    go_register.add_argument("--department", help="Registered department code, such as SE")
    go_register.add_argument("--from-date", dest="from_date", help="dd-mm-yyyy")
    go_register.add_argument("--to-date", dest="to_date", help="dd-mm-yyyy")
    go_register.add_argument("--go-no", dest="go_no", help="Order number")
    go_register.add_argument("--go-type", dest="go_type", default="-1",
                             help="1 MS, 2 RT, -1 every type. Default: -1")
    go_register.add_argument("--text", help="Free-text search over the abstract")
    go_register.add_argument("--download", action="store_true", help="Fetch each order document")
    go_register.add_argument("--reachable", action="store_true",
                             help="Report whether the host serves, and exit")
    go_register.add_argument("--control-department", dest="control_department",
                             help="Department of a record this deployment already holds")
    go_register.add_argument("--control-date", dest="control_date",
                             help="Date of that record, dd-mm-yyyy")
    go_register.add_argument("--control-go-no", dest="control_go_no",
                             help="Order number of that record")
    go_register.add_argument("--control-go-type", dest="control_go_type", default="-1",
                             help="Order type of that record. Default: -1")
    go_register.add_argument("--no-control", action="store_true",
                             help="Skip the positive control. An empty result then proves nothing.")
    go_register.add_argument("--timeout", type=float, default=120)
    go_register.set_defaults(func=go_register_cmd)

    budget = sub.add_parser(
        "budget",
        help="Download Union Budget SBE spreadsheets and RBI State-Finances source files.",
    )
    budget.add_argument("--out", required=True, help="Output directory")
    budget.add_argument(
        "--sources",
        default="union-budget",
        help="Comma-separated sources: union-budget, rbi-state-finances",
    )
    budget.add_argument(
        "--demands",
        default="101",
        help="Comma-separated Union Budget demand numbers, e.g. 101,1,33",
    )
    budget.add_argument(
        "--rbi-url",
        default=RBI_STATE_FINANCES_URL,
        help="RBI State-Finances publication page to discover documents from.",
    )
    budget.add_argument("--sleep", type=float, default=1.0)
    budget.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print manifest records without writing manifest.jsonl. Fully offline "
            "for union-budget; rbi-state-finances still fetches the index page to enumerate."
        ),
    )
    budget.set_defaults(func=budget_cmd)

    ckan = sub.add_parser(
        "ckan",
        help="Download the resources of datasets on a CKAN open-data portal, such as data.opencity.in.",
    )
    ckan.add_argument("--out", required=True, help="Output directory")
    ckan.add_argument(
        "--base-url",
        required=True,
        help="CKAN portal root, for example https://data.opencity.in",
    )
    ckan.add_argument(
        "--dataset",
        action="append",
        required=True,
        help="Dataset slug. Repeat the flag for more than one dataset.",
    )
    ckan.add_argument(
        "--formats",
        default=None,
        help="Comma-separated resource formats to keep, for example CSV,XLSX. Default: every format.",
    )
    ckan.add_argument(
        "--sleep",
        type=float,
        default=CKAN_CRAWL_DELAY_SEC,
        help="Seconds between requests. Default: %(default)s, the portal's crawl delay.",
    )
    ckan.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print manifest records without downloading or writing manifest.jsonl. "
            "Still calls the portal's package_show to list each dataset."
        ),
    )
    ckan.set_defaults(func=ckan_cmd)

    datamart = sub.add_parser(
        "datamart",
        help="List or fetch files from the Environment and Climate Change Canada Datamart file API.",
    )
    datamart.add_argument("--out", default=None, help="Output directory (required with --path)")
    datamart.add_argument(
        "--path",
        action="append",
        help="Datamart file path, no leading slash. Repeat the flag for more than one file.",
    )
    datamart.add_argument(
        "--list",
        metavar="DIR",
        default=None,
        help="List one Datamart directory instead of fetching.",
    )
    datamart.add_argument(
        "--max-mb",
        type=float,
        default=500.0,
        help="Refuse a file larger than this many MiB. Default: %(default)s.",
    )
    datamart.add_argument(
        "--refresh",
        action="store_true",
        help="Fetch again even when the file is already stored and intact. The new copy goes in a new run directory.",
    )
    datamart.set_defaults(func=datamart_cmd)

    arcgis = sub.add_parser(
        "arcgis-query",
        help="Query an ArcGIS REST layer, paging until every feature is stored.",
    )
    arcgis.add_argument("--layer-url", required=True, help="Layer URL, without /query.")
    arcgis.add_argument("--out", required=True, help="Output directory.")
    arcgis.add_argument("--where", default="1=1", help="SQL where clause. Default: %(default)s.")
    arcgis.add_argument("--out-fields", default="*", help="Fields to return. Default: %(default)s.")
    arcgis.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
        help="Envelope filter in WGS84.",
    )
    arcgis.add_argument("--no-geometry", action="store_true", help="Do not return geometry.")
    arcgis.add_argument("--out-sr", type=int, default=4326, help="Output spatial reference. Default: %(default)s.")
    arcgis.add_argument("--page-size", type=int, default=2000, help="Records per page. Default: %(default)s.")
    arcgis.set_defaults(func=arcgis_query_cmd)

    sec_submissions = sub.add_parser(
        "sec-submissions",
        help="Fetch the SEC EDGAR submissions JSON for one company (CIK).",
    )
    sec_submissions.add_argument("--cik", required=True, help="Company CIK. Zero-padded to 10 digits.")
    sec_submissions.add_argument("--out", required=True, help="Output directory.")
    sec_submissions.add_argument(
        "--contact",
        required=True,
        help="Email or URL for the User-Agent. SEC requires it.",
    )
    sec_submissions.set_defaults(func=sec_submissions_cmd)

    portal_page = sub.add_parser(
        "portal-page",
        help="Store one public web page (HTML or JSON) exactly as received.",
    )
    portal_page.add_argument("--url", required=True, help="Page URL.")
    portal_page.add_argument("--out", required=True, help="Output directory.")
    portal_page.add_argument(
        "--expect",
        required=True,
        choices=["html", "json"],
        help="What the page should be. A JSON expectation refuses an HTML or challenge page.",
    )
    portal_page.set_defaults(func=portal_page_cmd)

    municipal_budget = sub.add_parser(
        "municipal-budget",
        help="Download the budget documents that GNCTD and MCD list on their finance pages.",
    )
    municipal_budget.add_argument("--out", default=None, help="Output directory. Required unless --list-portals.")
    selector = municipal_budget.add_mutually_exclusive_group(required=True)
    selector.add_argument(
        "--portal",
        default=None,
        help="Comma-separated portal codes. Run --list-portals to see them.",
    )
    selector.add_argument(
        "--city",
        default=None,
        help="Comma-separated city names, for example delhi. Runs every portal of each city.",
    )
    selector.add_argument(
        "--list-portals",
        action="store_true",
        help="Print each portal's code, city, body, and template, then exit.",
    )
    municipal_budget.add_argument(
        "--sleep",
        type=float,
        default=2.0,
        help="Seconds between requests. Default: %(default)s.",
    )
    municipal_budget.add_argument(
        "--max-menu-guides",
        type=int,
        default=MAX_MENU_GUIDES,
        help="Most MCD menu guides to fetch in one crawl. Default: %(default)s.",
    )
    municipal_budget.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print manifest records without downloading or writing manifest.jsonl. "
            "Still fetches the index pages to list the documents."
        ),
    )
    municipal_budget.set_defaults(func=municipal_budget_cmd)

    udise_docs = sub.add_parser(
        "udise-docs",
        help="UDISE+ public documents: Data Capture Formats, annual reports, metadata.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Acquire the documents the UDISE+ portal serves without an account:\n"
            "the Data Capture Format for each year from DISE 2009-10 to UDISE+\n"
            "2026-27, the annual report booklets, the metadata dictionaries and\n"
            "the departmental letters. 86 documents.\n\n"
            "These say what the microdata MEANS. A figure from the Data Sharing\n"
            "Portal is uninterpretable without the form its enumerator filled in."
        ),
        epilog=(
            "Examples:\n"
            "  # 1. Everything\n"
            "  commoner-probe udise-docs --out data/udise-docs\n\n"
            "  # 2. Only the annual reports and letters\n"
            "  commoner-probe udise-docs --out data/udise-docs --folders dcf2021\n\n"
            "  # 3. What a run would fetch, without fetching\n"
            "  commoner-probe udise-docs --out data/udise-docs --dry-run\n\n"
            "Two traps this handles, both verified live:\n"
            "  - the endpoint answers a .pdf request with a JSON envelope\n"
            "    holding base64, under Content-Type: application/json\n"
            "  - a name that has left the Angular bundle answers 200 with a body\n"
            "    that is not a PDF, so the status code alone cannot detect it\n"
        ),
    )
    udise_docs.add_argument("--out", required=True, help="Output corpus directory")
    udise_docs.add_argument(
        "--folders",
        help="Comma-separated endpoint folders: UploadedFiles, dcf2021, pdfFiles. "
             "Default: all three.",
    )
    udise_docs.add_argument(
        "--max-records", type=int,
        help="Stop after N documents (smoke-test brake).",
    )
    udise_docs.add_argument("--sleep", type=float, default=1.0)
    udise_docs.add_argument(
        "--dry-run", action="store_true",
        help="Emit one planning record per document without fetching.",
    )
    udise_docs.set_defaults(func=udise_docs_cmd)
    mirror = sub.add_parser(
        "mirror",
        help="Mirror one host to disk with a sha256 manifest and a page index.",
        description=(
            "Walk one host, save every page and document it serves, and write\n"
            "three artefacts as the walk runs: manifest.jsonl (provenance and\n"
            "resume state), MANIFEST.txt (sha256 path bytes url) and INDEX.md\n"
            "(one line per page).\n\n"
            "Use it when the source is one author's body of work rather than an\n"
            "API. It reads server-rendered HTML; a site that needs a browser is\n"
            "`commoner-probe render`."
        ),
        epilog=(
            "Examples:\n"
            "  # 1. Mirror a site, bounded to 30 minutes\n"
            "  commoner-probe mirror https://example.gov.in --out data/example --deadline 1800\n\n"
            "  # 2. Resume into the same directory; nothing the manifest vouches for is refetched\n"
            "  commoner-probe mirror https://example.gov.in --out data/example --deadline 1800\n\n"
            "  # 3. Re-hash every file the manifest names\n"
            "  commoner-probe mirror --verify --out data/example\n"
        ),
    )
    mirror.add_argument("url", nargs="?", help="Any URL on the host to mirror; omit with --verify")
    mirror.add_argument("--out", required=True, help="Output directory")
    mirror.add_argument(
        "--deadline", type=float,
        help="Stop after N seconds. The artefacts are current at every moment, "
             "so a bounded run is resumable rather than wasted.",
    )
    mirror.add_argument(
        "--max-pages", type=int,
        help="Stop after N fetches (smoke-test brake). The frontier is left unwalked.",
    )
    mirror.add_argument(
        "--sleep", type=float, default=2.0,
        help="Seconds between requests to the host (default: 2.0).",
    )
    mirror.add_argument(
        "--verify", action="store_true",
        help="Re-hash every file the manifest names and exit non-zero on any "
             "disagreement. Does not fetch.",
    )
    mirror.set_defaults(func=mirror_cmd)

    bills = sub.add_parser(
        "bills",
        help="Probe sansad.in bills / legislation (api_rs/legislation/getBills).",
    )
    bills.add_argument("--out", required=True, help="Output corpus directory")
    bills.add_argument("--house", choices=["both", "ls", "rs"], default="both")
    bills.add_argument(
        "--bill-type",
        default="",
        help="Filter by bill type, e.g. 'Government' or 'Private Member'; default = all types.",
    )
    bills.add_argument("--max-records", type=int, help="Stop after N new records per house (smoke-test brake)")
    bills.add_argument("--api-url", default=BILLS_API, help="Override the bills API base URL.")
    bills.add_argument("--sleep", type=float, default=0.5)
    bills.add_argument(
        "--dry-run",
        action="store_true",
        help="Emit one planning record per house without fetching.",
    )
    bills.add_argument(
        "--download",
        action="store_true",
        help="Also fetch each bill's documents (as-introduced text, passed "
             "versions, gazette, synopsis, committee report, errata). OFF by "
             "default: a full catalogue carries about 10,500 files.",
    )
    bills.add_argument(
        "--retry-failed",
        action="store_true",
        help="Re-request the documents the manifest records as failed. Without "
             "it a resume skips every URL whose outcome is already stored, "
             "which is what makes a resume finish: 29 dead URLs in one live "
             "corpus cost about 3 minutes each on every run.",
    )
    bills.set_defaults(func=bills_cmd)

    indiacode = sub.add_parser(
        "indiacode",
        help="Probe India Code (indiacode.nic.in) state Acts + amendments/rules/notifications.",
    )
    _add_indiacode_crawl_args(indiacode)
    indiacode.set_defaults(func=indiacode_crawl_cmd)
    ic_sub = indiacode.add_subparsers(dest="indiacode_command")

    ic_crawl = ic_sub.add_parser("crawl", help="Full state crawl (existing behavior)")
    _add_indiacode_crawl_args(ic_crawl)
    ic_crawl.set_defaults(func=indiacode_crawl_cmd)

    ic_query = ic_sub.add_parser("query", help="Query India Code browse index for specific Acts.")
    ic_query.add_argument("--out", help="Output corpus directory")
    ic_query.add_argument("--states", help="Comma-separated state names")
    ic_query.add_argument("--all-states", action="store_true", help="Probe every registered state")
    ic_query.add_argument("--query", help="Regex to match Act short titles")
    ic_query.add_argument("--exclude", help="Regex to exclude from matched titles")
    ic_query.add_argument("--public-libraries", action="store_true", help="Use built-in Public Libraries Act registry and query fallback")
    ic_query.add_argument("--max-acts", type=int, help="Stop after N Acts per state (smoke-test brake)")
    ic_query.add_argument("--no-download", action="store_true", help="Record instruments without downloading PDFs")
    ic_query.add_argument("--rpp", type=int, default=100, help="Results per browse page (India Code enumeration)")
    ic_query.add_argument("--sleep", type=float, default=1.0)
    ic_query.add_argument(
        "--dry-run",
        action="store_true",
        help="Emit one planning record per state without fetching.",
    )
    ic_query.set_defaults(func=indiacode_query_cmd)

    debates = sub.add_parser(
        "debates",
        help="Probe Lok Sabha/Rajya Sabha per-day floor-debate transcript PDFs.",
    )
    debates.add_argument("--out", required=True, help="Output corpus directory")
    debates.add_argument("--house", choices=["ls", "rs", "both"], default="ls", help="House to probe; default = ls")
    debates.add_argument("--loksabhas", default="18", help="Comma-separated Lok Sabha numbers, e.g. 17,18")
    debates.add_argument("--sessions", help="Comma-separated session numbers to limit to; default = all")
    debates.add_argument("--from-date", help="ISO date lower bound (YYYY-MM-DD)")
    debates.add_argument("--to-date", help="ISO date upper bound (YYYY-MM-DD)")
    debates.add_argument("--max-records", type=int, help="Stop after N new records (smoke-test brake)")
    debates.add_argument("--download", action="store_true", help="Download each day's transcript PDF (+ sha256)")
    debates.add_argument(
        "--official", action="store_true",
        help="Rajya Sabha: read the official date-wise debates, 1952 onwards, in every version",
    )
    debates.add_argument("--api-url", default=LS_DEBATE_API, help="Override the Lok Sabha debate API base URL.")
    debates.add_argument("--rs-api-url", default=RS_DEBATE_API, help="Override the Rajya Sabha debate API base URL.")
    debates.add_argument("--sleep", type=float, default=0.5)
    debates.add_argument(
        "--dry-run",
        action="store_true",
        help="List candidate sitting dates (from the session catalog) without fetching per-day PDFs.",
    )
    debates.set_defaults(func=debates_cmd)

    assurances = sub.add_parser(
        "assurances",
        help="Record the Government Assurances of both houses, their status, and later changes.",
        epilog="example: assurances --out data/assurances --house ls --loksabhas 18 --sessions 7",
    )
    assurances.add_argument("--out", required=True, help="Output corpus directory")
    assurances.add_argument("--house", choices=["ls", "rs", "both"], default="both")
    assurances.add_argument("--loksabhas", default="18", help="Comma-separated Lok Sabha numbers, e.g. 17,18")
    assurances.add_argument("--sessions", help="Comma-separated session numbers. Default: every session")
    assurances.add_argument("--max-records", type=int, help="Stop after N new or changed records")
    assurances.add_argument("--download", action="store_true", help="Save the linked PDFs too")
    assurances.add_argument("--dry-run", action="store_true", help="Print the records without writing anything")
    assurances.add_argument("--sleep", type=float, default=0.5, help="Seconds between requests")
    assurances.set_defaults(func=assurances_cmd)

    handbooks = sub.add_parser(
        "district-handbooks",
        help="List the District Census Handbooks of 1951 to 2011, and what is missing. No PDFs.",
        epilog="example: district-handbooks --out data/handbooks --years 2011 --district Ahmadabad --compare-orgi",
    )
    handbooks.add_argument("--out", required=True, help="Output corpus directory")
    handbooks.add_argument("--years", help="Comma-separated census years. Default: 1951 to 2011")
    handbooks.add_argument("--state", help="State, as that census named it")
    handbooks.add_argument("--district", help="District, as that census spelled it")
    handbooks.add_argument("--max-books", type=int, help="Stop after N books")
    handbooks.add_argument("--compare-orgi", action="store_true",
                           help="Also look for each district in the Census office's catalogue (one search each)")
    handbooks.add_argument("--dry-run", action="store_true", help="Print the records without writing anything")
    handbooks.add_argument("--sleep", type=float, default=1.0, help="Seconds between requests")
    handbooks.set_defaults(func=district_handbooks_cmd)

    ministry_series = sub.add_parser(
        "ministry-series",
        help="List what a ministry publishes: each metric, its levels, its periods, and how to reach it.",
        epilog="example: ministry-series --out data/wcd-series --ministry wcd --vantage India --wayback",
    )
    ministry_series.add_argument("--out", required=True, help="Output corpus directory")
    ministry_series.add_argument("--ministry", choices=sorted(MINISTRIES), default="wcd")
    ministry_series.add_argument("--vantage", default="", help="Where you run this, e.g. India. Recorded on each row")
    ministry_series.add_argument("--wayback", action="store_true",
                                 help="Also ask the Internet Archive for the first and latest capture (slow)")
    ministry_series.add_argument("--download", action="store_true", help="Save each document, with its SHA-256")
    ministry_series.add_argument("--dry-run", action="store_true", help="Print the rows without writing anything")
    ministry_series.add_argument("--sleep", type=float, default=1.0, help="Seconds between requests")
    ministry_series.set_defaults(func=ministry_series_cmd)

    academic_jobs = sub.add_parser(
        "academic-jobs",
        help="Crawl Indian HEI career pages for faculty-recruitment advertisements.",
    )
    academic_jobs.add_argument("--out", required=True, help="Output directory")
    academic_jobs.add_argument(
        "--institutions",
        help="Comma-separated institution ids (e.g. iit-kharagpur); default = all in registry",
    )
    academic_jobs.add_argument(
        "--registry",
        help="Path to an alternative institutions_registry.json; default = bundled registry",
    )
    academic_jobs.add_argument(
        "--no-download",
        action="store_true",
        help="Skip PDF download + text extraction (listing-page heuristics only).",
    )
    academic_jobs.add_argument("--sleep", type=float, default=1.0)
    academic_jobs.add_argument(
        "--dry-run",
        action="store_true",
        help="List which institutions would be probed (one record each) without fetching.",
    )
    academic_jobs.set_defaults(func=academic_jobs_cmd)

    atr_link = sub.add_parser(
        "atr-linkage",
        help=(
            "For every Action Taken Report (ATR) in manifest.jsonl, parse the title "
            "to find the original committee report it responds to. "
            "ATR = the government's formal written response to a committee recommendation. "
            "Writes atr_linkage.jsonl."
        ),
    )
    atr_link.add_argument("--out", required=True, help="Corpus directory containing manifest.jsonl")
    atr_link.set_defaults(func=extract_atr_linkage_cmd)

    st = sub.add_parser(
        "stats",
        help="Print corpus health statistics (record counts, coverage, top ministries).",
    )
    st.add_argument("--out", required=True, help="Corpus directory")
    st.add_argument(
        "--json",
        action="store_true",
        help="Emit stats as a single JSON object",
    )
    st.set_defaults(func=stats_cmd)

    val = sub.add_parser(
        "validate",
        help=(
            "Validate all JSONL files in a corpus directory against their "
            "JSON Schemas. Requires pip install commoner-probe[dev]."
        ),
    )
    val.add_argument("--out", required=True, help="Corpus directory to validate")
    val.add_argument(
        "--max-errors",
        type=int,
        default=10,
        help="Maximum validation errors to print per file (default: 10)",
    )
    val.set_defaults(func=validate_cmd)

    evidence = sub.add_parser(
        "evidence",
        help="Build cross-source evidence bundles without flattening source families.",
    )
    evidence_sub = evidence.add_subparsers(dest="evidence_command", required=True)
    evidence_dmft = evidence_sub.add_parser(
        "dmft",
        help="Bundle Ministry of Mines DMFT disclosure records with Sansad Q/A oversight records.",
    )
    evidence_dmft.add_argument(
        "--mines-dmft-dir",
        required=True,
        help="Ministry of Mines / DMFT disclosure corpus directory",
    )
    evidence_dmft.add_argument("--sansad-dir", help="Sansad Q/A corpus directory")
    evidence_dmft.add_argument("--out", help="Write bundle JSON to this path; defaults to stdout")
    evidence_dmft.add_argument("--ministry", default="MINES", help="Sansad ministry filter")
    evidence_dmft.add_argument(
        "--terms",
        help="Comma-separated terms for filtering Sansad Q/A; defaults to DMFT/PMKKKY terms.",
    )
    evidence_dmft.set_defaults(func=evidence_dmft_cmd)

    init_topic = sub.add_parser(
        "init-topic",
        help="Write a built-in topic profile JSON to a local path.",
    )
    init_topic.add_argument(
        "--name",
        required=True,
        help=(
            "Built-in topic name (e.g., libraries, home_affairs_starred, "
            "affirmative_action, mines_dmft_pmkkky, narcotics_substance, "
            "vacancy_disclosure)."
        ),
    )
    init_topic.add_argument("--out", required=True, help="Destination path for the topic JSON file")
    init_topic.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the destination file if it already exists.",
    )
    init_topic.set_defaults(func=init_topic_cmd)

    # Accepted after the subcommand name too, which is where an operator
    # reaches for it. SUPPRESS on the default so that `commoner-probe
    # --traceback census ...` is not overwritten by the subparser's own False.
    for subparser in sub.choices.values():
        subparser.add_argument(
            "--traceback", action="store_true",
            default=argparse.SUPPRESS, help=argparse.SUPPRESS,
        )

    return parser


def main() -> None:
    """Run a subcommand, turning known failures into a message and an exit code.

    Every adapter raises errors that carry a written explanation — which key to
    register, which host is unreachable, which bound is missing. Letting them
    reach the terminal as a traceback buried that text under a stack and
    printed the operator's local paths. ``--traceback`` opts back in.

    Exit codes: 0 success, 1 a failure the tool understood, 130 Ctrl-C.
    """
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        raise SystemExit(130) from None
    except (BrokenPipeError, SystemExit):
        raise
    except Exception as exc:
        if getattr(args, "traceback", False):
            raise
        name = type(exc).__name__
        print(f"error: {exc}" if str(exc) else f"error: {name}", file=sys.stderr)
        print(f"  ({name} — re-run with --traceback for the full stack)", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
