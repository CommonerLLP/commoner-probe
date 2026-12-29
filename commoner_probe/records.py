# SPDX-License-Identifier: MIT
"""Typed dataclass records for every commoner-probe output stream.

Each class has a :meth:`from_dict` classmethod that tolerates unknown keys
(drops them) and missing optional fields (uses dataclass defaults).  This
makes them safe to instantiate from records produced by any version of the
crawler without raising ``TypeError``.

Schema validation — whether a given dict *conforms to the JSON Schema* — is
handled by :mod:`commoner_probe.validate`, not here.  These dataclasses are
convenience wrappers for typed iteration; they are not a substitute for
schema validation.

Re-exports of entity dataclasses from :mod:`commoner_probe.entities` are
provided for symmetry, so downstream code can do::

    from commoner_probe.records import (
        ManifestQaRecord,
        ManifestCommitteeReportRecord,
        Person,
        MpMembership,
    )
"""

from __future__ import annotations

from dataclasses import dataclass, field
from dataclasses import fields as dc_fields
from typing import Any

# Re-export entity dataclasses for API symmetry.
from .entities import (  # noqa: F401
    BureaucraticPosting,
    CommitteeMembership,
    MinisterialAppointment,
    MpMembership,
    Person,
)


def _from_dict(cls, d: dict) -> Any:
    """Generic from_dict factory: keep only known fields, fill missing optionals."""
    known = {f.name for f in dc_fields(cls)}
    filtered = {k: v for k, v in d.items() if k in known}
    # Supply defaults for any known fields not present in the dict so that
    # dataclass construction never raises TypeError for missing args.
    for f in dc_fields(cls):
        if f.name not in filtered:
            if f.default is not f.default_factory:  # type: ignore[misc]
                # Has a concrete default — dataclass will fill it in.
                pass
            elif f.default_factory is not field:  # type: ignore[misc]
                # Has a factory default — will be filled in.
                pass
            else:
                # No default — inject None so construction doesn't crash.
                filtered[f.name] = None
    # Rely on dataclass __init__ to handle the rest.
    try:
        return cls(**filtered)
    except TypeError:
        # Last-resort: inject None for every unfilled field.
        for f in dc_fields(cls):
            filtered.setdefault(f.name, None)
        return cls(**{k: filtered[k] for k in (f.name for f in dc_fields(cls))})


# ---------------------------------------------------------------------------
# Manifest records
# ---------------------------------------------------------------------------

@dataclass
class ManifestQaRecord:
    """One Q/A record from manifest.jsonl (kind='qa').

    Combines both LS and RS shapes. Fields exclusive to one house are
    ``None`` when absent.
    """

    key: str
    kind: str
    house: str
    title: str
    date: str
    qtype: str
    qno: str
    ministry: str
    askers: list
    source: str
    # Optional/conditional fields
    run_id: str | None = None
    probed_at: str | None = None
    language_classified: list = field(default_factory=list)
    asker_details: list = field(default_factory=list)
    asker_entity_ids: list = field(default_factory=list)
    responder_entity_id: str | None = None
    responder_role_at_event: str | None = None
    pdf_url: str | None = None
    pdf_path: str | None = None
    # LS-only
    uuid: str | None = None
    handle: str | None = None
    session: str | None = None
    loksabhanumber: str | None = None
    uri: str | None = None
    found_via_group: str | None = None
    found_via_query: str | None = None
    # RS-only
    qslno: Any = None
    ses_no: Any = None
    question_text: str | None = None
    answer_text: str | None = None
    pdf_url_hindi: str | None = None
    status: str | None = None
    # Member-ID retrieval: RS rows echo the API's mp_code,
    # LS portal rows carry the requested roster mpCode. Keep this field after
    # the pre-existing positional fields so older callers do not shift LS args.
    mp_code: int | None = None
    # The LS portal serves a Hindi answer alongside the English one on older
    # sessions. Appended, for the same reason as `mp_code` above.
    answer_text_hindi: str | None = None
    # The number the answer prints for itself, and whether it agrees with the
    # one it was fetched for. Absent on every corpus written before the check
    # existed, hence the defaults.
    document_qno: str | None = None
    document_qno_status: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestQaRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestCommitteeReportRecord:
    """One committee report record from manifest.jsonl (kind='committee_report')."""

    key: str
    kind: str
    house: str
    report_type: str
    presented_via: str
    committee_slug: str
    committee_name: str
    title: str
    date: str
    source: str
    # Optional/conditional
    run_id: str | None = None
    probed_at: str | None = None
    report_no: Any = None
    title_hindi: str | None = None
    language_classified: list = field(default_factory=list)
    date_adoption: str | None = None
    pdf_url: str | None = None
    pdf_url_hindi: str | None = None
    pdf_path: str | None = None
    # LS-only
    loksabha_no: Any = None
    date_presented_ls: str | None = None
    date_laid_rs: str | None = None
    date_presented_speaker: str | None = None
    # RS-only
    date_presentation: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestCommitteeReportRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestMcaCsrRecord:
    """One MCA CSR company-spend export record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    year: str
    financial_year: str
    filename: str
    dest: str
    source_page: str
    url: str
    status: str
    timestamp_utc: str
    probed_at: str
    sha256: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestMcaCsrRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestDpeCsrRecord:
    """One DPE CPSE CSR document record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    id: int
    date: str
    title: str
    filename: str
    dest: str
    url: str
    status: str
    timestamp_utc: str
    probed_at: str
    sha256: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestDpeCsrRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestNitiAnnualReportRecord:
    """One NITI Aayog Annual Report record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source_family: str
    publisher: str
    report_year: str
    language: str
    filename: str
    dest: str
    url: str
    source_page_url: str
    status: str
    fetched_at: str
    probed_at: str
    sha256: str | None = None
    bytes: int | None = None
    text_layer: bool | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestNitiAnnualReportRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestOrgiCensusRecord:
    """One ORGI / Census of India resource record from manifest.jsonl.

    Every field the writer emits is declared here on purpose: `_from_dict`
    drops unknown keys, so an undeclared field silently vanishes for every
    typed-API consumer. That exact failure has shipped three times in this
    package (`user_agent`, then `status`, then `text_source`).
    """

    key: str
    kind: str
    record_type: str
    source_family: str
    source_name: str
    publisher: str
    resource_id: str
    title: str
    level: str
    url: str
    status: str
    fetched_at: str
    probed_at: str
    census_year: str | None = None
    state_name: str | None = None
    district_name: str | None = None
    dest: str | None = None
    rows: int | None = None
    sha256: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestOrgiCensusRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestDchbTownReleaseRecord:
    """One DCHB Town Release spreadsheet ingested, from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    census_year: str
    source_filename: str
    sha256: str
    towns: int
    ingested_at: str
    state_code: str | None = None
    bytes: int | None = None
    districts: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestDchbTownReleaseRecord":
        return _from_dict(cls, d)


