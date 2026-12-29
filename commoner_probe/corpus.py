# SPDX-License-Identifier: MIT
"""High-level corpus loader.

Provides :class:`Corpus` — a single class that wraps a corpus directory
produced by ``commoner-probe`` and exposes typed streaming iterators and
join helpers.

All iterators are **streaming**: they read one line at a time and never
load the entire JSONL file into memory.  This means they can safely be
used on large corpora without exhausting RAM.

Usage::

    from commoner_probe import Corpus

    c = Corpus("data/libraries")

    # Iterate manifest records
    for r in c.manifest_qa():
        print(r.house, r.title)

    for r in c.manifest_committee_reports():
        print(r.committee_slug, r.report_type, r.date)

    # Join manifest + extracted answers
    for pair in c.join_qa():
        print(pair.manifest.key, pair.answer.question_text[:80])

    # ATR lifecycle chain
    for chain in c.join_atr_chain():
        print(chain.atr.title, "->", chain.original.title)

    # Pandas (requires pip install commoner-probe[pandas])
    df = c.to_dataframe("manifest_committee_reports")
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

from .records import (
    AnswerAtrResponse,
    AnswerDfgRecommendation,
    AnswerNevaQaResponse,
    AnswerQaResponse,
    AtrLinkageRecord,
    DchbTownAmenityRecord,
    ManifestAcademicJobRecord,
    ManifestAttendanceRecord,
    ManifestBillRecord,
    ManifestBudgetRecord,
    ManifestCagStateAccountRecord,
    ManifestCensusHandbookRecord,
    ManifestCkanResourceRecord,
    ManifestCommitteeReportRecord,
    ManifestCourtRecord,
    ManifestDataverseRecord,
    ManifestDchbTownReleaseRecord,
    ManifestDocumentListingRecord,
    ManifestDoePayAllowancesRecord,
    ManifestDpeCsrRecord,
    ManifestDspaceRestRecord,
    ManifestFloorDebateRecord,
    ManifestGovtAssuranceRecord,
    ManifestIndiaCodeRecord,
    ManifestKohaBiblioRecord,
    ManifestKohaItemRecord,
    ManifestLegacyDspaceRecord,
    ManifestMcaCsrRecord,
    ManifestMinesDmftRecord,
    ManifestMinistrySeriesRecord,
    ManifestMospiRecord,
    ManifestMunicipalBudgetRecord,
    ManifestMynetaRecord,
    ManifestNadaResourceRecord,
    ManifestNadaStudyRecord,
    ManifestNaiCatalogueRecord,
    ManifestNitiAnnualReportRecord,
    ManifestOrgiCensusRecord,
    ManifestPrsBillTrackRecord,
    ManifestPrsMpTrackRecord,
    ManifestPrsPublicationRecord,
    ManifestQaRecord,
    ManifestQuestionListRecord,
    ManifestRenderedPageRecord,
    ManifestReraListingRecord,
    ManifestTabledPaperRecord,
    ManifestWaybackCaptureRecord,
    NevaDistrictRowRecord,
    OutsourcingRowRecord,
    QuestionListRowRecord,
    ReraProjectRowRecord,
    RunRecord,
    VacancyRowRecord,
)

if TYPE_CHECKING:
    from .entities import EntityStore


def _iter_jsonl(path: Path):
    """Yield parsed dicts from a JSONL file, skipping blank/malformed lines."""
    if not path.exists():
        return
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


# ---------------------------------------------------------------------------
# Join result types
# ---------------------------------------------------------------------------

@dataclass
class QaPair:
    """A manifest Q/A record joined with its extracted answers."""
    manifest: ManifestQaRecord
    answers: list[AnswerQaResponse] = field(default_factory=list)


@dataclass
class AtrChain:
    """An ATR manifest record with its linkage, original report, and observations."""
    atr: ManifestCommitteeReportRecord
    linkage: AtrLinkageRecord | None = None
    original: ManifestCommitteeReportRecord | None = None
    atr_answers: list[AnswerAtrResponse] = field(default_factory=list)
    original_observations: list[AnswerDfgRecommendation] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Corpus class
# ---------------------------------------------------------------------------

class Corpus:
    """Load and explore a commoner-probe corpus directory.

    Parameters
    ----------
    out_dir:
        Path to the corpus root (the directory that contains
        ``manifest.jsonl``, ``_runs.jsonl``, etc.).
    """

    def __init__(self, out_dir: str | Path) -> None:
        self.out_dir = Path(out_dir)
        self._entity_store: "EntityStore | None" = None

    # --- Manifest ---

    def manifest_qa(self) -> Iterator[ManifestQaRecord]:
        """Stream Q/A records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "qa":
                yield ManifestQaRecord.from_dict(d)

    def manifest_committee_reports(self) -> Iterator[ManifestCommitteeReportRecord]:
        """Stream committee report records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "committee_report":
                yield ManifestCommitteeReportRecord.from_dict(d)

    def manifest_mca_csr(self) -> Iterator[ManifestMcaCsrRecord]:
        """Stream MCA CSR company-spend export records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "mca_csr_company_spend":
                yield ManifestMcaCsrRecord.from_dict(d)

    def manifest_dpe_csr(self) -> Iterator[ManifestDpeCsrRecord]:
        """Stream DPE CPSE CSR document records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "dpe_csr_document":
                yield ManifestDpeCsrRecord.from_dict(d)

    def manifest_mines_dmft(self) -> Iterator[ManifestMinesDmftRecord]:
        """Stream Ministry of Mines / DMFT source-file records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "mines_dmft_source_file":
                yield ManifestMinesDmftRecord.from_dict(d)

    def manifest_niti_annual_report(self) -> Iterator[ManifestNitiAnnualReportRecord]:
        """Stream NITI Aayog Annual Report records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "niti_annual_report":
                yield ManifestNitiAnnualReportRecord.from_dict(d)

    def manifest_dchb_town_releases(self) -> Iterator[ManifestDchbTownReleaseRecord]:
        """Stream DCHB Town Release records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "dchb_town_release":
                yield ManifestDchbTownReleaseRecord.from_dict(d)

    def dchb_town_amenities(self) -> Iterator[DchbTownAmenityRecord]:
        """Stream town amenity rows from town_amenity_rows.jsonl.

        These are COUNTS. The rural equivalent is an availability flag; do not
        sum across the two.
        """
        for d in _iter_jsonl(self.out_dir / "town_amenity_rows.jsonl"):
            if d.get("kind") == "dchb_town_amenity":
                yield DchbTownAmenityRecord.from_dict(d)

    def manifest_rera_listings(self) -> Iterator[ManifestReraListingRecord]:
        """Stream RERA listing-capture records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "rera_listing":
                yield ManifestReraListingRecord.from_dict(d)

    def rera_project_rows(self) -> Iterator[ReraProjectRowRecord]:
        """Stream RERA project rows from rera_project_rows.jsonl, any state.

        Dates are as the portal publishes them, never a computed delay. An
        extension is a range: `_end` is None when the portal lists no end date.
        """
        for d in _iter_jsonl(self.out_dir / "rera_project_rows.jsonl"):
            if d.get("kind") == "rera_project_row":
                yield ReraProjectRowRecord.from_dict(d)

    def manifest_nada_studies(self) -> Iterator[ManifestNadaStudyRecord]:
        """Stream NADA study records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "nada_study":
                yield ManifestNadaStudyRecord.from_dict(d)

    def manifest_nada_resources(self) -> Iterator[ManifestNadaResourceRecord]:
        """Stream NADA study-document records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "nada_resource":
                yield ManifestNadaResourceRecord.from_dict(d)

    def manifest_orgi_census(self) -> Iterator[ManifestOrgiCensusRecord]:
        """Stream ORGI / Census of India resource records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "orgi_census_resource":
                yield ManifestOrgiCensusRecord.from_dict(d)

    def manifest_doe_pay_allowances(self) -> Iterator[ManifestDoePayAllowancesRecord]:
        """Stream DoE Pay & Allowances annual-report records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "doe_pay_allowances_report":
                yield ManifestDoePayAllowancesRecord.from_dict(d)

    def manifest_budget(self) -> Iterator[ManifestBudgetRecord]:
        """Stream Union Budget / RBI State-Finances source-file records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "budget_source_file":
                yield ManifestBudgetRecord.from_dict(d)

    def manifest_ckan_resources(self) -> Iterator[ManifestCkanResourceRecord]:
        """Stream CKAN dataset-resource records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "ckan_resource":
                yield ManifestCkanResourceRecord.from_dict(d)

    def manifest_municipal_budget(self) -> Iterator[ManifestMunicipalBudgetRecord]:
        """Stream municipal budget document records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "municipal_budget_document":
                yield ManifestMunicipalBudgetRecord.from_dict(d)

    def manifest_academic_jobs(self) -> Iterator[ManifestAcademicJobRecord]:
        """Stream academic job-posting records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "academic_job_posting":
                yield ManifestAcademicJobRecord.from_dict(d)

    def manifest_census_handbooks(self) -> Iterator[ManifestCensusHandbookRecord]:
        """Stream the districts and books of the District Handbook Archive."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") in ("census_handbook_district", "census_handbook_book"):
                yield ManifestCensusHandbookRecord.from_dict(d)

    def manifest_document_listing(self) -> Iterator[ManifestDocumentListingRecord]:
        """Stream the documents of a listing. The last row for a key is the current one."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "listed_document":
                yield ManifestDocumentListingRecord.from_dict(d)

    def manifest_dataverse(self) -> Iterator[ManifestDataverseRecord]:
        """Stream the files of Dataverse datasets. The last row for a key is the current one."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "dataverse_file":
                yield ManifestDataverseRecord.from_dict(d)

    def manifest_ministry_series(self) -> Iterator[ManifestMinistrySeriesRecord]:
        """Stream the series that a ministry publishes, one row for each check."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "ministry_series":
                yield ManifestMinistrySeriesRecord.from_dict(d)

    def manifest_govt_assurances(self) -> Iterator[ManifestGovtAssuranceRecord]:
        """Stream Government Assurance rows from manifest.jsonl, history included."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "govt_assurance":
                yield ManifestGovtAssuranceRecord.from_dict(d)

    def manifest_floor_debates(self) -> Iterator[ManifestFloorDebateRecord]:
        """Stream Lok Sabha floor-debate records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "floor_debate":
                yield ManifestFloorDebateRecord.from_dict(d)

    def manifest_bills(self) -> Iterator[ManifestBillRecord]:
        """Stream sansad.in bill records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "bill_record":
                yield ManifestBillRecord.from_dict(d)

    def manifest_indiacode(self) -> Iterator[ManifestIndiaCodeRecord]:
        """Stream India Code Act/amendment/rule/notification records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "indiacode_instrument":
                yield ManifestIndiaCodeRecord.from_dict(d)

    def manifest_attendance(self) -> Iterator[ManifestAttendanceRecord]:
        """Stream Lok Sabha member-wise attendance records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "attendance":
                yield ManifestAttendanceRecord.from_dict(d)

    def manifest_myneta(self) -> Iterator[ManifestMynetaRecord]:
        """Stream ADR/MyNeta candidate affidavit records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "myneta_candidate":
                yield ManifestMynetaRecord.from_dict(d)

    def manifest_cag_state_accounts(self) -> Iterator[ManifestCagStateAccountRecord]:
        """Stream CAG State Finance Accounts document records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "cag_state_account":
                yield ManifestCagStateAccountRecord.from_dict(d)

    def manifest_prs_mp_track(self) -> Iterator[ManifestPrsMpTrackRecord]:
        """Stream PRS Legislative Research MP Track records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "prs_mp_track":
                yield ManifestPrsMpTrackRecord.from_dict(d)

    def manifest_prs_bill_track(self) -> Iterator[ManifestPrsBillTrackRecord]:
        """Stream PRS Legislative Research Bill Track records from manifest.jsonl.

        A bill may appear more than once — Bill Track records status changes over
        time, so later rows supersede earlier ones for the same key.
        """
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "prs_bill_track":
                yield ManifestPrsBillTrackRecord.from_dict(d)

    def manifest_prs_publications(self) -> Iterator[ManifestPrsPublicationRecord]:
        """Stream PRS Report Summaries and Vital Stats records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") in ("prs_report_summary", "prs_vital_stats"):
                yield ManifestPrsPublicationRecord.from_dict(d)

    def manifest_nai_catalogue(self) -> Iterator[ManifestNaiCatalogueRecord]:
        """Stream Abhilekh Patal catalogue records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "nai_catalogue_record":
                yield ManifestNaiCatalogueRecord.from_dict(d)

    def manifest_wayback_captures(self) -> Iterator[ManifestWaybackCaptureRecord]:
        """Stream Wayback capture-index records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "wayback_capture":
                yield ManifestWaybackCaptureRecord.from_dict(d)

    def manifest_question_lists(self) -> Iterator[ManifestQuestionListRecord]:
        """Stream pre-admission question-list/Bulletin records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "question_list":
                yield ManifestQuestionListRecord.from_dict(d)

    def question_list_rows(self) -> Iterator[QuestionListRowRecord]:
        """Stream parsed rows from questions_list.jsonl."""
        for d in _iter_jsonl(self.out_dir / "questions_list.jsonl"):
            if d.get("kind") == "question_list_row":
                yield QuestionListRowRecord.from_dict(d)

    def manifest_dspace_rest(self) -> Iterator[ManifestDspaceRestRecord]:
        """Stream DSpace 7+ item records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "dspace_rest_item":
                yield ManifestDspaceRestRecord.from_dict(d)

    def manifest_legacy_dspace(self) -> Iterator[ManifestLegacyDspaceRecord]:
        """Stream legacy-DSpace item records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "legacy_dspace_item":
                yield ManifestLegacyDspaceRecord.from_dict(d)

    def manifest_koha_items(self) -> Iterator[ManifestKohaItemRecord]:
        """Stream held-item records from a Koha public REST API."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "koha_item":
                yield ManifestKohaItemRecord.from_dict(d)

    def manifest_koha_biblios(self) -> Iterator[ManifestKohaBiblioRecord]:
        """Stream held-biblio MARC records from a Koha public REST API.

        A biblio whose holdings count changed has more than one row. The last row
        for a key is the current one.
        """
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "koha_biblio":
                yield ManifestKohaBiblioRecord.from_dict(d)

    def manifest_mospi(self) -> Iterator[ManifestMospiRecord]:
        """Stream MoSPI eSankhyiki pull records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "mospi_pull":
                yield ManifestMospiRecord.from_dict(d)

    def manifest_court_records(self) -> Iterator[ManifestCourtRecord]:
        """Stream court records (Indian Kanoon / eCourts) from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "court_record":
                yield ManifestCourtRecord.from_dict(d)

    def manifest_rendered_pages(self) -> Iterator[ManifestRenderedPageRecord]:
        """Stream headless-browser page captures from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "rendered_page":
                yield ManifestRenderedPageRecord.from_dict(d)

    def manifest_tabled_papers(self) -> Iterator[ManifestTabledPaperRecord]:
        """Stream tabled-paper / title-search records from manifest.jsonl."""
        for d in _iter_jsonl(self.out_dir / "manifest.jsonl"):
            if d.get("kind") == "tabled_paper":
                yield ManifestTabledPaperRecord.from_dict(d)

    # --- Answers ---

    def answers_qa(self) -> Iterator[AnswerQaResponse]:
        """Stream qa_response records from answers.jsonl."""
        for d in _iter_jsonl(self.out_dir / "answers.jsonl"):
            if d.get("kind") == "qa_response":
                yield AnswerQaResponse.from_dict(d)

    def answers_atr(self) -> Iterator[AnswerAtrResponse]:
        """Stream atr_response records from answers.jsonl."""
        for d in _iter_jsonl(self.out_dir / "answers.jsonl"):
            if d.get("kind") == "atr_response":
                yield AnswerAtrResponse.from_dict(d)

    def answers_neva_qa(self) -> Iterator[AnswerNevaQaResponse]:
        """Stream neva_qa_response records from answers.jsonl."""
        for d in _iter_jsonl(self.out_dir / "answers.jsonl"):
            if d.get("kind") == "neva_qa_response":
                yield AnswerNevaQaResponse.from_dict(d)

    def neva_district_rows(self) -> Iterator[NevaDistrictRowRecord]:
        """Stream district-table rows from neva_district_rows.jsonl."""
        for d in _iter_jsonl(self.out_dir / "neva_district_rows.jsonl"):
            if d.get("kind") == "neva_district_row":
                yield NevaDistrictRowRecord.from_dict(d)

    def answers_dfg(self) -> Iterator[AnswerDfgRecommendation]:
        """Stream dfg_recommendation records from answers.jsonl."""
        for d in _iter_jsonl(self.out_dir / "answers.jsonl"):
            if d.get("kind") == "dfg_recommendation":
                yield AnswerDfgRecommendation.from_dict(d)

    # --- Other streams ---

    def vacancy_rows(self) -> Iterator[VacancyRowRecord]:
        """Stream typed vacancy-disclosure rows from vacancy_rows.jsonl."""
        for d in _iter_jsonl(self.out_dir / "vacancy_rows.jsonl"):
            if d.get("kind") == "vacancy_row":
                yield VacancyRowRecord.from_dict(d)

    def outsourcing_rows(self) -> Iterator[OutsourcingRowRecord]:
        """Stream outsourcing/consultancy signals from outsourcing_rows.jsonl."""
        for d in _iter_jsonl(self.out_dir / "outsourcing_rows.jsonl"):
            if d.get("kind") == "outsourcing_signal":
                yield OutsourcingRowRecord.from_dict(d)

    def atr_linkages(self) -> Iterator[AtrLinkageRecord]:
        """Stream records from atr_linkage.jsonl."""
        for d in _iter_jsonl(self.out_dir / "atr_linkage.jsonl"):
            yield AtrLinkageRecord.from_dict(d)

    def runs(self) -> Iterator[RunRecord]:
        """Stream records from _runs.jsonl."""
        for d in _iter_jsonl(self.out_dir / "_runs.jsonl"):
            yield RunRecord.from_dict(d)

    def entities(self) -> "EntityStore":
        """Load (and cache) the entity store from entities/.

        Returns an :class:`~commoner_probe.entities.EntityStore` with the
        in-memory index populated from disk.  If the ``entities/`` directory
        does not exist the store will be empty.
        """
        if self._entity_store is None:
            from .entities import EntityStore
            store = EntityStore(self.out_dir)
            store.load()
            self._entity_store = store
        return self._entity_store

    # --- Joins ---

    def join_qa(self) -> Iterator[QaPair]:
        """Join manifest Q/A records with their extracted answers.

        Groups ``answers.jsonl`` ``qa_response`` records by ``key`` and
        attaches them to their corresponding manifest record.  Records in
        the manifest that have no extracted answers (e.g. no PDF was
        downloaded) produce a :class:`QaPair` with an empty ``answers``
        list.

        This method loads the answers index into memory (one dict keyed by
        ``key``) before iterating manifest records, so it is O(answers)
        in memory.
        """
        # Build index: key → list of AnswerQaResponse
        idx: dict[str, list[AnswerQaResponse]] = {}
        for ans in self.answers_qa():
            idx.setdefault(ans.key, []).append(ans)

        for rec in self.manifest_qa():
            yield QaPair(manifest=rec, answers=idx.get(rec.key, []))

    def join_atr_chain(self) -> Iterator[AtrChain]:
        """Build ATR life-cycle chains.

        For each ``action_taken`` committee report in the manifest:

        1. Look up the :class:`AtrLinkageRecord` (if the linkage was extracted).
        2. Resolve ``references_report_key`` to the original report record.
        3. Attach extracted ``atr_response`` answers for the ATR.
        4. Attach ``dfg_recommendation`` answers for the original report.

        Builds three in-memory indexes (linkage, answers_atr, answers_dfg)
        and then streams through the manifest.  Memory is O(answers +
        linkages + committee-report-records), not O(total-manifest).
        """
        # Indexes
        linkage_idx: dict[str, AtrLinkageRecord] = {}
        for lnk in self.atr_linkages():
            linkage_idx[lnk.atr_key] = lnk

        atr_ans_idx: dict[str, list[AnswerAtrResponse]] = {}
        for ans in self.answers_atr():
            atr_ans_idx.setdefault(ans.key, []).append(ans)

        dfg_ans_idx: dict[str, list[AnswerDfgRecommendation]] = {}
        for ans in self.answers_dfg():
            dfg_ans_idx.setdefault(ans.key, []).append(ans)

        # Build lookup of original reports by key
        original_idx: dict[str, ManifestCommitteeReportRecord] = {}
        for rec in self.manifest_committee_reports():
            if rec.report_type != "action_taken":
                original_idx[rec.key] = rec

        for rec in self.manifest_committee_reports():
            if rec.report_type != "action_taken":
                continue
            lnk = linkage_idx.get(rec.key)
            original = None
            if lnk and lnk.references_report_key:
                original = original_idx.get(lnk.references_report_key)
            yield AtrChain(
                atr=rec,
                linkage=lnk,
                original=original,
                atr_answers=atr_ans_idx.get(rec.key, []),
                original_observations=dfg_ans_idx.get(
                    lnk.references_report_key, []
                ) if lnk and lnk.references_report_key else [],
            )

    # --- DataFrame helper ---

    _STREAM_MAP = {
        "manifest_qa": "manifest_qa",
        "manifest_committee_reports": "manifest_committee_reports",
        "manifest_mca_csr": "manifest_mca_csr",
        "manifest_dpe_csr": "manifest_dpe_csr",
        "manifest_mines_dmft": "manifest_mines_dmft",
        "manifest_orgi_census": "manifest_orgi_census",
        "manifest_niti_annual_report": "manifest_niti_annual_report",
        "manifest_doe_pay_allowances": "manifest_doe_pay_allowances",
        "manifest_budget": "manifest_budget",
        "manifest_academic_jobs": "manifest_academic_jobs",
        "manifest_floor_debates": "manifest_floor_debates",
        "manifest_govt_assurances": "manifest_govt_assurance",
        "manifest_dataverse": "manifest_dataverse",
        "manifest_document_listing": "manifest_document_listing",
        "manifest_ministry_series": "manifest_ministry_series",
        "manifest_census_handbooks": "manifest_census_handbook",
        "manifest_bills": "manifest_bills",
        "manifest_indiacode": "manifest_indiacode",
        "manifest_attendance": "manifest_attendance",
        "manifest_myneta": "manifest_myneta",
        "manifest_cag_state_accounts": "manifest_cag_state_accounts",
        "manifest_prs_mp_track": "manifest_prs_mp_track",
        "manifest_prs_bill_track": "manifest_prs_bill_track",
        "manifest_prs_publications": "manifest_prs_publications",
        "manifest_nai_catalogue": "manifest_nai_catalogue",
        "manifest_wayback_captures": "manifest_wayback_captures",
        "manifest_dspace_rest": "manifest_dspace_rest",
        "manifest_legacy_dspace": "manifest_legacy_dspace",
        "manifest_koha_items": "manifest_koha_items",
        "manifest_koha_biblios": "manifest_koha_biblios",
        "manifest_mospi": "manifest_mospi",
        "manifest_court_records": "manifest_court_records",
        "manifest_rendered_pages": "manifest_rendered_pages",
        "manifest_tabled_papers": "manifest_tabled_papers",
        "answers_qa": "answers_qa",
        "answers_neva_qa": "answers_neva_qa",
        "neva_district_rows": "neva_district_rows",
        "answers_atr": "answers_atr",
        "answers_dfg": "answers_dfg",
        "vacancy_rows": "vacancy_rows",
        "outsourcing_rows": "outsourcing_rows",
        "atr_linkages": "atr_linkages",
        "runs": "runs",
    }

    def to_dataframe(self, stream: str):
        """Convert a stream to a ``pandas.DataFrame``.

        Parameters
        ----------
        stream:
            One of ``"manifest_qa"``, ``"manifest_committee_reports"``,
            ``"manifest_mca_csr"``, ``"manifest_mines_dmft"``, ``"manifest_indiacode"``,
            ``"answers_qa"``, ``"answers_atr"``, ``"answers_dfg"``,
            ``"atr_linkages"``, ``"runs"``.

        Raises
        ------
        ImportError
            When ``pandas`` is not installed.
        KeyError
            When ``stream`` is not one of the supported names.
        """
        try:
            import pandas as pd  # type: ignore
        except ImportError:
            raise ImportError(
                "pandas is not installed. "
                "Run: pip install 'commoner-probe[pandas]'"
            ) from None

        if stream not in self._STREAM_MAP:
            raise KeyError(
                f"Unknown stream {stream!r}. "
                f"Available: {sorted(self._STREAM_MAP)}"
            )
        method = getattr(self, self._STREAM_MAP[stream])
        from dataclasses import asdict
        records = [asdict(r) for r in method()]
        return pd.DataFrame(records)

    # --- repr ---

    def __repr__(self) -> str:
        return f"Corpus({str(self.out_dir)!r})"
