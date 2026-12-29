# Output schema reference

Complete field-level documentation for every file that `commoner-probe` writes.
Each section gives a **field table** with five columns:

| Column | Meaning |
|---|---|
| Field | JSON key as written in the file |
| Type | JSON type (or Python type notation for compound values) |
| Required | Always present (`yes`), present only when a condition is met (`cond`), or never required (`no`) |
| Enum / format | Legal values or format note |
| Provenance | Source module : approx line |

> **Joins** between files are listed at the end of this document.  
> **Controlled vocabularies** (enum values shared across files) are also listed
> at the end.

---

## `manifest.jsonl`

One record per downloaded parliamentary question or committee report.
Append-only; each record is a self-contained JSON object on its own line.
Records come in **five shapes** discriminated by `kind` and, for parliamentary
records, `house`.

### Shape A — Lok Sabha Q/A (`kind = "qa"`, `house = "Lok Sabha"`)

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"LS\|{qtype_char}\|{qno}\|{date}"` | sansad.py:33 |
| `run_id` | string | cond | UUID4 hex (32 chars); present in all freshly probed corpora | sansad.py:258 |
| `kind` | string | yes | `"qa"` | sansad.py:259 |
| `house` | string | yes | `"Lok Sabha"` | sansad.py:260 |
| `uuid` | string | yes | LS e-library item UUID | sansad.py:261 |
| `handle` | string | cond | LS e-library handle; may be null | sansad.py:262 |
| `title` | string | yes | Question title from `dc.title` | sansad.py:263 |
| `date` | string | yes | ISO date `YYYY-MM-DD` or `""` | sansad.py:264 |
| `qtype` | string | yes | See vocabulary; `""` if not set | sansad.py:265 |
| `qno` | string | yes | Question number string | sansad.py:266 |
| `session` | string | yes | Session number from `dc.identifier.sessionnumber` | sansad.py:267 |
| `loksabhanumber` | string | yes | Lok Sabha number from `dc.identifier.loksabhanumber` | sansad.py:268 |
| `ministry` | string | yes | Ministry name; falls back to crawl filter value | sansad.py:269 |
| `askers` | string[] | yes | Raw asker names as listed in the record | sansad.py:270 |
| `asker_details` | object[] | yes | One element per asker: `{name, party, party_name, house}`; `party`/`party_name`/`house` may be null if roster lookup fails | sansad.py:117-127 |
| `asker_entity_ids` | (string\|null)[] | yes | Parallel to `askers`; `null` when not resolved | sansad.py:130 |
| `responder_entity_id` | string\|null | yes | Reserved; always `null` in current version | sansad.py:131 |
| `responder_role_at_event` | string\|null | yes | Reserved; always `null` in current version | sansad.py:132 |
| `uri` | string | yes | Persistent URI from `dc.identifier.uri` | sansad.py:271 |
| `source` | string | yes | `"elibrary.sansad.in"` | sansad.py:272 |
| `found_via_group` | string | yes | Topic search_group name that found this record | sansad.py:273 |
| `found_via_query` | string | yes | Exact query string | sansad.py:274 |
| `probed_at` | string | cond | ISO datetime of probe (seconds precision); present in all freshly probed corpora | sansad.py:275 |
| `language_classified` | string[] | yes | Default `["en"]`; set by extractor if different | sansad.py:288 |
| `pdf_url` | string | cond | Absolute PDF URL; present only when download succeeded | sansad.py:286 |
| `pdf_path` | string | cond | Path relative to corpus `out_dir`; present only when download succeeded | sansad.py:287 |

---

### Shape B — Rajya Sabha Q/A (`kind = "qa"`, `house = "Rajya Sabha"`)

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"RS\|{qtype_char}\|{qno}\|{date}"` | sansad.py:33 |
| `run_id` | string | cond | UUID4 hex; present in all freshly probed corpora | sansad.py:400 |
| `kind` | string | yes | `"qa"` | sansad.py:402 |
| `house` | string | yes | `"Rajya Sabha"` | sansad.py:403 |
| `qslno` | string\|integer\|null | yes | RS serial question number, as typed by the source (live API returns integers) | sansad.py:404 |
| `ses_no` | integer\|null | yes | Rajya Sabha session number | sansad.py:405 |
| `title` | string | yes | Question title (`qtitle`) | sansad.py:406 |
| `date` | string | yes | ISO date `YYYY-MM-DD` converted from `DD.MM.YYYY` | sansad.py:407 |
| `qtype` | string | yes | See vocabulary | sansad.py:408 |
| `qno` | string | yes | Question number | sansad.py:409 |
| `ministry` | string | yes | Ministry name from `min_name` | sansad.py:410 |
| `askers` | string[] | yes | Raw asker name; single-element list from `name` field | sansad.py:411 |
| `asker_details` | object[] | yes | Same structure as Shape A | sansad.py:117-127 |
| `asker_entity_ids` | (string\|null)[] | yes | Parallel to `askers` | sansad.py:130 |
| `responder_entity_id` | string\|null | yes | Reserved; always `null` | sansad.py:131 |
| `responder_role_at_event` | string\|null | yes | Reserved; always `null` | sansad.py:132 |
| `question_text` | string\|null | yes | Full question text; the RS API, and the LS portal list up to LS 16 session 4 (May 2015); null after it | sansad.py:412 |
| `answer_text` | string\|null | yes | Full answer text; the RS API, and the LS portal list up to LS 16 session 4 (May 2015); null after it | sansad.py:413 |
| `answer_text_hindi` | string\|null | cond | Hindi answer text, where the source serves one beside the English answer | sansad.py |
| `document_qno` | string\|null | cond | The question number the answer prints for itself; null when it prints none | sansad.py |
| `document_qno_status` | string | cond | `verified`, `mismatch` or `unreadable`; see below | sansad.py |
| `pdf_url` | string\|null | yes | PDF URL (English); may be null | sansad.py:414 |
| `pdf_url_hindi` | string\|null | yes | Hindi PDF URL; may be null | sansad.py:415 |
| `pdf_path` | string | cond | Relative path; present only when download succeeded | sansad.py:428 |
| `mp_code` | integer\|null | cond | Stable member code echoed by the API row; stamped on member-ID retrieval | sansad.py |
| `source` | string | yes | `"rsdoc.nic.in"` | sansad.py:416 |
| `found_via_query` | string | yes | Ministry filter string used as crawl query | sansad.py:417 |
| `status` | string | yes | Raw question status from API | sansad.py:418 |
| `probed_at` | string | cond | ISO datetime of probe; present in all freshly probed corpora | sansad.py:419 |
| `language_classified` | string[] | yes | Default `["en"]` | sansad.py:429 |

**Note — field divergence vs Shape A**: RS Q/A records lack `uuid`, `handle`,
`session`, `loksabhanumber`, `uri`, `found_via_group`. They carry `qslno`,
`ses_no`, `question_text`, `answer_text`, `pdf_url_hindi`, `status` instead.

**Note — LS member-ID variant (`--mp-code`)**: LS records retrieved
via the sansad.in portal question list carry `source =
"sansad.in/api_ls/question"`, `mp_code` (the requested roster mpCode),
`pdf_url_hindi`, and `found_via_query = "mp_code:{N}"`; they lack `uuid`,
`handle`, `uri`, and `found_via_group` (the portal list is not the eLibrary
DSpace surface).
Both shapes share `key`, `run_id`, `kind`, `house`, `title`, `date`, `qtype`,
`qno`, `ministry`, `askers`, `asker_details`, `asker_entity_ids`,
`responder_entity_id`, `responder_role_at_event`, `source`, `found_via_query`,
`probed_at`, `language_classified`, `pdf_url`, `pdf_path`.

---