@dataclass
class DchbTownAmenityRecord:
    """One town from a DCHB Town Release, from town_amenity_rows.jsonl.

    `measure` is always "count". The rural Village Amenities equivalent is an
    availability flag per village; the two are differently typed and must never
    be summed.
    """

    key: str
    kind: str
    record_type: str
    source: str
    census_year: str
    measure: str
    state_code: str | None
    town_code: str | None
    town_name: str | None
    public_library_govt: int | None
    public_library_private: int | None
    public_library_total: int | None
    source_filename: str
    source_sha256: str
    extracted_at: str
    state_name: str | None = None
    district_code: str | None = None
    district_name: str | None = None
    subdistrict_code: str | None = None
    subdistrict_name: str | None = None
    total_households: int | None = None
    total_population: int | None = None
    public_library_govt_status: str | None = None
    public_library_private_status: str | None = None
    reading_room_govt: int | None = None
    reading_room_private: int | None = None
    reading_room_total: int | None = None
    reading_room_govt_status: str | None = None
    reading_room_private_status: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "DchbTownAmenityRecord":
        return _from_dict(cls, d)


@dataclass
class ReraProjectRowRecord:
    """One project from a state RERA portal listing, from rera_project_rows.jsonl.

    `fields` holds every column the portal publishes, keyed by the portal's own
    header string. The typed dates are ISO strings. Each extension is a range,
    so it has a `_start` and an `_end`; `_end` is None when the portal lists a
    start with no end date. `registration_no` is None for a project that has an
    acknowledgement number but no registration. `lapsed` is True when the portal
    flags the project as lapsed (Haryana), and None for a portal with no flag.
    `cmda_permission_no` and `gcc_permission_no` are the Chennai planning and
    building permit numbers that Tamil Nadu's Approval Details text cites, and
    `latitude` and `longitude` are decimal degrees (Tamil Nadu). Each is None
    when the portal's text has no value in that shape.
    """

    key: str
    kind: str
    record_type: str
    source: str
    state: str
    registration_no: str | None
    promoter: str | None
    project_name: str | None
    district: str | None
    listing_url: str
    source_sha256: str
    extracted_at: str
    approved_on: str | None = None
    registration_valid_until: str | None = None
    lapsed: bool | None = None
    cmda_permission_no: str | None = None
    gcc_permission_no: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    proposed_completion_date_at_registration: str | None = None
    proposed_completion_date_current: str | None = None
    covid_extension_start: str | None = None
    covid_extension_end: str | None = None
    section6_extension_start: str | None = None
    section6_extension_end: str | None = None
    further_extension_start: str | None = None
    further_extension_end: str | None = None
    fields: dict[str, str | None] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "ReraProjectRowRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestReraListingRecord:
    """One request to a state RERA portal listing, from manifest.jsonl."""

    key: str
    kind: str
    state: str
    url: str
    method: str
    form: dict
    http_status: int | None
    path: str | None
    sha256: str | None
    bytes: int | None
    row_count: int | None
    fetched_at: str
    status: str
    error: str | None
    record_type: str | None = None
    source: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestReraListingRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestNadaStudyRecord:
    """One NADA study record from manifest.jsonl.

    Every field the writer emits is declared here on purpose: `_from_dict`
    drops unknown keys, so an undeclared field silently vanishes for every
    typed-API consumer.
    """

    key: str
    kind: str
    record_type: str
    source: str
    base_url: str
    idno: str
    catalog_id: str
    title: str
    metadata_path: str
    metadata_sha256: str
    sampling_procedure_chars: int
    resources_status: str
    resources_found: int
    checked_at: str
    subtitle: str | None = None
    collection: str | None = None
    authoring_entity: str | None = None
    nation: str | None = None
    year_start: str | None = None
    year_end: str | None = None
    study_type: str | None = None
    variables_path: str | None = None
    variables_count: int | None = None
    data_files_path: str | None = None
    data_files_count: int | None = None
    fetched_at: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestNadaStudyRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestNadaResourceRecord:
    """One document attached to a NADA study, from manifest.jsonl.

    `fetched_at` is None unless bytes were actually retrieved; `checked_at` is
    always set. `resource_type` is a free string read from the page's <legend>.
    """

    key: str
    kind: str
    record_type: str
    source: str
    base_url: str
    idno: str
    catalog_id: str
    resource_id: str
    resource_type: str
    title: str
    filename: str
    fetch_status: str
    checked_at: str
    url: str | None = None
    path: str | None = None
    sha256: str | None = None
    bytes: int | None = None
    content_type: str | None = None
    text_path: str | None = None
    text_chars: int | None = None
    text_status: str | None = None
    ocr_used: bool | None = None
    fetched_at: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestNadaResourceRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestMinesDmftRecord:
    """One Ministry of Mines / DMFT raw source-file record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source_family: str
    source_name: str
    publisher: str
    endpoint_kind: str
    filename: str
    dest: str
    url: str
    status: str
    media_type: str
    period_kind: str
    data_period: str | None
    fetched_at: str
    probed_at: str
    source_last_modified: str | None = None
    source_last_modified_raw: str | None = None
    sha256: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestMinesDmftRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestCagStateAccountRecord:
    """One CAG State Finance Accounts document record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source_family: str
    state_id: int
    state: str
    government: str
    jurisdiction: str
    publisher: str
    document_type: str
    volume: str
    title: str
    year: str
    filename: str
    dest: str
    url: str
    source_page: str
    status: str
    media_type: str
    fetched_at: str
    probed_at: str
    sha256: str | None = None
    text_layer: bool | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestCagStateAccountRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestDoePayAllowancesRecord:
    """One DoE Pay & Allowances annual-report record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source_family: str
    source_name: str
    publisher: str
    title: str
    year: str
    filename: str
    dest: str
    url: str
    listing_url: str
    status: str
    media_type: str
    fetched_at: str
    probed_at: str
    text_layer: bool | None = None
    error: str | None = None
    sha256: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestDoePayAllowancesRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestBudgetRecord:
    """One Union Budget / RBI State-Finances raw source-file record."""

    key: str
    kind: str
    record_type: str
    source_family: str
    source_name: str
    publisher: str
    fiscal_year: str
    document_type: str
    filename: str
    dest: str
    url: str
    status: str
    media_type: str
    fetched_at: str
    probed_at: str
    demand_no: str | None = None
    section: str | None = None
    source_last_modified: str | None = None
    source_last_modified_raw: str | None = None
    sha256: str | None = None
    http_status: int | None = None
    wayback_url: str | None = None
    wayback_timestamp: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestBudgetRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestCkanResourceRecord:
    """One file listed on a CKAN open-data portal dataset."""

    key: str
    kind: str
    record_type: str
    source_family: str
    portal: str
    dataset: str
    dataset_title: str
    resource_id: str
    format: str
    filename: str
    dest: str
    url: str
    status: str
    media_type: str
    fetched_at: str
    probed_at: str
    organization: str | None = None
    license: str | None = None
    dataset_url: str | None = None
    resource_name: str | None = None
    resource_last_modified: str | None = None
    sha256: str | None = None
    bytes: int | None = None
    #: True or False once a PDF was read; None when the file isn't a PDF or the
    #: text could not be extracted. None is unknown, not False.
    text_layer: bool | None = None
    http_status: int | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestCkanResourceRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestMunicipalBudgetRecord:
    """One budget document a city publisher lists on its finance pages."""

    key: str
    kind: str
    record_type: str
    source_family: str
    portal_code: str
    city: str
    body: str
    publisher: str
    document_type: str
    title: str
    url: str
    filename: str
    dest: str
    status: str
    media_type: str
    fetched_at: str
    probed_at: str
    #: `YYYY-YY`, or None when no year could be read from the title or the URL.
    fiscal_year: str | None = None
    source_page: str | None = None
    sha256: str | None = None
    bytes: int | None = None
    #: True or False once a PDF was read; None when the text could not be
    #: extracted. None is unknown, not False.
    text_layer: bool | None = None
    http_status: int | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestMunicipalBudgetRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestAcademicJobRecord:
    """One Indian HEI faculty-recruitment advertisement / coverage record."""

    key: str
    kind: str
    record_type: str
    source_family: str
    institution_id: str
    title: str
    original_url: str
    fetch_status: str
    probed_at: str
    institution_name: str | None = None
    institution_short_name: str | None = None
    institution_type: str | None = None
    state: str | None = None
    parser: str | None = None
    ad_number: str | None = None
    department: str | None = None
    discipline: str | None = None
    post_type: str | None = None
    contract_status: str | None = None
    category_breakdown: dict | None = None
    number_of_posts: int | None = None
    pay_scale: str | None = None
    publication_date: str | None = None
    closing_date: str | None = None
    #: What kind of document the link is: `advertisement` and seven
    #: non-advertisement classes. Labelled, never dropped. None on rows
    #: written before this field existed.
    document_class: str | None = None
    #: What a null `closing_date` means: `read`, `rolling`, `not_found` or
    #: `not_examined`. Defaults to None, because rows written before this field
    #: existed carry no value and the schema does not require one.
    closing_date_status: str | None = None
    #: Another institution that the advertisement names, and what a null means:
    #: `differs`, `host`, `unresolved` or `not_examined`. No claim about the employer.
    named_institution_id: str | None = None
    named_institution_status: str | None = None
    info_url: str | None = None
    apply_url: str | None = None
    publications_required: str | None = None
    unit_eligibility: str | None = None
    annexure_pdf_url: str | None = None
    reservation_note: str | None = None
    general_eligibility: str | None = None
    raw_text_excerpt: str | None = None
    parse_confidence: float | None = None
    pdf_path: str | None = None
    pdf_parsed: bool = False
    source_method: str | None = None
    snapshot_fetched_at: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestAcademicJobRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestFloorDebateRecord:
    """One sitting-day debate transcript (kind='floor_debate').

    The live sources serve PDF transcripts; per-speaker structured text is a
    downstream extraction concern.
    """

    key: str
    run_id: str
    kind: str
    record_type: str
    source: str
    house: str
    fetch_status: str
    probed_at: str
    loksabha: int | None = None
    session_no: Any = None
    date: str | None = None
    segment: str | None = None
    pdf_url: str | None = None
    pdf_path: str | None = None
    sha256: str | None = None
    fetched_at: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestFloorDebateRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestGovtAssuranceRecord:
    """One promise made in Parliament (kind='govt_assurance')."""

    key: str
    run_id: str
    kind: str
    record_type: str
    source: str
    house: str
    session: int
    assurance_no: str
    digest: str
    probed_at: str
    loksabha: int | None = None
    category: str | None = None
    qtype: str | None = None
    qno: str | None = None
    question_key: str | None = None
    promise_date: str | None = None
    ministry: str | None = None
    department: str | None = None
    member: str | None = None
    subject: str | None = None
    text: str | None = None
    recorded_status: str | None = None
    status_as_published: str | None = None
    implementation_record_no: str | None = None
    extensions: int | None = None
    extended_to: str | None = None
    remarks: str | None = None
    documents: list = field(default_factory=list)
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestGovtAssuranceRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestCensusHandbookRecord:
    """A district or a book of the District Handbook Archive.

    ``kind`` is 'census_handbook_district' or 'census_handbook_book'. The fields after
    ``checked_at`` belong to one of the two, and are None on the other.
    """

    key: str
    kind: str
    record_type: str
    source: str
    source_url: str
    census_year: int
    state: str
    district_id: str
    district: str
    checked_at: str
    note: str | None = None
    enumerated: bool | None = None
    coverage: str | None = None
    file_ids: list | None = None
    missing: list | None = None
    orgi_studies: list | None = None
    file_id: str | None = None
    label: str | None = None
    cover_name: str | None = None
    also_covers: list | None = None
    url: str | None = None
    expected_bytes: int | None = None
    expected_sha256: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestCensusHandbookRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestDocumentListingRecord:
    """One document that a government web page lists (kind='listed_document')."""

    key: str
    run_id: str
    kind: str
    record_type: str
    source: str
    page: str
    status: str
    probed_at: str
    title: str | None = None
    published: str | None = None
    url: str | None = None
    path: str | None = None
    bytes: int | None = None
    sha256: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestDocumentListingRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestDataverseRecord:
    """One file of a Dataverse dataset (kind='dataverse_file')."""

    key: str
    run_id: str
    kind: str
    record_type: str
    source: str
    host: str
    doi: str
    dataset_version: str
    file_id: int
    name: str
    restricted: bool
    url: str
    status: str
    probed_at: str
    dataset_title: str | None = None
    released_at: str | None = None
    license: str | None = None
    license_url: str | None = None
    terms_of_use: str | None = None
    directory: str | None = None
    content_type: str | None = None
    bytes: int | None = None
    checksum_type: str | None = None
    checksum: str | None = None
    path: str | None = None
    sha256: str | None = None
    verified_by: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestDataverseRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestMinistrySeriesRecord:
    """One series that a ministry publishes (kind='ministry_series')."""

    key: str
    kind: str
    record_type: str
    source: str
    ministry_code: str
    ministry_name: str
    surface: str
    url: str
    found_in: str
    access: str
    wayback_status: str
    checked_at: str
    metric: str | None = None
    unit: str | None = None
    levels: list | None = None
    periods: list | None = None
    table_heading: str | None = None
    value_shown: str | None = None
    updated: str | None = None
    http_status: int | None = None
    error: str | None = None
    vantage: str | None = None
    wayback_first: str | None = None
    wayback_latest: str | None = None
    wayback_error: str | None = None
    linked: bool | None = None
    listed_on: str | None = None
    path: str | None = None
    sha256: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestMinistrySeriesRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestBillRecord:
    """One sansad.in bill record (kind='bill_record', api_rs/legislation/getBills)."""

    key: str
    kind: str
    record_type: str
    source: str
    house: str
    fetch_status: str
    probed_at: str
    bill_no: Any = None
    bill_name: str | None = None
    bill_type: str | None = None
    bill_category: str | None = None
    ministry: str | None = None
    bill_year: Any = None
    introduced_house: str | None = None
    introduced_by: str | None = None
    introduced_date: str | None = None
    introduced_file: str | None = None
    passed_ls_date: str | None = None
    passed_ls_file: str | None = None
    passed_rs_date: str | None = None
    passed_rs_file: str | None = None
    passed_both_houses_file: str | None = None
    referred_to_committee_date: str | None = None
    report_presented_date: str | None = None
    report_file: str | None = None
    act_no: Any = None
    act_year: Any = None
    assent_date: str | None = None
    gazetted_file: str | None = None
    synopsis_file: str | None = None
    errata_file: str | None = None
    status: str | None = None
    api_url: str | None = None
    fetched_at: str | None = None
    unreadable_fields: list[str] | None = None
    error: str | None = None
    #: Where each fetched document landed, keyed by the URL field it came from:
    #: `{"introduced_file": {"url": ..., "path": ..., "status": "ok"}}`. Absent
    #: when the run did not pass `--download`. Plain data rather than a nested
    #: dataclass, because a consumer joins it to a bill and writes it back out.
    documents: dict[str, dict] | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestBillRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestIndiaCodeRecord:
    """One India Code state Act / amendment / rule / notification instrument
    (kind='indiacode_instrument')."""

    key: str
    kind: str
    record_type: str
    source: str
    state: str
    status: str
    probed_at: str
    state_handle: str | None = None
    act_handle: str | None = None
    item_handle: str | None = None
    act_id: str | None = None
    act_no: str | None = None
    act_year: str | None = None
    short_title: str | None = None
    department: str | None = None
    act_type: str | None = None
    location: str | None = None
    instrument_type: str | None = None
    is_amendment: bool | None = None
    repealed: bool | None = None
    instrument_date: str | None = None
    description: str | None = None
    description_hi: str | None = None
    lang: str | None = None
    actid: str | None = None
    filename: str | None = None
    source_url: str | None = None
    dest: str | None = None
    source_md5: str | None = None
    sha256: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestIndiaCodeRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# answers.jsonl records
# ---------------------------------------------------------------------------

@dataclass
class AnswerQaResponse:
    """One Q/A extraction (kind='qa_response') from answers.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    question_text: str
    answer_text: str
    confidence: float
    extractor: str
    boundary_marker: str
    run_id: str | None = None
    language_classified: list = field(default_factory=list)
    source_report_type: str | None = None
    question_subject: str | None = None
    question_stem: str | None = None
    question_body: str | None = None
    answer_minister_name: str | None = None
    answer_body: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "AnswerQaResponse":
        return _from_dict(cls, d)