### Shape C — LS committee report (`kind = "committee_report"`, `house = "Lok Sabha"`)

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"LS\|{slug}\|{report_no}\|{lok_sabha_no}"` | committees.py:339 |
| `run_id` | string | cond | UUID4 hex; present in all freshly probed corpora | committees.py:345 |
| `kind` | string | yes | `"committee_report"` | committees.py:347 |
| `house` | string | yes | `"Lok Sabha"` | committees.py:344 |
| `report_type` | string | yes | See `report_type` vocabulary | committees.py:348 |
| `presented_via` | string | yes | See `presented_via` vocabulary | committees.py:349 |
| `committee_slug` | string | yes | Slug key (e.g. `"finance"`, `"health"`) | committees.py:350 |
| `committee_name` | string | yes | Human-readable committee name | committees.py:351 |
| `report_no` | string\|integer\|null | yes | Report number from API (integer or string depending on house) | committees.py:352 |
| `loksabha_no` | integer\|string | yes | Lok Sabha number (e.g. `18`) | committees.py:353 |
| `title` | string | yes | Subject of report | committees.py:354 |
| `title_hindi` | string\|null | yes | Hindi subject; may be null | committees.py:355 |
| `language_classified` | string[] | yes | `["en"]` | committees.py:356 |
| `date` | string | yes | Best-available presentation/adoption date (ISO) | committees.py:357 |
| `date_presented_ls` | string | yes | ISO date or `""`; from `PresentedInLS` | committees.py:358 |
| `date_laid_rs` | string | yes | ISO date or `""`; from `LaidInRS` | committees.py:359 |
| `date_presented_speaker` | string | yes | ISO date or `""`; from `PresentedToSpeaker` | committees.py:360 |
| `date_adoption` | string | yes | ISO date or `""`; from `dateOfAdoption` | committees.py:361 |
| `pdf_url` | string\|null | yes | English PDF URL | committees.py:362 |
| `pdf_url_hindi` | string\|null | yes | Hindi PDF URL; may be null | committees.py:363 |
| `pdf_path` | string | cond | Relative path; present only when download succeeded | committees.py:375 |
| `source` | string | yes | `"sansad.in/api_ls/committee"` | committees.py:364 |
| `probed_at` | string | cond | ISO datetime; present in all freshly probed corpora | committees.py:365 |

---

### Shape D — RS committee report (`kind = "committee_report"`, `house = "Rajya Sabha"`)

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"RS\|{slug}\|{report_no}"` | committees.py:457 |
| `run_id` | string | cond | UUID4 hex; present in all freshly probed corpora | committees.py:464 |
| `kind` | string | yes | `"committee_report"` | committees.py:466 |
| `house` | string | yes | `"Rajya Sabha"` | committees.py:465 |
| `report_type` | string | yes | See `report_type` vocabulary | committees.py:467 |
| `presented_via` | string | yes | `"rs_only"` or `"none"`; see vocabulary | committees.py:461 |
| `committee_slug` | string | yes | Slug key | committees.py:468 |
| `committee_name` | string | yes | Human-readable committee name | committees.py:469 |
| `report_no` | string\|integer\|null | yes | Report number from API | committees.py:470 |
| `title` | string | yes | Subject of report | committees.py:471 |
| `title_hindi` | string\|null | yes | Hindi subject; may be null | committees.py:472 |
| `language_classified` | string[] | yes | `["en"]` | committees.py:473 |
| `date` | string | yes | Best-available date (ISO) | committees.py:474 |
| `date_presentation` | string | yes | ISO date or `""`; from `dateOfPresentation` | committees.py:476 |
| `date_adoption` | string | yes | ISO date or `""`; from `dateOfAdoption` | committees.py:477 |
| `pdf_url` | string\|null | yes | English PDF URL | committees.py:478 |
| `pdf_url_hindi` | string\|null | yes | Hindi PDF URL; may be null | committees.py:479 |
| `pdf_path` | string | cond | Relative path; present only when download succeeded | committees.py:490 |
| `source` | string | yes | `"sansad.in/api_rs/committee"`. Rajya Sabha committee reports keep this value. Since October 2026 they come from `integration.rajyasabha.digital`. | committees.py:480 |
| `probed_at` | string | cond | ISO datetime; present in all freshly probed corpora | committees.py:481 |

**Note — field divergence between LS and RS committee reports**: LS reports carry
`loksabha_no`, `date_presented_ls`, `date_laid_rs`, `date_presented_speaker`.
RS reports carry `date_presentation` instead. Both shapes share all other fields.

---

### Shape E — MCA CSR company-spend export (`kind = "mca_csr_company_spend"`)

One record per MCA CDM CSR CSV export produced by `commoner-probe mca-csr`.
Source page verified on 2026-07-29: `https://mcacdm.nic.in/csr-data`.
Download endpoint: `POST https://mcacdm.nic.in/cdm/export.php`.

Apex only. The certificate MCA installed on 2026-07-02 carries a single SAN,
`DNS:mcacdm.nic.in`, so a `www.` request fails TLS hostname verification before
any redirect can be followed. The portal offers FY 2014-15 to FY 2023-24;
FY 2024-25 is not published, and requesting it trips the CSV-header guard
rather than writing an error page to disk.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"MCA_CSR\|FY {YYYY-YY}"` | csr/mca.py |
| `kind` | string | yes | `"mca_csr_company_spend"` | csr/mca.py |
| `record_type` | string | yes | `"mca_csr_company_spend"` | csr/mca.py |
| `year` | string | yes | `YYYY-YY` | csr/mca.py |
| `financial_year` | string | yes | `FY YYYY-YY` | csr/mca.py |
| `filename` | string | yes | `mca_csr_company_spend_{year}.csv` | csr/mca.py |
| `dest` | string | yes | Local CSV path | csr/mca.py |
| `source_page` | string | yes | MCA CDM CSR page URL | csr/mca.py |
| `url` | string | yes | MCA CDM export endpoint URL | csr/mca.py |
| `status` | string | yes | `pending`, `dry_run`, `downloaded`, `skipped_exists` | csr/mca.py |
| `sha256` | string | cond | 64-char lowercase hex; present when file exists/downloaded | csr/mca.py |
| `timestamp_utc` | string | yes | ISO datetime | csr/mca.py |
| `probed_at` | string | yes | ISO datetime | csr/mca.py |

The CSV header currently emitted by MCA CDM is:
`Company Name`, `Financial Year`, `PSU/Non-PSU`, `CSR State`,
`CSR Development Sector`, `CSR Sub Development Sector`, and
`Project Amount Spent (In INR Cr.)`.

---

### Shape F — India Code state instrument (`kind = "indiacode_instrument"`)

One record per Act, amendment, rule, regulation, notification, order,
circular, ordinance, or statute produced by `commoner-probe indiacode`.
Source verified live 2026-12-29 against indiacode.gov.in.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"INDIACODE\|{state_handle}\|{item_handle}\|{instrument_type}\|{file id}"`. Ends in `-` when there is no file | indiacode.py |
| `kind` | string | yes | `"indiacode_instrument"` | indiacode.py |
| `record_type` | string | yes | `"indiacode_instrument"` | indiacode.py |
| `source` | string | yes | `"indiacode.gov.in"`, or `"indiacode.nic.in"` before the site moved | indiacode.py |
| `state` | string | yes | State/UT name | indiacode.py |
| `state_handle` | string\|null | cond | India Code parent-collection handle | indiacode.py |
| `act_handle` | string\|null | cond | Handle of the parent Act. Null when the site lists no such Act | indiacode.py |
| `item_handle` | string\|null | cond | Handle of the instrument itself | indiacode.py |
| `act_id` | string\|null | cond | Site's internal "Act ID" metadata field | indiacode.py |
| `act_no` | string\|null | cond | "Act Number" metadata field | indiacode.py |
| `act_year` | string\|null | cond | "Act Year" metadata field | indiacode.py |
| `short_title` | string\|null | cond | "Short Title" metadata field | indiacode.py |
| `department` | string\|null | cond | "Department" metadata field | indiacode.py |
| `act_type` | string\|null | cond | "Type" metadata field, e.g. `"STATE"` | indiacode.py |
| `location` | string\|null | cond | "Location" metadata field | indiacode.py |
| `instrument_type` | string\|null | cond | `act`, `rule`, `regulation`, `notification`, `order`, `circular`, `ordinance`, `statute`, `act_amendment`, `schedule`, `schedule_order`, `appendix`, `annexure`, `form`. Null for a type this package does not know | indiacode.py |
| `repealed` | boolean\|null | cond | The site's own flag | indiacode.py |
| `is_amendment` | boolean\|null | cond | `true` when the instrument's description matches `/\bamendment\b/i`; always `false` for `instrument_type = "act"` | indiacode.py |
| `instrument_date` | string\|null | cond | Date as shown on the site (not normalized) | indiacode.py |
| `description` | string\|null | cond | English description; the Act's own `short_title` for `instrument_type = "act"` | indiacode.py |
| `description_hi` | string\|null | cond | Hindi description, when present | indiacode.py |
| `lang` | string\|null | cond | `en` or `hi`, read from the file names and their order. The site does not state it. Null when there is no clue | indiacode.py |
| `actid` | string\|null | cond | The site's longer key for the parent Act | indiacode.py |
| `source_md5` | string\|null | cond | The site's checksum of the stored file. Need not match the saved bytes | indiacode.py |
| `filename` | string\|null | cond | Source filename, e.g. `"32.pdf"` | indiacode.py |
| `source_url` | string\|null | cond | Absolute PDF URL | indiacode.py |
| `dest` | string\|null | cond | Local path relative to corpus `out_dir`; present after download | indiacode.py |
| `status` | string | yes | `pending`, `dry_run`, `downloaded`, `skipped_exists`, `no_pdf_found`, `fetch_error`, `unknown_state`, `absent`, `principal_present`, `amendment_only` | indiacode.py |
| `sha256` | string | cond | 64-char lowercase hex; present when downloaded/skipped_exists | indiacode.py |
| `error` | string | cond | Present on `fetch_error` | indiacode.py |
| `probed_at` | string | yes | ISO datetime | indiacode.py |

Central Acts live in a separate India Code collection tree and are out of
scope for this adapter (state statutory instruments only).

---

### Shape G — DPE CPSE CSR document (`kind = "dpe_csr_document"`)