@dataclass
class AnswerNevaQaResponse:
    """One NeVA Gujarati Q/A extraction (kind='neva_qa_response') from answers.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    question_text: str
    answer_text: str
    confidence: float
    quality: str
    extractor: str
    boundary_marker: str = ""
    question_subject: str | None = None
    question_ref: str | None = None
    language_classified: list = field(default_factory=list)
    #: 'text_layer' | 'ocr' — which read produced this record. Appended last:
    #: inserting ahead of an existing optional field breaks positional calls.
    text_source: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "AnswerNevaQaResponse":
        return _from_dict(cls, d)


@dataclass
class NevaDistrictRowRecord:
    """One district→figures table row from neva_district_rows.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    district: str
    figures: list
    primary_figure: float
    raw_line: str
    quality: str
    extractor: str
    area: str = ""
    line_no: int | None = None
    language_classified: list = field(default_factory=list)
    #: 'text_layer' | 'ocr' — which read produced this record. Appended last:
    #: inserting ahead of an existing optional field breaks positional calls.
    text_source: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "NevaDistrictRowRecord":
        return _from_dict(cls, d)


@dataclass
class AnswerAtrResponse:
    """One ATR recommendation/response pair (kind='atr_response') from answers.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    recommendation_no: int
    recommendation_text: str
    response_text: str
    confidence: float
    extractor: str
    run_id: str | None = None
    language_classified: list = field(default_factory=list)
    source_report_type: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "AnswerAtrResponse":
        return _from_dict(cls, d)


@dataclass
class AnswerDfgRecommendation:
    """One DFG/committee recommendation (kind='dfg_recommendation') from answers.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    recommendation_no: int
    recommendation_text: str
    confidence: float
    extractor: str
    run_id: str | None = None
    language_classified: list = field(default_factory=list)
    source_report_type: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "AnswerDfgRecommendation":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (legacy DSpace item)
# ---------------------------------------------------------------------------

@dataclass
class ManifestLegacyDspaceRecord:
    """One legacy-DSpace (XMLUI/JSPUI) item record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    portal_name: str
    handle_id: str
    handle_prefix: str
    status: str
    probed_at: str
    title: str | None = None
    issue_date_raw: str | None = None
    publisher: str | None = None
    type: str | None = None
    collection: str | None = None
    bitstream_paths: list = field(default_factory=list)
    downloads: list = field(default_factory=list)
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestLegacyDspaceRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestDspaceRestRecord:
    """One item of a DSpace 7 or later repository, from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    portal_name: str
    handle: str
    uuid: str
    status: str
    probed_at: str
    title: str | None = None
    issue_date: str | None = None
    type: str | None = None
    metadata: dict = field(default_factory=dict)
    files: list = field(default_factory=list)
    downloads: list = field(default_factory=list)
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestDspaceRestRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl records (Koha public REST API)
# ---------------------------------------------------------------------------

@dataclass
class ManifestKohaItemRecord:
    """One held item enumerated through a Koha public REST API."""

    key: str
    kind: str
    record_type: str
    source: str
    source_url: str
    portal_name: str
    item_id: int
    biblio_id: int
    biblio: dict
    page: int
    source_total_count: int
    status: str
    probed_at: str
    barcode: str | None = None
    callnumber: str | None = None
    home_library_id: str | None = None
    withdrawn: int | None = None
    lost_status: int | None = None
    embedded: dict = field(default_factory=dict)
    holdings_count: int | None = None
    marc: dict | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestKohaItemRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestKohaBiblioRecord:
    """One held biblio deepened with verbatim MARC-in-JSON."""

    key: str
    kind: str
    record_type: str
    source: str
    source_url: str
    portal_name: str
    biblio_id: int
    holdings_count: int
    marc: dict
    status: str
    probed_at: str
    item_id: int | None = None
    barcode: str | None = None
    callnumber: str | None = None
    home_library_id: str | None = None
    withdrawn: int | None = None
    lost_status: int | None = None
    biblio: dict | None = None
    embedded: dict = field(default_factory=dict)
    page: int | None = None
    source_total_count: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestKohaBiblioRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (MoSPI eSankhyiki pull)