One record per CSR disclosure document produced by `commoner-probe dpe-csr`.
Sourced from `www.dpe.gov.in/cms/wp-json` (Document Repository posts).

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `"DPE_CSR\|{id}"` | csr/dpe.py |
| `kind` | string | yes | `"dpe_csr_document"` | csr/dpe.py |
| `record_type` | string | yes | `"dpe_csr_document"` | csr/dpe.py |
| `id` | integer | yes | WordPress post ID | csr/dpe.py |
| `date` | string | yes | ISO datetime of publication | csr/dpe.py |
| `title` | string | yes | Title of the document | csr/dpe.py |
| `filename` | string | yes | File name of the downloaded document | csr/dpe.py |
| `dest` | string | yes | Local path relative to corpus | csr/dpe.py |
| `url` | string | yes | Original source URL | csr/dpe.py |
| `status` | string | yes | `pending`, `dry_run`, `downloaded`, `skipped_exists`, `error` | csr/dpe.py |
| `error` | string | cond | Why no file was saved. Present only when `status` is `error` | csr/dpe.py |
| `sha256` | string | cond | 64-char lowercase hex | csr/dpe.py |
| `timestamp_utc` | string | yes | ISO datetime | csr/dpe.py |
| `probed_at` | string | yes | ISO datetime | csr/dpe.py |

---

## `_runs.jsonl`

One record per crawl invocation (one per `crawl_ls` / `crawl_rs` / `crawl_committees` call).
Produced by `commoner_probe/runlog.py`.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `run_id` | string | yes | UUID4 hex; same value stamped on manifest records | runlog.py:136 |
| `kind` | string | yes | `"committee_report"` or `"qa"` | runlog.py:94 |
| `scope` | object | yes | Crawl parameters: `house`, `from_date`, `to_date`, `max_records`, `download`, etc. Free-form per crawler kind | runlog.py:95 |
| `topic_name` | string | yes | `TopicProfile.name` | runlog.py:96 |
| `topic_path` | string | yes | Path to the topic JSON on disk at probe time | runlog.py:97 |
| `topic_hash` | string | yes | `"sha256:{hex}"` of raw topic file bytes; `"sha256:unknown"` for topic-less runs (`--member`, `--all`) | runlog.py:98 |
| `classifier_mode` | string | yes | Always `""` in this version (reserved for schema compat) | runlog.py:99 |
| `classifier_config_redacted` | object | yes | Always `{}` in this version; secrets would be redacted | runlog.py:100 |
| `tool_version` | string | yes | `commoner-probe` package version at probe time | runlog.py:101 |
| `started_at` | string | yes | ISO datetime | runlog.py:102 |
| `ended_at` | string\|null | yes | ISO datetime; `null` if run did not finish | runlog.py:103 |
| `added` | integer | yes | Records added in this run | runlog.py:104 |
| `status` | string | yes | `"complete"` \| `"partial"` \| `"failed"`. Run outcome derived from `bucket_attempts` — every bucket errored is `failed`, some is `partial`. A file that did not arrive also makes a run `partial`. Crawlers that log no buckets fall back to `errors`. Never derived from `added`: a quiet source and a broken crawl both add nothing | runlog.py:110 |
| `errors` | object[] | yes | `[{where: str, error: str}, ...]`; empty list if clean | runlog.py:105 |
| `bucket_attempts` | object[] | yes | Per-bucket attempt log; schema is free-form. See conventional keys below | runlog.py:106-111 |
| `elapsed_ms` | number | yes | Wall-clock milliseconds | runlog.py:183 |

**Conventional keys in `bucket_attempts[]` for Q/A crawls** (`kind = "ls_qa"` / `"rs_qa"`):

| Key | Type | Note |
|---|---|---|
| `kind` | string | `"ls_qa"` or `"rs_qa"` |
| `group` | string | Topic search_group name (LS only) |
| `query` | string | Search query or ministry like-string |
| `ministry` | string | Ministry filter value |
| `session` | integer | RS session number (RS only) |
| `raw_returned` | integer | Records returned by API before any filter |
| `after_date_filter` | integer | Records after date-range filter |
| `kept` | integer | Records written to manifest |
| `skipped_seen` | integer | Records skipped as already in manifest |
| `qno_status` | object | This bucket's answer-number verdicts: `{"verified": n, "mismatch": n, "unreadable": n}`. Every status appears, including the zeros |
| `qno_mismatches` | integer | The mismatch count. The older spelling, kept for the consumers reading it |
| `elapsed_ms` | number | Bucket wall-clock ms |
| `error` | string\|null | Exception string if bucket failed |

`qno_status` answers a question `qno_mismatches` cannot. A mismatch count of
zero describes a clean slice. It also describes a slice the guard could not
read at all. One run returned 25 of 25 `unreadable` on a layout the guard does
not support, and the mismatch count was 0 throughout.

**Conventional keys in `bucket_attempts[]` for committee crawls**:

| Key | Type | Note |
|---|---|---|
| `committee_slug` | string | Committee slug |
| `house` | string | `"ls"` or `"rs"` |
| `pages_fetched` | integer | Number of API pages fetched |
| `raw_returned` | integer | Records from API |
| `kept` | integer | Records written |
| `elapsed_ms` | number | Bucket wall-clock ms |
| `error` | string\|null | Exception string if failed |

### Auditing an existing corpus for truncation

A sparse crawl output has three possible causes, and `_runs.jsonl` tells them
apart. Check it before reading a thin result as a finding about the source.

**1. The crawl was capped by its own invocation.** `scope.max_records` and
`scope.limit` are the operator's brakes; both default to `None`. A corpus
whose directories all stop at the same round number was capped, not exhausted:

```bash
jq -r '.scope | "\(.max_records)\t\(.limit)\t\(.max_buckets)"' _runs.jsonl | sort -u
```

Any non-`null` value here bounds the result. Across many directories, run it
over all of them — an identical ceiling everywhere is a flag, never a
distribution.

**2. The crawl reached nothing.** `status` is `"failed"` when every bucket
errored, `"partial"` when some did. Since v0.9.1 such a run also exits
non-zero; corpora crawled before that carry the status but were collected by
a command that exited 0.

```bash
jq -r 'select(.status != "complete") | "\(.status)\t\(.added)\t\(.errors|length)"' _runs.jsonl
```

**3. The source genuinely holds little.** `status: "complete"`, no caps in
scope, `bucket_attempts[].raw_returned` summing to roughly `added`. Only this
case licenses a claim about the source.

Records written before `status` existed print as `null` from the recipe above,
so the same command audits an older corpus. `null` means unaudited, not clean:
check `errors|length` on those rows and re-pull if the comparison they feed is
load-bearing.

Worked example — zero-hour's `census-2026`, 1,964 runs across 786 member
directories, verified 2026-07-28. Recipe 1 returns `25 null null` for every
directory: the ceiling was the caller's own `--max-records 25`, uniform across
the corpus. Recipe 2 returns rows like `null 0 38` — 38 bucket errors, nothing
added, and a command that exited 0. Both are visible in the artefact; neither
was a finding about the members.

---

## `_windows.jsonl`

One record per enumeration window attempt (`commoner-probe sansad --all`).
Append-only; the latest record per `window_id` wins. On resume a window is
skipped only when its latest status is `"complete"` and its scope (`qtype`,
and for RS the date bounds) matches the current run; `--reset-window` forces
a re-crawl. Produced by `commoner_probe/sansad.py`.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `window_id` | string | yes | `ls:{from}..{to}` (DSpace, calendar-month-clipped), `ls:{lkNo}:{ses_no}` (LS portal question list), or `rs:{ses_no}` | sansad.py |
| `house` | string | yes | `"ls"` or `"rs"` | sansad.py |
| `from_date` | string\|null | no | ISO date window lower bound (LS DSpace: always set; LS session and RS: run-level filter if any) | sansad.py |
| `to_date` | string\|null | no | ISO date window upper bound | sansad.py |
| `ses_no` | integer\|null | no | Session number (RS: continuous; LS session path: LS-relative) | sansad.py |
| `loksabha` | integer\|null | no | Lok Sabha term (LS session path only). Session numbers are LS-relative, so `ls:18:8` and `ls:17:8` are different windows | sansad.py |
| `qtype` | string\|null | no | qtype filter active for this window's run; null = both | sansad.py |
| `status` | string | yes | `"complete"` or `"suspect"` (run recorded errors in this window) | sansad.py |
| `kept` | integer | yes | Records written to manifest by this window attempt | sansad.py |
| `errors` | integer | yes | Errors recorded during this window attempt | sansad.py |
| `run_id` | string | yes | UUID4 hex matching `_runs.jsonl` run_id | sansad.py |
| `recorded_at` | string | yes | ISO datetime | sansad.py |

---

## `answers.jsonl`

One record per extracted text unit from a downloaded PDF.
Written by `commoner-probe extract-answers`. Three record shapes discriminated by `kind`.

### Common header fields (all three shapes)

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `key` | string | yes | Same as the parent manifest record's `key` | answers.py:543 |
| `run_id` | string | yes | Same as the parent manifest record's `run_id` | answers.py:544 |
| `source_pdf` | string | yes | PDF path relative to corpus `out_dir` | answers.py:545 |
| `extracted_at` | string | yes | ISO datetime (UTC) | answers.py:546 |
| `language_classified` | string[] | yes | `["en"]` | answers.py:547 |
| `source_report_type` | string\|null | yes | `report_type` from the manifest record; `null` for Q/A | answers.py:553 |

### Shape `kind = "qa_response"` (from Q/A PDFs)