# ---------------------------------------------------------------------------

@dataclass
class ManifestMospiRecord:
    """One MoSPI eSankhyiki API pull record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    dataset: str
    endpoint: str
    rows: int
    csv_path: str
    sha256: str
    fetched_at: str
    probed_at: str
    params: dict = field(default_factory=dict)
    truncated: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestMospiRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (headless-browser page capture)
# ---------------------------------------------------------------------------

@dataclass
class ManifestRenderedPageRecord:
    """One headless-browser page capture from manifest.jsonl.

    ``status`` and ``rendered`` are the fields that matter: ``shell_only``
    means the browser got a well-formed document with none of the data in it.
    """

    key: str
    kind: str
    record_type: str
    source_family: str
    source: str
    url: str
    acquired_via: str
    render_engine: str
    status: str
    fetched_at: str
    probed_at: str
    rendered: bool | None = None
    reason: str | None = None
    text_chars: int | None = None
    html_bytes: int | None = None
    frameworks: list = field(default_factory=list)
    missing_text: list = field(default_factory=list)
    http_status: int | None = None
    wait_for: str | None = None
    dest: str | None = None
    sha256: str | None = None
    error: str | None = None

    #: A mode, never a verdict. Omitting it left a consumer unable to tell a
    #: preview run from a real capture — see the schema's own description.
    #: APPENDED, not inserted: a new field in the middle shifts every later
    #: field's position for anyone constructing this record positionally.
    dry_run: bool | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestRenderedPageRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (court judgment / case record)
# ---------------------------------------------------------------------------

@dataclass
class ManifestCourtRecord:
    """One court record from manifest.jsonl.

    Covers both providers. ``provider`` says which, and the optional fields
    below split cleanly along it: ``docid``/``court``/``judgment_date`` are
    Indian Kanoon's, while ``raw``/``raw_sha256``/``tool_args`` carry an
    external eCourts tool's own output verbatim (see courts.py's licence note).
    """

    key: str
    kind: str
    record_type: str
    source_family: str
    provider: str
    source: str
    status: str
    fetched_at: str
    probed_at: str
    docid: int | None = None
    title: str | None = None
    court: str | None = None
    judgment_date: str | None = None
    num_cites: int | None = None
    num_cited_by: int | None = None
    headline: str | None = None
    position: int | None = None
    query: str | None = None
    url: str | None = None
    filename: str | None = None
    dest: str | None = None
    sha256: str | None = None
    bytes: int | None = None
    error: str | None = None
    acquired_via: str | None = None
    tool_command: str | None = None
    tool_args: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    raw_sha256: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestCourtRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (tabled paper / title-search item)
# ---------------------------------------------------------------------------

@dataclass
class ManifestTabledPaperRecord:
    """One eLibrary title-search item (e.g. Papers Laid) from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    uuid: str
    status: str
    probed_at: str
    run_id: str | None = None
    handle: str | None = None
    title: str | None = None
    date_issued: str | None = None
    uri: str | None = None
    query: str | None = None
    downloads: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestTabledPaperRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (attendance)
# ---------------------------------------------------------------------------

@dataclass
class ManifestAttendanceRecord:
    """One Lok Sabha member-wise attendance record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    house: str
    loksabha: int
    session_no: int
    probed_at: str
    mpsno: int | None = None
    member_name: str | None = None
    constituency: str | None = None
    state: str | None = None
    state_code: str | None = None
    signed_days_count: int | None = None
    division: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestAttendanceRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (MyNeta candidate affidavit)
# ---------------------------------------------------------------------------

@dataclass
class ManifestMynetaRecord:
    """One ADR/MyNeta Lok Sabha 2024 candidate affidavit record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    election: str
    candidate_id: int
    source_url: str
    probed_at: str
    constituency_id: int | None = None
    constituency_name: str | None = None
    name: str | None = None
    winner_status: str | None = None
    party: str | None = None
    age: int | None = None
    self_profession: str | None = None
    spouse_profession: str | None = None
    education_category: str | None = None
    assets_rupees: int | None = None
    liabilities_rupees: int | None = None
    criminal_cases_declared: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestMynetaRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (PRS MP Track)
# ---------------------------------------------------------------------------

@dataclass
class ManifestPrsMpTrackRecord:
    """One PRS Legislative Research MP Track record from manifest.jsonl."""

    key: str
    kind: str
    record_type: str
    source: str
    source_page_url: str
    csv_url: str
    house: str
    house_code: str
    mp_election_index: int | None
    mp_name: str | None
    status: str
    probed_at: str
    csv_path: str | None = None
    csv_sha256: str | None = None
    loksabha: int | None = None
    nature_membership: str | None = None
    term_start_date_raw: str | None = None
    term_end_date_raw: str | None = None
    term: str | None = None
    constituency: str | None = None
    state: str | None = None
    party: str | None = None
    gender: str | None = None
    educational_qualification: str | None = None
    educational_qualification_details: str | None = None
    age: int | None = None
    debates: Any = None
    private_member_bills: Any = None
    questions: Any = None
    attendance: Any = None
    mp_note: str | None = None
    national_average_debate: Any = None
    national_average_pmb: Any = None
    national_average_questions: Any = None
    attendance_national_average: Any = None
    state_average_debate: Any = None
    state_average_pmb: Any = None
    state_average_questions: Any = None
    attendance_state_average: Any = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestPrsMpTrackRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (PRS Bill Track)