Emitted by `split_qa()` in `answers.py`.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `"qa_response"` | answers.py:103 |
| `question_text` | string | yes | Full question half of the PDF | answers.py:104 |
| `answer_text` | string | yes | Full answer half | answers.py:105 |
| `confidence` | number | yes | `0.85` (answer > 50 chars) or `0.5` | answers.py:106 |
| `extractor` | string | yes | `"answers_regex_v1"` | answers.py:107 |
| `boundary_marker` | string | yes | Regex match that split the PDF | answers.py:108 |
| `question_subject` | string | cond | All-caps subject line; omitted when parser found nothing | answers.py:113 |
| `question_stem` | string | cond | "Will the Minister … state:" fragment; omitted when absent | answers.py:115 |
| `question_body` | string | cond | `(a)/(b)/(c)/(d)` sub-questions; omitted when absent | answers.py:117 |
| `answer_minister_name` | string | cond | Minister name stripped from answer prelude; omitted when absent | answers.py:119 |
| `answer_body` | string | cond | Answer text with minister-name prelude removed; omitted when absent | answers.py:121 |

### Shape `kind = "atr_response"` (from Action Taken Report PDFs)

Emitted by `split_atr()`. One record per recommendation/response pair.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `"atr_response"` | answers.py:306 |
| `recommendation_no` | integer | yes | Serial recommendation number | answers.py:307 |
| `recommendation_text` | string | yes | Verbatim recommendation text | answers.py:308 |
| `response_text` | string | yes | Government response; may be `""` if reply boundary not found | answers.py:309 |
| `confidence` | number | yes | `0.9` / `0.5` / `0.4` | answers.py:310 |
| `extractor` | string | yes | `"answers_regex_v1"` | answers.py:311 |

### Shape `kind = "dfg_recommendation"` (from non-ATR committee PDFs)

Emitted by `split_dfg()`. One record per numbered observation paragraph.
Used for Demands for Grants, Bill scrutiny, and Subject reports; the
`source_report_type` field distinguishes them.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `"dfg_recommendation"` | answers.py:368 |
| `recommendation_no` | integer | yes | Paragraph number | answers.py:369 |
| `recommendation_text` | string | yes | Observation/recommendation text | answers.py:370 |
| `confidence` | number | yes | `0.8` (> 80 chars) or `0.5` | answers.py:371 |
| `extractor` | string | yes | `"answers_regex_v1"` | answers.py:372 |

---

## `committee_members.jsonl`

One record per committee per `probe_composition()` call.
Written by `CommitteeProbe.probe_composition()`. Source module: `commoner_probe/committees.py`.

| Field | Type | Req | Description | Source |
|---|---|---|---|---|
| `house` | string | yes | `"LS"` or `"RS"` | committees.py:319 |
| `committee` | string | yes | Committee slug, e.g. `"finance"` | committees.py:320 |
| `committee_name` | string | yes | Human-readable committee name | committees.py:321 |
| `committee_code` | integer | yes | sansad.in committeeCode (LS) or mstCommId (RS) | committees.py:322 |
| `source` | string | yes | `"api"` or `"pdf_llm:<filename>"` | committees.py:323 |
| `members` | array | yes | Enriched member records from MPRoster | committees.py:324 |
| `probed_at` | string | yes | ISO datetime of probe | committees.py:325 |

---

## State-assembly outputs (`commoner-probe state-assembly`)

Four JSONL files written by `StateAssemblyCrawler` (NeVA portals).

### `questions.jsonl`

| Field | Type | Req | Description |
|---|---|---|---|
| `key` | string | yes | Unique record key: `{state}\|q\|{asm}\|{sess}\|{date}\|{q_no}` |
| `record_type` | string | yes | `"question"` |
| `source` | string | yes | `"neva"` |
| `state_code` | string | yes | Two-letter CMS state code, e.g. `"GJ"` |
| `portal_code` | string | yes | Portal subdomain, e.g. `"gujarat"` |
| `assembly_no` | integer | yes | Assembly number |
| `session_no` | integer/string | yes | Session code |
| `session_date_id` | integer/string/null | yes | Date ID within session |
| `question_number` | string | yes | Question number |
| `subject` | string | yes | Subject line |
| `question_text` | string | yes | Full question text |
| `ministry` | string | yes | Answering ministry |
| `member_name` | string | yes | MLA name |
| `constituency` | string | yes | Constituency |
| `pdf_urls` | array | yes | PDF download URLs |
| `pdf_path` | string/null | yes | Local PDF path after download |
| `probed_at` | string | yes | ISO datetime of probe |

### `questions_unlisted.jsonl`

Same schema as `questions.jsonl` but `record_type = "question_unlisted"`.

### `members.jsonl`

| Field | Type | Req | Description |
|---|---|---|---|
| `key` | string | yes | `{state}\|member\|{id}` |
| `record_type` | string | yes | `"member"` |
| `source` | string | yes | `"neva"` |
| `state_code` | string | yes | |
| `portal_code` | string | yes | |
| `assembly_no` | integer | yes | |
| `member_id` | integer | yes | Portal member ID |
| `name` | string | yes | Member name |
| `party` | string | yes | Party affiliation |
| `constituency` | string | yes | Constituency |
| `dob` | string | yes | Date of birth (string from portal) |
| `phone` | string | yes | Contact phone |
| `email` | string | yes | Contact email |
| `photo_url` | string | yes | Photo URL |
| `probed_at` | string | yes | ISO datetime of probe |

### `papers_laid.jsonl`

| Field | Type | Req | Description |
|---|---|---|---|
| `key` | string | yes | `{state}\|paper\|{asm}\|{sess}\|{date}\|{seq}` |
| `record_type` | string | yes | `"paper_laid"` |
| `source` | string | yes | `"neva"` |
| `state_code` | string | yes | |
| `portal_code` | string | yes | |
| `assembly_no` | integer | yes | |
| `session_no` | integer/string | yes | |
| `session_date_id` | integer/string/null | yes | |
| `serial_no` | string | yes | Serial number |
| `title` | string | yes | Document title |
| `ministry` | string | yes | Presenting ministry |
| `pdf_urls` | array | yes | PDF URLs |
| `pdf_path` | string/null | yes | Local path after download |
| `probed_at` | string | yes | ISO datetime of probe |

---

## State-assembly outputs (`commoner-probe state-assembly`)

Written by `StateAssemblyCrawler` to the corpus directory. Source module: `commoner_probe/neva.py`.
All four files share: `key`, `record_type`, `source` (`"neva"`), `state_code`, `portal_code`, `assembly_no`, `probed_at`.

### `questions.jsonl` — listed questions (`record_type = "question"`)

| Field | Type | Req | Description |
|---|---|---|---|
| `key` | string | yes | Unique dedup key |
| `record_type` | string | yes | `"question"` |
| `source` | string | yes | `"neva"` |
| `state_code` | string | yes | E.g. `"GJ"` |
| `portal_code` | string | yes | E.g. `"gujarat"` |
| `assembly_no` | integer | yes | Assembly number |
| `session_no` | integer/string | yes | Session code |
| `session_date_id` | integer/string/null | yes | Date-within-session id |
| `question_number` | string | yes | Question number |
| `subject` | string | yes | Question subject |
| `question_text` | string | yes | Full question text |
| `ministry` | string | yes | Answering ministry |
| `member_name` | string | yes | Asker name |
| `constituency` | string | yes | Asker constituency |
| `pdf_urls` | array | yes | PDF URLs |
| `pdf_path` | string/null | yes | Local PDF path after download |
| `probed_at` | string | yes | ISO datetime of probe |

### `questions_unlisted.jsonl` — unlisted questions (`record_type = "question_unlisted"`)

Same fields as `questions.jsonl`; `session_date_id` is always `null`.

### `members.jsonl` — member directory (`record_type = "member"`)

| Field | Type | Req | Description |
|---|---|---|---|
| `key` | string | yes | Unique dedup key |
| `record_type` | string | yes | `"member"` |
| `state_code` | string | yes | State code |
| `member_id` | integer | yes | NeVA member ID |
| `name` | string | yes | Member name |
| `probed_at` | string | yes | ISO datetime of probe |
| `party` | string | — | Party name |
| `constituency` | string | — | Constituency |
| `dob` | string | — | Date of birth |
| `phone` | string | — | Phone number |
| `email` | string | — | Email address |
| `photo_url` | string | — | Member photo URL |

### `papers_laid.jsonl` — papers to be laid (`record_type = "paper_laid"`)

| Field | Type | Req | Description |
|---|---|---|---|
| `key` | string | yes | Unique dedup key |
| `record_type` | string | yes | `"paper_laid"` |
| `source` | string | yes | `"neva"` |
| `state_code` | string | yes | State code |
| `portal_code` | string | yes | Portal code |
| `assembly_no` | integer | yes | Assembly number |
| `session_no` | integer/string | — | Session code |
| `session_date_id` | integer/string/null | — | Date-within-session id |
| `serial_no` | string | — | Serial number |
| `title` | string | — | Paper title |
| `ministry` | string | — | Ministry |
| `pdf_urls` | array | — | PDF URLs |
| `pdf_path` | string/null | — | Local PDF path |
| `probed_at` | string | yes | ISO datetime of probe |

---

## `atr_linkage.jsonl`

One record per Action Taken Report that could be linked to its original report.
Written by `commoner-probe atr-linkage`. Source module: `commoner_probe/atr_linkage.py`.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `atr_key` | string | yes | `key` of the ATR manifest record | atr_linkage.py:174 |
| `atr_no` | integer\|string\|null | yes | ATR's own report number | atr_linkage.py:175 |
| `house` | string\|null | yes | `"Lok Sabha"` or `"Rajya Sabha"` | atr_linkage.py:176 |
| `committee_slug` | string\|null | yes | Committee slug | atr_linkage.py:177 |
| `atr_title` | string | yes | ATR title truncated to 200 chars | atr_linkage.py:178 |
| `references_report_no` | integer | yes | Report number of the original report cited | atr_linkage.py:179 |
| `references_report_key` | string\|null | yes | Computed `key` of the original report; `null` when key cannot be determined | atr_linkage.py:180 |
| `extracted_at` | string | yes | ISO datetime | atr_linkage.py:181 |
| `extractor` | string | yes | `"atr_linkage_v1"` | atr_linkage.py:182 |

---

## `entities/people.jsonl`

One record per unique person encountered. Written by `EntityStore.save()`.
Source: `commoner_probe/entities.py`.

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `entity_id` | string | yes | `"PERSON_{8-hex}_{slug}"` | entities.py:157 |
| `canonical_name` | string | yes | Normalised canonical name | entities.py:166 |
| `alt_names` | string[] | yes | Additional name forms | entities.py:167 |
| `primary_kind` | string | yes | See vocabulary | entities.py:168 |
| `first_seen_at` | string | yes | ISO datetime | entities.py:169 |
| `last_updated_at` | string | yes | ISO datetime | entities.py:170 |

## `entities/mp_memberships.jsonl`

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `entity_id` | string | yes | FK to `people.jsonl` | entities.py:176 |
| `house` | string | yes | `"ls"` or `"rs"` | entities.py:177 |
| `term` | integer\|null | yes | Lok Sabha number (e.g. `18`) or RS term when known | entities.py:178 |
| `party` | string | yes | Party abbreviation (may be `""`) | entities.py:179 |
| `party_name` | string | yes | Full party name (may be `""`) | entities.py:180 |
| `state` | string\|null | yes | State/UT | entities.py:181 |
| `constituency` | string\|null | yes | Constituency name | entities.py:182 |
| `start` | string\|null | yes | ISO date | entities.py:183 |
| `end` | string\|null | yes | ISO date; `null` = currently sitting | entities.py:184 |
| `fetched_at` | string | yes | ISO datetime | entities.py:185 |

## `entities/committee_memberships.jsonl`

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `entity_id` | string | yes | FK to `people.jsonl` | entities.py:200 |
| `committee_slug` | string | yes | Committee slug | entities.py:201 |
| `house` | string | yes | `"ls"` or `"rs"` | entities.py:202 |
| `role` | string | yes | `"chairperson"` or `"member"` | entities.py:203 |
| `term` | integer\|null | yes | Lok Sabha number | entities.py:204 |
| `start` | string\|null | yes | ISO date | entities.py:205 |
| `end` | string\|null | yes | ISO date | entities.py:206 |
| `fetched_at` | string | yes | ISO datetime | entities.py:207 |

## `entities/ministerial_appointments.jsonl`

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `entity_id` | string | yes | FK to `people.jsonl` | entities.py:210 |
| `ministry` | string | yes | Ministry name | entities.py:211 |
| `rank` | string | yes | `"cabinet"`, `"mos_independent"`, or `"mos"` | entities.py:212 |
| `start` | string\|null | yes | ISO date | entities.py:213 |
| `end` | string\|null | yes | ISO date | entities.py:214 |
| `govt_period` | string\|null | yes | e.g. `"Modi-2"`, `"UPA-1"` | entities.py:215 |
| `fetched_at` | string | yes | ISO datetime | entities.py:216 |

## `entities/bureaucratic_postings.jsonl`

| Field | Type | Required | Enum / format | Provenance |
|---|---|---|---|---|
| `entity_id` | string | yes | FK to `people.jsonl` | entities.py:219 |
| `designation` | string | yes | Job title | entities.py:220 |
| `ministry` | string | yes | Ministry name | entities.py:221 |
| `department` | string\|null | yes | Department name | entities.py:222 |
| `cadre` | string\|null | yes | IAS cadre, e.g. `"UP"`, `"TN"` | entities.py:223 |
| `batch` | integer\|null | yes | IAS batch year | entities.py:224 |
| `start` | string\|null | yes | ISO date | entities.py:225 |
| `end` | string\|null | yes | ISO date | entities.py:226 |
| `fetched_at` | string | yes | ISO datetime | entities.py:227 |

---

## Controlled vocabularies

### `kind` (manifest)

| Value | Meaning |
|---|---|
| `"qa"` | Parliamentary question and answer |
| `"committee_report"` | Standing committee report |

### `house` (manifest, `_runs.jsonl` scope, entity files)

| Value | Context |
|---|---|
| `"Lok Sabha"` | manifest records |
| `"Rajya Sabha"` | manifest records |
| `"ls"` | entity files (`mp_memberships`, `committee_memberships`) |
| `"rs"` | entity files |

### `qtype` (manifest — Q/A shapes)

| Value | Meaning |
|---|---|
| `"STARRED"` | Starred question (oral answer expected) — RS API spelling |
| `"UNSTARRED"` | Unstarred question (written answer) — RS API spelling |
| `"Starred"` | Starred question — LS eLibrary spelling (recorded as the source spells it) |
| `"Unstarred"` | Unstarred question — LS eLibrary spelling |
| `""` | Not classified (rare; treat as unstarred) |

### `report_type` (manifest — committee report shapes)

| Value | Meaning |
|---|---|
| `"action_taken"` | Government's Action Taken Report on a prior committee report |
| `"demands_for_grants"` | Annual budget-scrutiny report |
| `"bill"` | Bill-examination report |
| `"subject"` | Own-initiative subject / policy report |
| `"other"` | Title empty or pattern not recognised |

### `presented_via` (manifest — committee report shapes)

| Value | Meaning |
|---|---|
| `"both_houses"` | Presented in both Lok Sabha and Rajya Sabha |
| `"ls_only"` | Presented in Lok Sabha only |
| `"rs_only"` | Presented in Rajya Sabha only |
| `"speaker_only"` | Presented to the Speaker but not yet laid in either house |
| `"none"` | No presentation date available |

### `source` (manifest)

| Value | Which crawler |
|---|---|
| `"elibrary.sansad.in"` | LS Q/A |
| `"rsdoc.nic.in"` | RS Q/A |
| `"sansad.in/api_ls/committee"` | LS committee reports |
| `"sansad.in/api_rs/committee"` | RS committee reports. Rajya Sabha committee reports keep this value. Since October 2026 they come from `integration.rajyasabha.digital`. |

### `kind` (answers.jsonl)

| Value | PDF type |
|---|---|
| `"qa_response"` | Q/A PDF |
| `"atr_response"` | Action Taken Report PDF |
| `"dfg_recommendation"` | Any other committee report (DFG, bill, subject) |

### `extractor` (answers.jsonl, atr_linkage.jsonl)

| Value | Module : version constant |
|---|---|
| `"answers_regex_v1"` | answers.py:EXTRACTOR_VERSION |
| `"atr_linkage_v1"` | atr_linkage.py:EXTRACTOR_VERSION |

### `primary_kind` (entities/people.jsonl)

| Value | Meaning |
|---|---|
| `"politician"` | Elected representative or party official |
| `"bureaucrat"` | Civil servant / IAS / IPS |
| `"expert_witness"` | External witness to a committee |
| `"unknown"` | Not yet classified |

---

## Joins

```
manifest.jsonl       key              ←→  answers.jsonl         key
manifest.jsonl       run_id           ←→  _runs.jsonl           run_id
manifest.jsonl       key              ←→  atr_linkage.jsonl     atr_key     (ATR side)
atr_linkage.jsonl    references_report_key  ←→  manifest.jsonl  key         (original report side)
manifest.jsonl       asker_entity_ids[]  ←→  entities/people.jsonl  entity_id
entities/people.jsonl entity_id       ←→  entities/mp_memberships.jsonl          entity_id
entities/people.jsonl entity_id       ←→  entities/committee_memberships.jsonl   entity_id
entities/people.jsonl entity_id       ←→  entities/ministerial_appointments.jsonl entity_id
entities/people.jsonl entity_id       ←→  entities/bureaucratic_postings.jsonl   entity_id
```

**ATR life-cycle chain** (the research-grade unit of analysis):

```
manifest (kind=committee_report, report_type=demands_for_grants | bill | subject)
  └─ answers (kind=dfg_recommendation)         ← committee's original recommendation
  └─ atr_linkage.references_report_key
       └─ manifest (kind=committee_report, report_type=action_taken)
            └─ answers (kind=atr_response)     ← government's response
```

**Corpus key conventions**:

| House | Record kind | Key pattern |
|---|---|---|
| Lok Sabha | Q/A | `LS\|{S\|U}\|{qno}\|{YYYY-MM-DD}` |
| Rajya Sabha | Q/A | `RS\|{S\|U}\|{qno}\|{YYYY-MM-DD}` |
| Lok Sabha | Committee report | `LS\|{committee_slug}\|{report_no}\|{lok_sabha_no}` |
| Rajya Sabha | Committee report | `RS\|{committee_slug}\|{report_no}` |