# ---------------------------------------------------------------------------

@dataclass
class ManifestPrsBillTrackRecord:
    """One PRS Legislative Research Bill Track record from manifest.jsonl.

    Bill Track is a tracker, not an archive: a bill moves between statuses over
    time, so a corpus may hold more than one row per ``key`` and the newest row
    is the current one.
    """

    key: str
    kind: str
    record_type: str
    source: str
    source_page_url: str
    title: str
    url: str
    slug: str
    bill_status: str
    status: str
    probed_at: str

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestPrsBillTrackRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestPrsPublicationRecord:
    """One PRS policy publication (Report Summary or Vital Stats) record.

    Both listings render from the same template, so one record shape covers
    them; ``surface`` and ``kind`` say which. ``pdf_url`` is None when PRS
    offers no download for the item.
    """

    key: str
    kind: str
    record_type: str
    source: str
    surface: str
    source_page_url: str
    title: str
    url: str
    slug: str
    status: str
    probed_at: str
    pdf_url: str | None = None
    pdf_path: str | None = None
    pdf_sha256: str | None = None
    error: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestPrsPublicationRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# manifest.jsonl record (pre-admission question lists / Bulletins)
# ---------------------------------------------------------------------------

@dataclass
class ManifestQuestionListRecord:
    """One pre-admission List of Questions or Bulletin record from manifest.jsonl."""

    key: str
    run_id: str
    kind: str
    record_type: str
    source: str
    house: str
    session_no: int
    sitting_date: str
    document_kind: str
    document_type: str
    fetch_status: str
    fetched_at: str
    probed_at: str
    loksabha: int | None = None
    pdf_url: str | None = None
    pdf_path: str | None = None
    sha256: str | None = None
    question_rows_extracted: int | None = None
    question_rows_expected: int | None = None
    question_rows_bleeding: int | None = None
    parse_status: str | None = None
    corrigenda_present: bool | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestQuestionListRecord":
        return _from_dict(cls, d)


@dataclass
class QuestionListRowRecord:
    """One parsed row from questions_list.jsonl."""

    key: str
    kind: str
    house: str
    sitting_date: str
    list_type: str
    qno: str
    askers: list[str]
    source_pdf: str
    extractor: str
    extracted_at: str
    subject: str | None = None
    ministry: str | None = None
    text: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "QuestionListRowRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# vacancy_rows.jsonl record
# ---------------------------------------------------------------------------