`pdf_path` values are relative to the corpus `out_dir`. To get an absolute path,
join with the directory that contains `manifest.jsonl`.

## `town_amenity_rows.jsonl` — DCHB town amenity (`kind = "dchb_town_amenity"`)

One TOWN from a District Census Handbook Town Release, written by
`commoner-probe dchb-town`. Schema: `dchb_town_amenity.schema.json`.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `DCHB\|{state}\|{district}\|{town}` — **the district is load-bearing** | dchb_town.py |
| `measure` | string | yes | `const: "count"`. The anti-conflation guard — see below | dchb_town.py |
| `public_library_govt` / `_private` | int\|null | yes | Counts of facilities | dchb_town.py |
| `public_library_total` | int | yes | govt + private — a legitimate sum, same facility | dchb_town.py |
| `reading_room_govt` / `_private` / `_total` | int\|null | no | A **separate facility**; never added to libraries | dchb_town.py |
| `*_status` | enum | no | `available` / `not_available`, from the source's A(1)/NA(2) | dchb_town.py |
| `state_code` / `district_code` / `town_code` | string\|null | cond | The join key back to the rural corpus | dchb_town.py |
| `source_filename` / `source_sha256` | string | yes | Which spreadsheet, and its hash | dchb_town.py |

**`measure` exists because the rural and urban values are differently typed.**
Village Amenities records `public_library` as an availability FLAG per village
(A=1/NA=2), so summing it counts *villages that have a library*. This is a COUNT
of libraries per town. Adding them yields the widely-cited and wrong "~75,000
public libraries" (70,817 + 4,580). The schema pins `measure` to a `const`, so a
flag cannot be written into this file and a consumer combining the two must
override an explicit field.

**A town code is not unique within a state.** Greater Mumbai is one municipal
corporation split across Mumbai and Mumbai Suburban, both carrying town code
`802794`. The district is therefore part of the key; without it the two collapse
and 9.36 million people vanish from the corpus. `ingest()` additionally refuses
to persist fewer rows than it parsed.

## `manifest.jsonl` — DCHB Town Release (`kind = "dchb_town_release"`)

One spreadsheet ingested. Schema: `manifest_dchb_town_release.schema.json`.
The file is **state-level** despite arriving attached to a per-district DCHB
record, so ~36 files cover India. Carries `state_code`, `sha256`, `towns` and
`districts`; the rows themselves live in `town_amenity_rows.jsonl`.

## `rera_project_rows.jsonl` — RERA project row (`kind = "rera_project_row"`)

One project from a state RERA (Real Estate Regulatory Authority) portal
listing. Schema: `rera_project_row.schema.json`. The shared core is thin; every
column the portal publishes also sits in `fields`, keyed by the portal's own
header string, so state-specific columns stay state-specific.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `RERA\|{state}\|{id}`, where `{id}` is the identifier the portal assigns first. For Karnataka that is the acknowledgement number, which doesn't change when a registration number is issued. For Haryana it is the registration certificate number, because `Project ID` is `NA` for 37 Gurugram projects. For Tamil Nadu it is the registration number | rera adapters |
| `kind` / `record_type` | string | yes | `const: "rera_project_row"` | rera adapters |
| `source` | string | yes | The portal ID, for example `rera-karnataka` | rera adapters |
| `state` | string | yes | ISO 3166-2:IN code, for example `IN-KA` | rera adapters |
| `registration_no` | string\|null | yes | Null for a project that has an acknowledgement number and no registration (Karnataka: empty for 288 of 4,460 Bengaluru Urban rows) | rera adapters |
| `promoter` / `project_name` / `district` | string\|null | yes | As the portal prints them. Karnataka has one Bengaluru Urban row with an empty project name | rera adapters |
| `approved_on` | date\|null | no | ISO date. Karnataka prints `dd/mm/yyyy`. For Haryana it is the `DATED` date in the certificate number, null when the cell has none. For Tamil Nadu it is the `dated` date beside the registration number | rera adapters |
| `registration_valid_until` | date\|null | no | ISO date the registration runs to. Haryana's `Registration Up-to` column prints `dd/mm/yyyy`, and the placeholder `01/01/1970` becomes null | rera adapters |
| `lapsed` | boolean\|null | no | True when the portal flags the project as lapsed. Haryana prints `Lapsed Project` beside the certificate number. Absent for Karnataka | rera adapters |
| `cmda_permission_no` | string\|null | no | Tamil Nadu: the CMDA planning-permission number (`OL-PP/...`) that the free-text Approval Details cites, or the CMDA letter number (`CMDA/PP/...`) when it gives no planning-permission number. Null when the text has neither (such as an older `C/27/2025` number, or a project outside Chennai) | rera adapters |
| `gcc_permission_no` | string\|null | no | Tamil Nadu: the Greater Chennai Corporation building-permission number (`CEBA/...`) in Approval Details, read only after the text names the Corporation | rera adapters |
| `latitude` / `longitude` | number\|null | no | Tamil Nadu: decimal degrees from `Other Details`. Promoters type these, and most are not decimal degrees, so both are null unless both are decimal degrees with at least three decimal places inside Tamil Nadu's bounding box and differ from each other. The text stays in `fields` | rera adapters |
| `proposed_completion_date_at_registration` | date\|null | no | ISO date. Karnataka prints `dd-mm-yyyy` here | rera adapters |
| `proposed_completion_date_current` | date\|null | no | ISO date. Karnataka prints `dd/mm/yyyy` | rera adapters |
| `covid_extension_start` / `_end` | date\|null | no | The COVID-19 extension range. Karnataka lists 47 Bengaluru Urban rows with a start and no end, so `_end` is null while `_start` is set | rera adapters |
| `section6_extension_start` / `_end` | date\|null | no | The Section 6 extension range | rera adapters |
| `further_extension_start` / `_end` | date\|null | no | The further extension range | rera adapters |
| `fields` | object | no | Every other column, header string to cell text | rera adapters |
| `listing_url` | string | yes | The listing page the row came from | rera adapters |
| `source_sha256` | string | yes | Hash of the stored listing response | rera adapters |
| `extracted_at` | string | yes | When the row was parsed | rera adapters |

**The probe records the dates the portal publishes and never computes delay.**
The gap between the original and the current proposed completion date is
interpretation, and belongs downstream. `additionalProperties` stays true so
later states can add their own typed fields.

## `manifest.jsonl` — RERA listing capture (`kind = "rera_listing"`)

One request to a state RERA portal listing. Schema:
`manifest_rera_listing.schema.json`. The rows parsed from the response live in
`rera_project_rows.jsonl`.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `RERA\|{state}\|{request}` | rera adapters |
| `kind` | string | yes | `const: "rera_listing"` | rera adapters |
| `record_type` / `source` | string | no | As in the row schema | rera adapters |
| `state` | string | yes | ISO 3166-2:IN code | rera adapters |
| `url` / `method` | string | yes | The request URL and HTTP method | rera adapters |
| `form` | object | yes | The form values sent | rera adapters |
| `http_status` | integer\|null | yes | Null when no response arrived | rera adapters |
| `path` | string\|null | yes | The stored response, null on `error` | rera adapters |
| `sha256` / `bytes` | string\|null, integer\|null | yes | Hash and size of the stored response | rera adapters |
| `row_count` | integer\|null | yes | Data rows in the response | rera adapters |
| `fetched_at` | string | yes | When the request ran | rera adapters |
| `status` | string | yes | `downloaded` \| `error` | rera adapters |
| `error` | string\|null | yes | Why a request failed, else null | rera adapters |

## `manifest.jsonl` — Datamart file (`kind = "datamart_file"`)

One file fetched from the Environment and Climate Change Canada Datamart file
API by `datamart_file_api.fetch_file`. Schema: `manifest_datamart_file.schema.json`.
A record exists only for a file that was downloaded. A rerun for a `path` whose
earlier file still exists and matches its `sha256` makes no request and appends
no record; it returns the earlier record. `--refresh` (`refresh=True`) fetches
again and appends a new record.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `const: "datamart_file"` | datamart_file_api.py |
| `source_family` | string | yes | `const: "datamart"` | datamart_file_api.py |
| `source_url` | string | yes | The `/api/file?path=...` URL that was requested | datamart_file_api.py |
| `path` | string | yes | The Datamart path, no leading slash | datamart_file_api.py |
| `dest` | string | yes | `{out}/run-<UTC time>/{path}`, each segment made filename-safe; each fetch has its own run directory | datamart_file_api.py |
| `fetched_at` | string | yes | UTC time the file arrived | datamart_file_api.py |
| `sha256` | string | yes | SHA-256 of the file | datamart_file_api.py |
| `bytes` | integer | yes | Size of the file in bytes | datamart_file_api.py |
| `status` | string | yes | `const: "downloaded"` | datamart_file_api.py |

## `manifest.jsonl` — ArcGIS query page (`kind = "arcgis_query_page"`)

One page of an ArcGIS REST layer query, written by
`arcgis_rest_query.query_layer`. Schema: `manifest_arcgis_query.schema.json`.
A query that needs three pages writes three records. A record exists only for
a page that parsed without an error object.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `const: "arcgis_query_page"` | arcgis_rest_query.py |
| `source_family` | string | yes | `const: "arcgis"` | arcgis_rest_query.py |
| `source_url` | string | yes | The full `.../query?...` URL of this page | arcgis_rest_query.py |
| `layer_url` | string | yes | The layer URL as given, without `/query` | arcgis_rest_query.py |
| `page` | integer | yes | Page number, from 1 | arcgis_rest_query.py |
| `result_offset` | integer | yes | The `resultOffset` sent for this page | arcgis_rest_query.py |
| `feature_count` | integer | yes | Features in this page | arcgis_rest_query.py |
| `dest` | string | yes | `{out}/run-<UTC time>/page-NNNN.geojson`; each run has its own directory | arcgis_rest_query.py |
| `fetched_at` | string | yes | UTC time the page arrived | arcgis_rest_query.py |
| `sha256` | string | yes | SHA-256 of the page file | arcgis_rest_query.py |
| `bytes` | integer | yes | Size of the page file in bytes | arcgis_rest_query.py |
| `status` | string | yes | `const: "downloaded"` | arcgis_rest_query.py |

## `manifest.jsonl` — SEC EDGAR submissions (`kind = "sec_edgar_submissions"`)

The submissions JSON for one company, written by
`sec_edgar_submissions.fetch_submissions`. Schema:
`manifest_sec_submissions.schema.json`. Each run stores its own file, so a rerun
adds a record and never changes an earlier one. A record exists only for a body
that was fully received, parsed and stored.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `const: "sec_edgar_submissions"` | sec_edgar_submissions.py |
| `source_family` | string | yes | `const: "sec_edgar"` | sec_edgar_submissions.py |
| `source_url` | string | yes | The `data.sec.gov/submissions/CIK##########.json` URL | sec_edgar_submissions.py |
| `cik` | string | yes | CIK zero-padded to 10 digits | sec_edgar_submissions.py |
| `entity_name` | string | yes | The `name` field of the body | sec_edgar_submissions.py |
| `dest` | string | yes | `{out}/run-<UTC time>/CIK##########.json` | sec_edgar_submissions.py |
| `fetched_at` | string | yes | UTC time the body arrived | sec_edgar_submissions.py |
| `sha256` | string | yes | SHA-256 of the stored file | sec_edgar_submissions.py |
| `bytes` | integer | yes | Size of the stored file in bytes | sec_edgar_submissions.py |
| `status` | string | yes | `const: "downloaded"` | sec_edgar_submissions.py |

## `manifest.jsonl` — GitHub mirror file (`kind = "github_mirror_file"`)

One file fetched from a public GitHub repository by `github_mirror.fetch`. Schema:
`manifest_github_mirror_file.schema.json`. The ref is resolved to a commit SHA
before any download, and every file comes from that commit. A path the commit
does not hold gets a `missing` record; it is never skipped.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `GITHUB\|{owner/repo}\|{commit_sha}\|{path}` | github_mirror.py |
| `kind` | string | yes | `const: "github_mirror_file"` | github_mirror.py |
| `record_type` | string | yes | `const: "github_mirror_file"` | github_mirror.py |
| `source_family` | string | yes | `const: "github_mirror"` | github_mirror.py |
| `repo` | string | yes | `owner/repo` of the mirror | github_mirror.py |
| `ref` | string | yes | The ref the caller asked for, such as a branch name | github_mirror.py |
| `commit_sha` | string | yes | The 40-character commit SHA `ref` resolved to. Every file comes from this commit | github_mirror.py |
| `path` | string | yes | Path of the file inside the repository | github_mirror.py |
| `url` | string | yes | raw.githubusercontent.com URL pinned to `commit_sha` | github_mirror.py |
| `dest` | string | yes | `github/{owner}/{repo}/{commit_sha}/{path}`, relative to the output directory | github_mirror.py |
| `secondary` | boolean | yes | `const: true`. A mirror is a secondary source | github_mirror.py |
| `upstream_source` | string | yes | The source the mirror says it copies, as the caller states it | github_mirror.py |
| `license` | string\|null | no | The licence the caller states for the upstream data | github_mirror.py |
| `status` | string | yes | `downloaded`, `missing` (HTTP 404), `lfs_pointer` (Git LFS pointer, not written), or `error` | github_mirror.py |
| `fetched_at` | string | yes | UTC time of the attempt | github_mirror.py |
| `sha256` | string\|null | no | SHA-256 of the stored file; null unless `downloaded` | github_mirror.py |
| `bytes` | integer\|null | no | Size of the stored file; null unless `downloaded` | github_mirror.py |
| `http_status` | integer\|null | no | HTTP status of the file request | github_mirror.py |
| `error` | string\|null | no | Exception text when `status` is `error` | github_mirror.py |

## `manifest.jsonl` — portal page (`kind = "portal_page"`)

One public web page, HTML or JSON, written by `portal_page.fetch_page`. Schema:
`manifest_portal_page.schema.json`. The body is stored as received and is not
parsed. Each run stores its own file, so a rerun adds a record and never changes
an earlier one. A record exists only for a body that was fully received, checked
and stored.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `kind` | string | yes | `const: "portal_page"` | portal_page.py |
| `source_family` | string | yes | `const: "portal_page"` | portal_page.py |
| `source_url` | string | yes | The URL requested | portal_page.py |
| `expect` | string | yes | `html` or `json`, as the caller declared | portal_page.py |
| `content_type` | string | yes | The `Content-Type` header, or an empty string when absent | portal_page.py |
| `dest` | string | yes | `{out}/run-<UTC time>/page.html` or `page.json` | portal_page.py |
| `fetched_at` | string | yes | UTC time the body arrived | portal_page.py |
| `sha256` | string | yes | SHA-256 of the stored file | portal_page.py |
| `bytes` | integer | yes | Size of the stored file in bytes | portal_page.py |
| `status` | string | yes | `const: "downloaded"` | portal_page.py |

## `manifest.jsonl` — CKAN resource (`kind = "ckan_resource"`)

One file listed on a CKAN open-data portal dataset, written by the CKAN
adapter. Schema: `manifest_ckan_resource.schema.json`. The first live-verified
portal is data.opencity.in, a mirror: the publisher of a file is the dataset's
`organization`, not the portal.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `CKAN\|{host}\|{dataset}\|{resource_id}` | ckan_resource_api.py |
| `kind` | string | yes | `const: "ckan_resource"` | ckan_resource_api.py |
| `record_type` | string | yes | `const: "ckan_resource"` | ckan_resource_api.py |
| `source_family` | string | yes | `const: "ckan"` | ckan_resource_api.py |
| `portal` | string | yes | Scheme and host of the portal, no path | ckan_resource_api.py |
| `dataset` | string | yes | The dataset slug | ckan_resource_api.py |
| `dataset_title` | string | yes | The dataset's title as the portal prints it | ckan_resource_api.py |
| `organization` | string\|null | no | The publishing body, for example `Greater Bengaluru Authority (GBA)`. Cite this, not the portal | ckan_resource_api.py |
| `license` | string\|null | no | The dataset's licence title as the portal prints it | ckan_resource_api.py |
| `dataset_url` | string | no | The dataset's page on the portal | ckan_resource_api.py |
| `resource_id` | string | yes | CKAN's resource UUID, stable across pulls | ckan_resource_api.py |
| `resource_name` | string\|null | no | The resource's name as the portal prints it | ckan_resource_api.py |
| `format` | string | yes | Upper-cased CKAN format, such as `PDF` or `XLSX`. Empty when the portal gives none | ckan_resource_api.py |
| `resource_last_modified` | string\|null | no | CKAN `last_modified`, else `created`, as the portal prints it (no timezone) | ckan_resource_api.py |
| `filename` | string | yes | Safe local name: the resource name plus the extension from the URL, else from `format` | ckan_resource_api.py |
| `dest` | string | yes | `{out}/{host}/{dataset}/{filename}` | ckan_resource_api.py |
| `url` | string | yes | The resource's download URL | ckan_resource_api.py |
| `status` | string | yes | `pending` \| `dry_run` \| `downloaded` \| `skipped_exists` \| `error` | ckan_resource_api.py |
| `media_type` | string | yes | From the extension; `application/octet-stream` when unknown | ckan_resource_api.py |
| `fetched_at` | string | yes | When the record was written | ckan_resource_api.py |
| `probed_at` | string | yes | When the record was written | ckan_resource_api.py |
| `sha256` | string | cond | SHA-256 of the file, present once it is on disk | ckan_resource_api.py |
| `bytes` | integer | cond | Size of the file in bytes, present once it is on disk | ckan_resource_api.py |
| `text_layer` | boolean\|null | cond | For a PDF: whether it carries a text layer. Null is unknown, not false | ckan_resource_api.py |
| `http_status` | integer | cond | The HTTP status of a failed request | ckan_resource_api.py |
| `error` | string | cond | Why a request failed | ckan_resource_api.py |

**`text_layer` is the only extractability signal the probe supplies.** Reading
a figure from a file stays downstream.

## `manifest.jsonl` — municipal budget document (`kind = "municipal_budget_document"`)