@dataclass
class VacancyRowRecord:
    """One typed vacancy-disclosure row (kind='vacancy_row') from vacancy_rows.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    layout: str
    vacant_stated: bool
    confidence: float
    extractor: str
    run_id: str | None = None
    ministry: str | None = None
    org_unit: str | None = None
    service: str | None = None
    group: str | None = None
    category: str | None = None
    sanctioned: int | None = None
    in_position: int | None = None
    vacant: int | None = None
    date_of_data: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "VacancyRowRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# outsourcing_rows.jsonl record
# ---------------------------------------------------------------------------

@dataclass
class OutsourcingRowRecord:
    """One outsourcing/consultancy signal (kind='outsourcing_signal') from outsourcing_rows.jsonl."""

    key: str
    kind: str
    source_pdf: str
    extracted_at: str
    signal: str
    term: str
    context: str
    line_no: int
    extractor: str
    run_id: str | None = None
    value: float | None = None
    unit: str | None = None
    sanctioned: int | None = None
    vacant: int | None = None
    committee: str | None = None
    report_type: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "OutsourcingRowRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# atr_linkage.jsonl record
# ---------------------------------------------------------------------------

@dataclass
class AtrLinkageRecord:
    """One ATR linkage record from atr_linkage.jsonl."""

    atr_key: str
    atr_title: str
    references_report_no: int
    extracted_at: str
    extractor: str
    atr_no: Any = None
    house: str | None = None
    committee_slug: str | None = None
    references_report_key: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "AtrLinkageRecord":
        return _from_dict(cls, d)


# ---------------------------------------------------------------------------
# _runs.jsonl record
# ---------------------------------------------------------------------------

@dataclass
class RunRecord:
    """One run audit record from _runs.jsonl."""

    run_id: str
    kind: str
    scope: dict
    topic_name: str
    topic_path: str
    topic_hash: str
    classifier_mode: str
    classifier_config_redacted: dict
    tool_version: str
    started_at: str
    added: int
    errors: list = field(default_factory=list)
    bucket_attempts: list = field(default_factory=list)
    ended_at: str | None = None
    elapsed_ms: float | None = None
    #: 'complete' | 'partial' | 'failed'. Optional because corpora written
    #: before the field existed have no value — absent means unaudited, not
    #: clean. Declared here so the typed API does not silently drop it:
    #: _from_dict discards unknown keys.
    #: APPENDED LAST on purpose: inserting a field ahead of an existing
    #: optional one silently reassigns every positional argument after it.
    status: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "RunRecord":
        return _from_dict(cls, d)


__all__ = [
    "ManifestQaRecord",
    "ManifestCommitteeReportRecord",
    "ManifestDpeCsrRecord",
    "ManifestMcaCsrRecord",
    "ManifestMinesDmftRecord",
    "ManifestDoePayAllowancesRecord",
    "ManifestAttendanceRecord",
    "ManifestMynetaRecord",
    "ManifestPrsMpTrackRecord",
    "ManifestDspaceRestRecord",
    "ManifestCensusHandbookRecord",
    "ManifestGovtAssuranceRecord",
    "ManifestLegacyDspaceRecord",
    "ManifestDataverseRecord",
    "ManifestDocumentListingRecord",
    "ManifestMinistrySeriesRecord",
    "ManifestKohaItemRecord",
    "ManifestKohaBiblioRecord",
    "ManifestMospiRecord",
    "ManifestCourtRecord",
    "ManifestRenderedPageRecord",
    "ManifestTabledPaperRecord",
    "ManifestBudgetRecord",
    "ManifestCkanResourceRecord",
    "ManifestMunicipalBudgetRecord",
    "ManifestAcademicJobRecord",
    "ManifestFloorDebateRecord",
    "ManifestBillRecord",
    "ManifestIndiaCodeRecord",
    "AnswerQaResponse",
    "AnswerNevaQaResponse",
    "AnswerAtrResponse",
    "AnswerDfgRecommendation",
    "NevaDistrictRowRecord",
    "VacancyRowRecord",
    "OutsourcingRowRecord",
    "ReraProjectRowRecord",
    "ManifestReraListingRecord",
    "AtrLinkageRecord",
    "RunRecord",
    # Re-exported from entities
    "Person",
    "MpMembership",
    "CommitteeMembership",
    "MinisterialAppointment",
    "BureaucraticPosting",
]


@dataclass
class ManifestNaiCatalogueRecord:
    """One Abhilekh Patal (National Archives of India) catalogue description.

    Catalogue only. The scanned record behind it is not publicly downloadable,
    so there is no dest or sha256 and `status` is always metadata_only.
    """

    key: str
    kind: str
    record_type: str
    source_family: str
    source: str
    publisher: str
    item_id: str
    url: str
    title: str
    search_query: str
    status: str
    fetched_at: str
    probed_at: str
    #: Required by the schema and by the adapter: the site's WAF challenges every
    #: commoner-probe identity, so which one was presented IS the provenance.
    #: Declared here because `_from_dict` filters to declared fields — omitting
    #: it silently dropped the audit trail for every typed-API consumer.
    user_agent: str = ""
    identifier: str | None = None
    year: int | None = None
    page_count: int | None = None
    language: str | None = None
    keywords: str | None = None
    extra: dict | None = None
    result_page: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestNaiCatalogueRecord":
        return _from_dict(cls, d)


@dataclass
class ManifestWaybackCaptureRecord:
    """One Wayback Machine capture-index entry.

    `digest` is the load-bearing field: two captures with the same digest are
    byte-identical, so a change history is the sequence of digest changes, not
    the sequence of crawls.
    """

    key: str
    kind: str
    record_type: str
    source_family: str
    source: str
    publisher: str
    query_url: str
    url: str
    timestamp: str
    snapshot_url: str
    status: str
    fetched_at: str
    probed_at: str
    captured_at: str | None = None
    http_status: str | None = None
    digest: str | None = None
    media_type: str | None = None
    length: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ManifestWaybackCaptureRecord":
        return _from_dict(cls, d)