One budget document that a city publisher lists on its finance pages, written by
`commoner-probe municipal-budget`. Schema: `manifest_municipal_budget.schema.json`.
The publishers are the Government of NCT of Delhi Finance Department and the
Municipal Corporation of Delhi. A page that
can't be fetched becomes one `error` record that names the page.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `MUNICIPAL_BUDGET\|{portal_code}\|{fiscal_year or unknown}\|{slug}`. The slug ends in the URL's file name or ID, so two anchors with one label get two keys | municipal_budget_index.py |
| `kind` | string | yes | `const: "municipal_budget_document"` | municipal_budget_index.py |
| `record_type` | string | yes | `const: "municipal_budget_document"` | municipal_budget_index.py |
| `source_family` | string | yes | `const: "municipal-budget"` | municipal_budget_index.py |
| `portal_code` | string | yes | The registry code, for example `gnctd-budget-speech` | municipal_budget_index.py |
| `city` | string | yes | The city, lower-case, for example `delhi` | municipal_budget_index.py |
| `body` | string | yes | The publishing body, for example `Municipal Corporation of Delhi`. Cite this | municipal_budget_index.py |
| `publisher` | string | yes | The host that serves the file | municipal_budget_index.py |
| `document_type` | string | yes | `budget_book` \| `balance_sheet` \| `budget_at_a_glance` \| `receipts_budget` \| `budget_speech` \| `gender_budget` \| `detailed_demands_for_grants` \| `mcd_budget` (`budget_book` and `balance_sheet` belong to the parked Ahmedabad portals; no registry portal emits them) | municipal_budget_index.py |
| `title` | string | yes | The anchor or table label as the page prints it. On an `error` record, a note that names the page that failed | municipal_budget_index.py |
| `fiscal_year` | string\|null | yes | `YYYY-YY`, read from the title, else from the file URL. Null when neither names one | municipal_budget_index.py |
| `url` | string | yes | The document's URL. On an `error` record for a failed page, the page's URL | municipal_budget_index.py |
| `source_page` | string\|null | no | The page or API response that listed the document | municipal_budget_index.py |
| `filename` | string | yes | `{portal_code}_{fiscal_year or unknown}_{slug}.pdf` | municipal_budget_index.py |
| `dest` | string | yes | `{out}/{portal_code}/{filename}` | municipal_budget_index.py |
| `status` | string | yes | `pending` \| `dry_run` \| `downloaded` \| `skipped_exists` \| `error` | municipal_budget_index.py |
| `media_type` | string | yes | `application/pdf`, or the `Content-Type` the server sent | municipal_budget_index.py |
| `fetched_at` | string | yes | When the record was written | municipal_budget_index.py |
| `probed_at` | string | yes | When the record was written | municipal_budget_index.py |
| `sha256` | string | cond | SHA-256 of the file, present once it is on disk | municipal_budget_index.py |
| `bytes` | integer | cond | Size of the file in bytes, present once it is on disk | municipal_budget_index.py |
| `text_layer` | boolean\|null | cond | Whether the PDF carries a text layer. Null is unknown, not false | municipal_budget_index.py |
| `http_status` | integer | cond | The HTTP status of the download | municipal_budget_index.py |
| `error` | string | cond | Why a page or download failed. `body isn't a PDF` means the server answered an HTML page for a PDF link | municipal_budget_index.py |

**`text_layer` is the only extractability signal the probe supplies.** Reading
a figure from a file stays downstream.

## `manifest.jsonl` — NADA study (`kind = "nada_study"`)

One record per study acquired from a NADA (National Data Archive) instance,
written by `commoner-probe nada`. Schema: `manifest_nada_study.schema.json`.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `NADA\|{host}\|{idno}` | nada.py |
| `idno` | string | yes | The DDI id. **Study routes key on this, not `catalog_id`** — a numeric id returns HTTP 400 `IDNO-NOT-FOUND` | nada.py |
| `catalog_id` | string | yes | Numeric id, used only to build the HTML page URLs | nada.py |
| `collection` | string\|null | no | NADA `repositoryid`, e.g. `ASI`, `PLFS` | nada.py |
| `metadata_path` / `metadata_sha256` | string | yes | The stored DDI payload, which holds the methodology prose | nada.py |
| `sampling_procedure_chars` | integer | yes | Length of `study_desc.method.data_collection.sampling_procedure`. A presence signal only; 0 means the written sample design is absent | nada.py |
| `resources_status` | string | yes | `ok` \| `unavailable` — see below | nada.py |
| `resources_found` | integer | yes | Documents listed. **Meaningful only when `resources_status` is `ok`** | nada.py |
| `variables_count` / `data_files_count` | integer\|null | no | Listing sizes; the data itself is not acquired | nada.py |
| `checked_at` | string | yes | When the adapter looked | nada.py |
| `fetched_at` | string\|null | no | When bytes were retrieved | nada.py |

**`resources_status` exists because a failed page and an empty page are
different facts.** The related-materials page 5xxs for some studies (study 40 on
microdata.gov.in, while 1, 2 and 150 answered 200). Reporting that as
`resources_found: 0` would assert the study has no documents when the check
merely failed.

**Volatile source counters are deliberately not recorded.** NADA publishes
`total_views` and `total_downloads`; they change on every re-fetch and would
make every corpus diff noisy without telling a consumer anything about the
artefact.

## `manifest.jsonl` — NADA study document (`kind = "nada_resource"`)

One record per document attached to a study — questionnaire, report, technical
document. Schema: `manifest_nada_resource.schema.json`.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `NADA\|{host}\|{idno}\|{resource_id}` | nada.py |
| `idno` | string | yes | Join key back to the study row | nada.py |
| `resource_type` | string | yes | Read from the page's `<legend>`. **An open set, not an enum** | nada.py |
| `filename` | string | yes | From `data-filename` / `Content-Disposition`, **never from `content_type`** | nada.py |
| `fetch_status` | string | yes | `downloaded` \| `skipped_exists` \| `listed` \| `failed` | nada.py |
| `content_type` | string\|null | no | As served — NADA sends `application/octet-stream` for PDFs | nada.py |
| `path` / `sha256` / `bytes` | | cond | Present once downloaded | nada.py |
| `text_path` / `text_chars` / `text_status` / `ocr_used` | | cond | Written by `--extract-text` only | nada.py |
| `checked_at` | string | yes | Always set | nada.py |
| `fetched_at` | string\|null | no | **Set ONLY when bytes were retrieved** | nada.py |

**`resource_type` is an open string on purpose.** The legend vocabulary varies
per study — study 1 shows Questionnaires / Reports / Technical documents, study
150 shows Reports / Technical documents / Other Materials. An enum would reject
the next legend nobody has seen yet, on a corpus that validated yesterday.

**`checked_at` vs `fetched_at`.** Nine other adapters in this package write
`fetched_at` on `skipped_exists` rows, where it means "when we looked" rather
than "when we fetched" (open provenance debt in `TODO.md`). This adapter keeps
them separate: `fetched_at` is null unless bytes moved.

**`text_status` distinguishes empty from failed.** `textparse.extract_pdf_text`
returns `""` both for "this PDF holds no text" and for "every extractor failed",
so a bare `text_chars: 0` would read like success. `extracted` and
`ocr_recovered` mean text was obtained; `empty` means the chain returned nothing
and OCR was not attempted; `failed` means OCR was attempted and also returned
nothing. Which extractor *inside* `extract_pdf_text` succeeded is not recorded —
it returns a bare string, so the fact is not observable.

**Microdata files are not acquired.** They are login-gated; this adapter holds
no credentials and implements no login.

## `manifest.jsonl` — ORGI Census resource (`kind = "orgi_census_resource"`)

One record per acquired Census catalogue resource, written by
`commoner-probe census`. Schema: `manifest_orgi_census.schema.json`.

| Field | Type | Required | Notes | Provenance |
|---|---|---|---|---|
| `key` | string | yes | `ORGI\|{surface}\|{resource_id}` | census.py |
| `source_name` | string | yes | `pca` \| `village-amenities` \| `town-amenities` \| `town-directory` | census.py |
| `resource_id` | string | yes | OGD `index_name`, stable across pulls | census.py |
| `census_year` | string\|null | no | Parsed from the title as a token; **null means unparsed, never 2011** | census.py |
| `level` | string | yes | `state` or `district` — what the RESOURCE covers, not its row granularity | census.py |
| `state_name` / `district_name` | string\|null | no | **Census 2011 areas** — districts created since do not appear | census.py |
| `url` | string | yes | **Key-free.** A value containing `api-key` is a credential leak | census.py |
| `dest` / `rows` / `sha256` | | cond | Present once downloaded | census.py |
| `status` | string | yes | `pending` \| `dry_run` \| `downloaded` | census.py |

**The library fields are differently typed and must never be summed.**
`village-amenities` records `public_library` as an availability flag per
settlement (A=1/NA=2), with a distance-range code for the nearest facility when
absent. The urban COUNT — ORGI's Statement V, which itself fuses the separately
defined 9.11 Public Library and 9.12 Public Reading Room — is **not on the OGD
API** and must come from the DCHB Part A PDFs. Adding a rural flag to an urban
count is what produces the widely-cited and wrong "~75,000 libraries"
(70,817 + 4,580).
