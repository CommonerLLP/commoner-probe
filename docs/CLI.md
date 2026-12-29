# Command reference

Every subcommand, its flags, and a worked example.
`commoner-probe <command> --help` says the same thing at the terminal.

## All commands

### `commoner-probe sansad` — parliamentary questions

```bash
commoner-probe sansad \
  --topic topic.json \
  --out data/climate \
  --house both \
  --from-date 2019-01-01 \
  --to-date 2026-01-01
```

| Flag | Default | What it does |
|---|---|---|
| `--topic` | required* | Path to topic profile JSON (*unless `--member`, `--entity-id`, `--mp-code`, or `--all`) |
| `--member` | — | Per-member retrieval by name prefix (identity-UNSAFE where names collide — prefer `--mp-code`) |
| `--mp-code N` | — | Identity-safe per-member retrieval by stable member code; requires explicit `--house ls` or `--house rs` |
| `--all` | off | Full-corpus enumeration: every question, no topic/member filter |
| `--out` | required | Output corpus directory |
| `--house` | `both` | `ls`, `rs`, or `both` |
| `--from-date` | — | Earliest question date (YYYY-MM-DD) |
| `--to-date` | — | Latest question date |
| `--qtype` | `both` | `starred`, `unstarred`, or `both` |
| `--sessions` | `1-267` | Rajya Sabha session range (must be explicit with `--all`) |
| `--no-download` | off | Skip PDF downloads; metadata only |
| `--with-entities` | off | Resolve asker names to stable entity IDs |
| `--max-records N` | — | Stop after N new records per house (smoke-test) |
| `--max-buckets N` | — | Only run the first N search/ministry combos |
| `--reset` | off | Wipe existing manifest and start fresh |
| `--reset-window ID` | — | Force re-crawl of one enumeration window (repeatable) |

**Member-ID retrieval** (`--mp-code`) is the identity-safe per-member mode.
Name-prefix retrieval (`--member`) mis-attributes wherever names collide
across members or terms (a real incident: a name-prefix pull returned an
earlier, different RS MP's 2012 records under a current member's assumed
on-file name). LS and RS member codes are separate numbering spaces, so
`--mp-code` refuses `--house both`. RS retrieval pins the code in the API
whereclause and drops any row echoing a different `mp_code`; LS retrieval
resolves the code against the sansad.in roster, then exact-name-joins the
portal question list scoped to the member's `lastLoksabha` (the LS question
list carries names, not codes — the roster resolution warns when another
roster entry shares the resolved name, and only the member's last Lok Sabha
is covered).

```bash
commoner-probe sansad --mp-code 2372 --house rs --sessions 260-267 --out data/sanjay-singh
```

**Full-corpus enumeration** (`--all`) pages through every question — LS in
calendar-month windows over `--from-date`/`--to-date`, RS one window per
session in `--sessions`. Window state goes to `_windows.jsonl`: a window whose
run recorded errors is marked `"status": "suspect"` and re-crawled on the next
run; only complete, non-suspect windows are skipped on resume.

```bash
commoner-probe sansad --all \
  --out data/sansad-full \
  --house both \
  --from-date 2024-07-01 --to-date 2024-07-31 \
  --sessions 264-265 \
  --no-download
```

**Lok Sabha by term and session** (`--loksabha`) takes a second route for the
same records: the LS portal's own question list, one session at a time, instead
of DSpace calendar months. Prefer it whenever the session numbers are known.
Measured 2026-08-14 on lkNo 18 session 8, 4,500 records both ways:

| | DSpace (`--from-date`/`--to-date`) | portal list (`--loksabha`) |
|---|---|---|
| requests | ~18 per calendar month | **5 for the session** |
| `pdf_url` on the record | none — every download resolves item → bundle → bitstream | **present on every row** |

Neither carries question or answer text; both leave it in the PDF. Session
numbers here are **LS-relative** (`8` for Monsoon 2026, not the continuous
`271`), so window ids carry the term: `ls:18:8`. `--loksabha` requires
`--house ls` and an explicit `--sessions`.

```bash
commoner-probe sansad --all \
  --out data/ls-18 \
  --house ls \
  --loksabha 18 --sessions 1-8 \
  --no-download
```

**The DSpace path lags.** Measured 2026-08-14 over an identical span, the portal returned
34,724 LS records and DSpace 29,970 — with **zero** records DSpace had and the portal did
not. The 4,754 difference is almost entirely one whole recent session: eLibrary had not yet
indexed it, and its newest record anywhere was four months old. Use the portal path for
anything recent, and never use DSpace as a completeness check on the current session. DSpace
remains the right tool when session numbers are unknown, it is the only source for
`sansad tabled`, and it alone carries `uuid`/`handle`/`uri`.

### `commoner-probe sansad sessions` — which sessions exist

A read-only lookup. No `--out`, no manifest, no run log.

One term:

```bash
commoner-probe sansad sessions --house ls --loksabha 17
```

Every Lok Sabha term, then the continuous Rajya Sabha catalogue as JSON:

```bash
commoner-probe sansad sessions --house ls
commoner-probe sansad sessions --house rs --json
```

The two Houses number sessions differently and the command normalises them: `--loksabha`
selects a Lok Sabha term and is **rejected** for the Rajya Sabha, which is permanent and
numbers continuously. `--json` emits one schema for both.

Live as of 2026-08-14: the Lok Sabha catalogue knows terms **13 to 18** (1999-2026); the
Rajya Sabha catalogue holds **271 sessions**, session 1 (1952) to 271 (2026). A Lok Sabha
budget session is usually **split** into two periods so committees can examine the Demands
for Grants in the recess, so `periods` is a list — reading `[0]` loses half the session.

**A listed session is not a promise that questions exist for it.** RS session 264 appears in
the catalogue with sitting dates and returns zero questions from rsdoc. This answers *when
the House sat*, never *what can be fetched*.

### `commoner-probe sansad tabled` — tabled papers / title search

The Parliament Digital Library holds more than Q&A — Papers Laid on the
Table, reports, and reviews have no question number and never match the
Q&A category facet. The `tabled` mode searches the eLibrary by title
(or full text) with no category filter and downloads every PDF bitstream
of each matching item with per-bitstream provenance (sha256, bytes,
source URL).

```bash
commoner-probe sansad tabled \
  --query '"Delhi Public Library"' \
  --title-filter 'review|annual report|account' \
  --max-records 20 \
  --out data/tabled-dpl
```

Solr ORs bare terms — `--query 'library review'` matches every title
containing *either* word, which can be tens of thousands of items with
multi-MB scans each. Quote phrases, and use `--title-filter` /
`--max-records` / `--max-pages` to keep runs bounded.

| Flag | Default | What it does |
|---|---|---|
| `--query` | required | Title search query (Solr syntax) |
| `--out` | required | Output corpus directory |
| `--title-filter` | — | Keep only titles matching this regex (case-insensitive) |
| `--full-text` | off | Search full text instead of titles only |
| `--size` | `100` | Results per search page |
| `--max-pages N` | — | Stop after N search pages (smoke-test) |
| `--max-records N` | — | Stop after N new records (smoke-test) |
| `--no-download` | off | Record metadata without downloading bitstreams |

Records land in `manifest.jsonl` as `kind: "tabled_paper"`; PDFs under
`pdfs/tabled/`. Note `elibrary.sansad.in` has been observed to fail DNS
resolution from some non-India network paths (a DNS-level geo-fence);
when that happens the command fails with an explicit geo-fence message
pointing at India-egress, rather than a bare traceback.

### `commoner-probe questions-list` — pre-admission question lists + Bulletins

```bash
commoner-probe questions-list \
  --out data/questions-list-2026-monsoon \
  --house both \
  --from-date 2026-07-20 \
  --to-date 2026-07-24 \
  --sessions 8,271
```

Writes `manifest.jsonl` document records for daily List of Questions and
Bulletin PDFs exposed by the Sansad item-wise business APIs. Downloaded PDFs
go under `pdfs/questions-list/`; parsed question rows go to
`questions_list.jsonl` when the PDF text layout exposes block boundaries.

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--house` | `both` | `ls`, `rs`, or `both` |
| `--from-date` | required | Earliest sitting date (YYYY-MM-DD) |
| `--to-date` | required | Latest sitting date (YYYY-MM-DD) |
| `--loksabhas` | `18` | Lok Sabha numbers for LS session-date enumeration |
| `--sessions` | all | Session numbers. LS and RS use different numbering; for 2026-07-20, live check found LS `8` and RS `271`. |
| `--no-download` | off | Record PDF URLs only |
| `--max-records N` | — | Stop after N new document records |
| `--dry-run` | off | Enumerate scoped dates without API document calls |
| `--reset` | off | Wipe existing manifest/question rows and start fresh |

Live-smoke example:

```bash
commoner-probe questions-list \
  --out /tmp/questions-list-smoke \
  --house ls \
  --from-date 2026-07-20 \
  --to-date 2026-07-20 \
  --sessions 8 \
  --max-records 1
```

### `commoner-probe committees` — standing committee reports

```bash
commoner-probe committees \
  --topic topic.json \
  --out data/committees \
  --house both \
  --committees finance,education
```

| Flag | Default | What it does |
|---|---|---|
| `--committees` | all | Comma-separated committee slugs. RS aliases for multi-mandate committees: `culture` → `transport`, `environment` → `science` |
| `--lok-sabha-no` | `18` | LS number for LS reports |
| `--from-date` / `--to-date` | — | Date range filter |
| `--no-download` | off | Skip PDF downloads |

**Available LS committees** (16 DRSCs):
`agriculture`, `chemicals`, `coal`, `communications`, `consumer_affairs`,
`defence`, `energy`, `external_affairs`, `finance`, `housing`, `labour`,
`petroleum`, `railways`, `rural_development`, `social_justice`, `water_resources`

**Available RS committees** (8 DRSCs):
`commerce`, `education`, `health`, `home_affairs`, `industry`, `personnel`,
`science`, `transport`

### `commoner-probe extract-answers` — PDF text extraction

```bash
commoner-probe extract-answers --out data/climate
commoner-probe extract-answers --out data/climate --refresh
```

Reads `manifest.jsonl` and downloaded PDFs; writes `answers.jsonl` with:

- `qa_response` — (question_text, answer_text) pairs from Q/A PDFs
- `atr_response` — (recommendation_no, recommendation_text, response_text) triples from ATR PDFs
- `dfg_recommendation` — numbered observation paragraphs from DFG/Bill/Subject PDFs

Q/A records whose question asks for vacancy disclosures additionally emit
typed rows to `vacancy_rows.jsonl` (`ministry / org_unit / service / group /
category / sanctioned / in_position / vacant / date_of_data`), tagged with the
table `layout` that produced them (`in_answer_summary`, `annexure_cadre_matrix`).
A vacancy question answered without a sanctioned/vacant table emits a single
marker record — `layout: "evasive"` for boilerplate/aggregate-only refusals
(the refusal is itself data), `layout: "unknown"` for a genuine parse miss.

**Outsourcing/consultancy signals (committee reports).** For ATR and
observations-bearing committee reports, the full report text is also
scanned for outsourcing signals, emitted to `outsourcing_rows.jsonl`:
`headcount` (a number adjacent to a workforce term — contractual staff,
consultants, outsourced, Young Professionals, daily wagers), `spend`
(a rupee amount on a consultancy/professional-services term's line,
normalised to INR with crore/lakh multipliers), `vacancy` (the
"X of Y posts ... vacant" prose pair), and `mention` (a term with no
number — the withholding is itself data). Every row carries the source
line as context and its line number for citation.

**NeVA (Gujarati) corpora.** When the corpus directory carries a
`questions.jsonl` (the state-assembly layout) instead of `manifest.jsonl`,
`extract-answers` runs the Gujarati NeVA extractor instead: the two-column
પ્રશ્ન|જવાબ layout is split by column geometry into `neva_qa_response`
records, and district→figures table rows land in `neva_district_rows.jsonl`
(district matched verbatim against the 33-district Gujarat gazetteer;
figures in print order; Gujarati numerals translated). A share of Gujarat
NeVA PDFs carries a broken embedded-font ToUnicode map that garbles the
Gujarati text layer; every record carries a `quality` verdict — `clean`
(portal metadata subject found verbatim), `repaired` (found after a
glyph-repair map derived by aligning the clean subject against its garbled
rendering), or `low` (unrecoverable text layer: the OCR backlog). The
corruption is sometimes many-to-one, so repair is only applied where it
can be proven against the reference line — never guessed.

Requires `pip install "commoner-probe[pdf]"` (or a `pdftotext` binary on PATH).

### `commoner-probe atr-linkage` — ATR → original report

```bash
commoner-probe atr-linkage --out data/committees
```

Writes `atr_linkage.jsonl` — each ATR linked back to the report it responds to.
Safe to re-run (idempotent overwrite).

### `commoner-probe state-assembly` — state legislature records

```bash
commoner-probe state-assembly \
  --portal gujarat \
  --state GJ \
  --out data/gujarat \
  --assemblies 15
```

`--portal`/`--state` probe a single NeVA portal. `--all` crawls every
registered assembly portal instead (one subdirectory per portal under
`--out`), and `--list-portals` prints the bundled `portal_code -> state_code
/ chamber / state_name` registry (31 assemblies + 6 Legislative Councils)
and exits.

```bash
commoner-probe state-assembly --list-portals
commoner-probe state-assembly --all --out data/state-assemblies --assemblies 15
```

### `commoner-probe state-assembly-probe` — NeVA coverage probe

NeVA's own status is ~28 of 36 Houses signed on with ~20 fully digital — so
portal *reachability* does not imply data *depth*. This is a lightweight,
per-portal presence check (not a crawl): it finds the latest assembly with
sessions, samples one sitting date's question/paper counts, and counts
members, without persisting any records.

```bash
commoner-probe state-assembly-probe --out data/neva-coverage.jsonl
commoner-probe state-assembly-probe --portals gujarat,bla --include-councils
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | stdout only | Also append one JSONL coverage record per portal to this file |
| `--portals` | all 31 assemblies | Comma-separated portal_codes to limit the probe to |
| `--include-councils` | off | Include the 6 Legislative Council portals |
| `--max-assembly` | `20` | Highest assembly number to scan per portal |

### `commoner-probe mca-csr` — MCA CSR company-spend exports

```bash
commoner-probe mca-csr \
  --out data/mca-csr \
  --years 2022-23,2023-24 \
  --type-captcha
```

Downloads CSV exports from the MCA CDM CSR data page and writes one
`manifest.jsonl` record per financial year. MCA asks for a captcha on every
export. With `--type-captcha` the command opens each image and waits for you to
type it, once per year. It never answers a captcha itself. You can also download
a CSV in a browser and save it in `--out` as `mca_csr_company_spend_<year>.csv`.
The next run records that file. Use `--dry-run` to print manifest
records without opening a network session.

### `commoner-probe mines-dmft` — Ministry of Mines / DMFT files

```bash
commoner-probe mines-dmft \
  --out data/mines-dmft \
  --sources mines-gov-in,odisha
```

Downloads raw Ministry of Mines static CSV snapshots and Odisha DMFT public
JSON/report surfaces. Use `--dry-run` to print manifest records without opening
network sessions.

### `commoner-probe rera` — state RERA project listings

```bash
commoner-probe rera --state KA --out data/rera
commoner-probe rera --state KA --district Kodagu --district Yadgir --out data/rera
commoner-probe rera --state KA --all-districts --out data/rera
commoner-probe rera --state KA --list-districts
commoner-probe rera --state HR --out data/rera
commoner-probe rera --state HR --authority gurugram --authority panchkula --out data/rera
commoner-probe rera --state TN --out data/rera
commoner-probe rera --state TN --kind layout --year 2025 --out data/rera
```

Downloads the project listing from a state Real Estate Regulatory Authority
(RERA) portal. Karnataka (`KA`), Haryana (`HR`), and Tamil Nadu (`TN`) are
registered. A state that isn't registered exits non-zero and lists the ones
that are.

Each run writes the stored response under `listings/IN-<state>/`, one
`rera_listing` record per request to `manifest.jsonl`, and one project per row
to `rera_project_rows.jsonl`. The probe records the dates the portal publishes. It
doesn't compute delay.

| Flag | Default | What it does |
|---|---|---|
| `--state` | required | State code, such as `KA` |
| `--out` | none | Output directory. Not needed with `--list-districts` or `--dry-run` |
| `--district` | `Bengaluru Urban` | District to fetch. Repeat for several. Case and repeated spaces don't matter |
| `--authority` | `gurugram` | `HR` only: `gurugram` or `panchkula` (every other Haryana district). Repeat for both. |
| `--kind` | `building` | `TN` only: `building` or `layout`. Repeat for both. The layout list is about 11 MB |
| `--year` | the portal's current year | `TN` only: a four-digit year the portal's form offers (2026, 2025, and 2024 on November 11, 2026) |
| `--all-districts` | off | Fetch every district in the portal's list. Reads the 6.5 MB form page first |
| `--list-districts` | off | Print the portal's district names and exit |
| `--sleep` | `5` | Seconds between requests. The minimum is `5` |
| `--dry-run` | off | Print the requests without a network session or output files |

`--district`, `--all-districts`, and `--list-districts` apply to `KA`,
`--authority` applies to `HR`, and `--kind` and `--year` apply to `TN`. Passing
one to another state exits non-zero.

Haryana publishes each authority's whole table in one 2.6 MB `GET` (1,086
Gurugram rows on November 11, 2026). Each row keeps every column in `fields`,
`lapsed` is `true` for a project the portal flags as lapsed, and the
quarterly-progress link is recorded in `fields` and never fetched.

Tamil Nadu publishes the current year's whole table in one `GET` (402 building
rows, 1.4 MB, and 3,945 layout rows, 11 MB, on November 11, 2026). An older
`--year` also posts the page's `_token` back in the same session, so it needs a
session that keeps cookies (`pip install commoner-probe[http]`). Each row keeps
every column in `fields`, with the CMDA and Greater Chennai Corporation permit
numbers and the coordinates typed when the text gives them. The adapter never
fetches a PDF or a path under `/uploads/`, because the portal's `robots.txt`
disallows both. It records those links in `fields` only.

Every Karnataka response carries about 6.5 MB of page chrome, and Bengaluru
Urban's is about 33 MB (4,460 rows on November 11, 2026). Rerunning replaces a
project's row by its acknowledgement number. A response without the project
table, or with a changed header, writes an error record and no rows, and the
command exits 1.

### `commoner-probe mospi` — MoSPI eSankhyiki statistics API

The eSankhyiki portal fronts MoSPI's statistical datasets (PLFS, AISHE,
UDISE, ASI, NAS, HCES registered; extensible) behind a REST API with one
route family per dataset. The client wraps indicator discovery, filter
discovery, paginated tidy-row pulls to CSV, and an exhaustive per-year
dump mode — every pull gets a provenance manifest row (endpoint, exact
params, row count, CSV sha256).

```bash
commoner-probe mospi --list-datasets
commoner-probe mospi --dataset UDISE --indicators
commoner-probe mospi --dataset UDISE --filters --param indicator_code=41
commoner-probe mospi --dataset UDISE --pull \
  --param indicator_code=41 --param year=2024-25 --param state_code=8 \
  --out data/mospi
commoner-probe mospi --dataset UDISE --dump-all \
  --param indicator_code=41 --out data/mospi
```

Filter codes are dataset-specific API codes (PLFS `state_code=99` is
All-India, AISHE uses `37`) — always read them from `--filters`, never
guess. Omitting `state_code` returns all states in one pull.

Two environment notes: `api.mospi.gov.in` is TCP-blocked from at least
some non-India network paths — run from an India-egress host or set
`HTTPS_PROXY=socks5h://...` to an India-region relay. The API's TLS
chain uses a government CA missing from Python's default `certifi`
bundle; point `REQUESTS_CA_BUNDLE` at a system bundle that carries it
(e.g. `/etc/ssl/cert.pem` on macOS).

### `commoner-probe nada` — survey documentation from a NADA catalogue

The eSankhyiki API (above) gives you aggregated numbers. This gives you the
survey itself: the NSS questionnaires, the written sample design, the technical
reports.

Those live in a NADA (National Data Archive) instance — World Bank software, so
one adapter reaches many catalogues. Pick one with `--base-url`:

| instance | holds |
|---|---|
| `https://microdata.gov.in/NADA` (default) | MoSPI — 187 studies |
| `https://censusindia.gov.in/nada` | ORGI — 40,254 studies |

```bash
commoner-probe nada --list-collections
commoner-probe nada --out data/nada --query NSS --max-studies 3 --dry-run
commoner-probe nada --out data/nada --query NSS --max-studies 3
commoner-probe nada --out data/nada --extract-text
```

Each study gives you:

- the DDI metadata, including the sample design in the statistician's own
  words, at `study_desc.method.data_collection.sampling_procedure`
- the questionnaire and report PDFs, with sha256
- the variable and data-file listings

`--extract-text` is a second pass over what is already on disk. It makes no
network calls. Add `--ocr` for documents whose text layer yields nothing.

> **`--max-studies` is required.** There is no default meaning "all" and no
> `--all` flag. Walking a whole government catalogue should be a number you
> chose, not one you inherited.
>
> Start small and raise it. Documents already on disk are recorded
> `skipped_exists` and are not re-fetched, so a bigger bound resumes rather than
> restarts. `--max-docs-per-study` (default 25) caps downloads per study — one
> study can list 60+ documents.

**The microdata files themselves are not acquired.** They are login-gated, and
this tool holds no credentials. That is a deliberate posture, not a missing flag.

### `commoner-probe dchb-town` — urban public libraries from the Census

The Census counts libraries twice, in two different ways.

| | rural | urban |
|---|---|---|
| source | Village Amenities (above) | DCHB **Town Release** |
| unit | one **village** | one **town** |
| value | a flag: has a library, yes/no | a **count**: how many |

The urban half lives in a spreadsheet attached to every District Census
Handbook record. It is a **state-level** file, so about 36 of them cover India —
not the ~640 district PDFs it looks like at first.

```bash
# 1. acquire any one district's DCHB record for the state you want
commoner-probe nada --base-url https://censusindia.gov.in/nada \
    --out data/dchb --study DH_2011_2725_PART_A_DCHB_PUNE

# 2. read the Town Release that came with it
commoner-probe dchb-town --out data/census-towns \
    data/dchb/docs/DH_2011_2725_PART_A_DCHB_PUNE/DH_2011_DCHB_Town_Release_2700.xlsx
```

You get one row per town in `town_amenity_rows.jsonl`:

- Govt and Private library counts, separately
- reading-room counts, separately again
- census state / district / town codes, which join back to the rural corpus

> **Never add the rural and urban numbers together.**
>
> The rural figure counts *villages that have a library* — not libraries. Adding
> it to a library count gives the widely-cited and wrong "~75,000 public
> libraries".
>
> Every row here declares `measure: "count"`, and the schema pins it, so the two
> cannot be mixed up quietly. Reading rooms are a different facility again, and
> are never folded into the library totals.

**TLS note.** `censusindia.gov.in` sends its certificate without the
intermediate, so Python cannot verify the chain (curl can — it fetches the
missing piece itself). Build a bundle and point `REQUESTS_CA_BUNDLE` at it:

```bash
curl -s -o inter.crt http://repository.emsign.com/certs/emSignSSLCAG1.crt
openssl x509 -inform DER -in inter.crt -out inter.pem
cat "$(python -c 'import certifi;print(certifi.where())')" inter.pem > bundle.pem
export REQUESTS_CA_BUNDLE=$PWD/bundle.pem
```

Do not turn verification off. The CLI detects this failure and prints the same
guidance instead of a traceback.

### `commoner-probe courts` — India court records

```bash
export INDIAN_KANOON_TOKEN=...
commoner-probe courts --query "right to livelihood" \
  --doctypes supremecourt --max-records 20 --out data/courts
```

Searches the Indian Kanoon API and writes one `manifest.jsonl` record per
result (`kind = "court_record"`, `provider = "indiankanoon"`). Metadata-only
by default; `--download` additionally fetches each judgment's original source
file, which is a separate billed API call per document. Omitting `--out`
prints a preview and writes nothing.

The token is read **only** from `INDIAN_KANOON_TOKEN` — never a CLI flag, so
it stays out of shell history and process listings. Indian Kanoon is a paid
commercial index: the judgments are public record, the retrieval is what you
pay for, and your queries do leave your machine.

`--from-date`/`--to-date` take `DD-MM-YYYY`, the API's own format, and are
passed through unmodified.

**eCourts is reached across a process boundary, and never bundled:**

```bash
export COMMONER_PROBE_ECOURTS_CMD=/path/to/ecourts
commoner-probe courts --ecourts --ecourts-arg=--court --ecourts-arg=delhi \
  --out data/courts
```

Option-shaped passthrough arguments need the `=` form. Written as
`--ecourts-arg --court`, argparse reads `--court` as the next option rather
than as this one's value, and the command fails during parsing.

`openjustice-in/ecourts` is GPL-3.0 and commoner-probe is MIT, so it is
neither imported nor declared a dependency — install it yourself and point
the environment variable at it. Its output is carried through verbatim under
`raw`, with `raw_sha256` over the canonical JSON, because this repo has not
verified that tool's field shape and will not invent a mapping for it.

### `commoner-probe render` — headless-browser fallback

```bash
commoner-probe render --url https://www.data.gov.in/catalogs \
  --require-text "Ministry of" --wait-for ".catalog-list" \
  --out data/rendered
```

A **fallback**, not the default path: a real browser costs orders of magnitude
more than a GET, so use it only where the fetch layer genuinely cannot read the
page. Needs `pip install playwright && playwright install chromium`, which is
deliberately not a dependency of the default install.

The point is the assertion, not the browser. JS-heavy portals do not fail
loudly — `data.gov.in`, `lokdhaba.ashoka.edu.in` and `myneta.info` all answer
HTTP 200 with a well-formed document for every path, including invented ones,
so a status-code check records a clean acquisition of a page containing none of
the data. This command refuses to record success when it only captured a shell:
the record gets `status: "shell_only"`, the snapshot is written to a *separate*
`rendered_shells/` directory so a directory glob can't mistake it for content,
and the exit code is 1.

**Byte size cannot make that distinction.** Measured 2026-07-26:
`data.gov.in/catalogs` returns 1,000,989 bytes of HTML carrying 1,850
characters of visible text, while a fully-rendered `prsindia.org/billtrack`
returns 407,356 bytes carrying 67,372. The empty page is two and a half times
*larger*, because a ~1 MB inline `window.__NUXT__` payload is script, not
content. So the check counts visible text after script/style removal, and
`--require-text` — a string you know the real page contains — is the strong
form of it.

### `commoner-probe udise-docs` — UDISE+ public documents

```bash
commoner-probe udise-docs --out data/udise-docs
### `commoner-probe mirror` — mirror one host to disk

```bash
commoner-probe mirror https://example.gov.in \
  --out data/example \
  --deadline 1800
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--folders` | all three | Comma-separated: `UploadedFiles`, `dcf2021`, `pdfFiles` |
| `--max-records` | — | Stop after N documents (smoke-test brake) |
| `--sleep` | `1.0` | Seconds between requests |
| `--dry-run` | off | Emit one planning record per document without fetching |

86 documents, no account needed: the Data Capture Format for each year from
DISE 2009-10 to UDISE+ 2026-27, the annual report booklets, the metadata
dictionaries and the departmental letters. These say what the microdata
MEANS — a figure from the Data Sharing Portal is uninterpretable without the
form its enumerator filled in.

**Two traps, both verified live on 2026-08-20.**

The endpoint answers a request for a `.pdf` with JSON. The body is
`{"pdf": "<base64>"}`, the Content-Type is `application/json`, and the
Content-Disposition claims `filename=f.txt`. A caller that writes the response
straight to disk writes a JSON file under a `.pdf` name.

A name that has left the Angular bundle answers 200 with a body that is not a
PDF. The status code cannot detect it, so the check is on the magic bytes and
the outcome has its own value, `not_pdf`. The command exits non-zero when any
document returns one.

**The catalogue is pinned, not discovered.** There is no listing endpoint. The
names are `dcfDownload(folder, name)` calls inside the compiled bundle.
`spa_jwt_api.extract_document_pairs()` re-derives them from a bundle you
fetched, for when the build hash changes.
| `url` | required unless `--verify` | Any URL on the host to mirror |
| `--out` | required | Output directory |
| `--deadline` | — | Stop after N seconds |
| `--max-pages` | — | Stop after N fetches (smoke-test brake) |
| `--sleep` | `2.0` | Seconds between requests to the host |
| `--verify` | off | Re-hash every file the manifest names; exits non-zero on any disagreement |

Use it when the source is one author's body of work rather than an API. It
reads server-rendered HTML. A site that needs a browser is `render`.

**Three artefacts, and all three are current at every moment.**
`manifest.jsonl` carries one `mirrored_file` row per file with its sha256 and
its source URL. `MANIFEST.txt` carries the same facts as
`sha256  path  bytes  url`. `INDEX.md` names each page with its title and its
first 120 characters. The crawler this replaces wrote the last two after the
walk finished, so a run killed at its deadline left 540 saved pages with
neither.

**A resume costs no request for a file the manifest vouches for**, and it
still reaches what the first run never got to: a held page is re-read from
disk for the links it names, so the frontier rebuilds. A row stops vouching
when its file is gone.

`UNFETCHED.txt` lists what was still queued. `FAILURES.txt` lists every URL
that did not save, with its status.

### `commoner-probe doe-pay-allowances` — DoE Pay & Allowances annual reports

```bash
commoner-probe doe-pay-allowances \
  --out data/doe-pay-allowances \
  --years 2022-23,2023-24
```

Downloads the "Annual Report on Pay and Allowances of Central Government
Civilian Employees" series from doe.gov.in (all years on the listing page
unless `--years` narrows it) with one `manifest.jsonl` record per report.
Each record carries `text_layer: false` when the edition is a flattened scan
that needs OCR (the 2022-23 edition is one). doe.gov.in's WAF resets
back-to-back requests, so the default `--sleep` is 3 seconds. Use `--dry-run`
to enumerate the listing without downloading.

### `commoner-probe attendance` — Lok Sabha member-wise sitting attendance

```bash
commoner-probe attendance \
  --out data/attendance \
  --loksabhas 18 \
  --sessions 5
```

Acquires member-wise sitting attendance via the sansad.in native attendance
API (`api_ls/member/getMemberAttendanceMemberWise`) — one `manifest.jsonl`
record per member per session, with `signed_days_count` and `division`.
Supersedes an earlier PRS-attendance want (primary source, no ToS question).
`--sessions` defaults to every session in the `AllLoksabhaAndSessionDates`
catalog for the given `--loksabhas`. Use `--dry-run` to list candidate
(loksabha, session) windows without fetching.

### `commoner-probe myneta` — ADR/MyNeta candidate affidavits (Lok Sabha 2024)

```bash
commoner-probe myneta \
  --out data/myneta \
  --constituency-ids 579
```

Acquires self-declared ECI-affidavit candidate summaries from myneta.info
(Association for Democratic Reforms) for Lok Sabha 2024: assets, liabilities,
declared criminal cases (read from the site's own Crime-O-Meter gauge value),
age, education, self/spouse profession, and the per-candidate source URL.
`--constituency-ids` defaults to all 543 constituencies. Use `--dry-run` to
list candidate IDs per constituency without fetching affidavit pages.

### `commoner-probe prs` — PRS Legislative Research

```bash
# per-MP participation
commoner-probe prs \
  --out data/prs \
  --surface mp-track \
  --house both \
  --loksabhas 17,18

# every bill PRS tracks, with its legislative status
commoner-probe prs \
  --out data/prs \
  --surface bill-track

# committee/CAG report summaries, with the PDFs
commoner-probe prs \
  --out data/prs \
  --surface report-summaries \
  --download
```

Acquires PRS Legislative Research surfaces for internal research only. Rows are
stamped `source: prsindia.org` so downstream consumers can segregate PRS-derived
data and avoid republication of PRS text. PRS `robots.txt` declares
`Crawl-delay: 10`, so the default `--sleep` is 10 seconds.

**`--surface mp-track`** — per-MP participation rows for the 17th/18th Lok Sabha
and Rajya Sabha. Metadata-only by default; pass `--download` to retain the source
CSV under `csv/prs-mp-track/` with a sha256.

**`--surface bill-track`** — one record per bill (title, URL, slug, and
legislative status such as Passed / Lapsed / Withdrawn / Pending). The whole
listing renders in a single page with no pagination, so this is one request;
`--house` and `--loksabhas` do not apply. Metadata only — per-bill detail pages
are a separate surface. Bill Track is a *tracker*, so re-running appends a new
row only for bills whose status has actually changed, giving the corpus a
status history per bill rather than duplicates.

**`--surface report-summaries`** and **`--surface vital-stats`** — the two
policy publication listings (442 report summaries and 24 vital stats, live
2026-07-28). They render from the same template, so one parser serves both;
records differ by `kind` (`prs_report_summary` / `prs_vital_stats`) and
`surface`. Neither paginates — `?page=1` returns the identical first row — so
each is one request. Metadata only by default; `--download` also fetches each
item's PDF into `pdf/prs-<surface>/` with a sha256, and a response that is not
a PDF (a WAF interstitial answers 200 with HTML) is recorded as `status:
"error"` rather than counted as an acquisition.

### `commoner-probe wayback` — Internet Archive capture history

```bash
commoner-probe wayback \
  --out data/wayback \
  --url mospi.gov.in \
  --collapse-digest \
  --only-ok
```

Lists what the Internet Archive already holds for a URL. This is the archival
counterpart to the `wayback_*` provenance fields other adapters attach: those
record **one** snapshot as a file is acquired, whereas this answers *when did
this page change, and what did it say before* — for sources nobody captured at
the time.

- `--prefix` matches everything under a host or path instead of that exact URL.
  Live 2026-07-28, `mospi.gov.in` with `--prefix` reached **362 distinct URLs**
  in 3,000 captures.
- `--from-date` / `--to-date` take a bare year, a year-month, or a full
  14-digit stamp.
- `--collapse-digest` drops consecutive captures whose content digest is
  unchanged — the difference between *when the page changed* and *how often it
  was crawled*.
- `--only-ok` keeps HTTP 200 captures, dropping the redirects and error pages
  the crawler also recorded.

Records are `metadata_only`: the index is a listing, and each row carries a
citable `snapshot_url`. Pagination follows the API's opaque `resumeKey`, so a
full history walks in batches rather than an offset.

**A URL with no captures produces no records; an unreachable index raises.**
Those are opposite facts and the API makes them easy to confuse — "no captures"
is HTTP 200 with a body of `[]`, while the index answers 5xx, resets the
connection, or times out often enough that the *same* query returned `200 []`
and then `503` three seconds apart. Reading an outage as "never archived" would
record a fact about the Internet Archive as a fact about the source, so the
listing retries with backoff and then fails loudly rather than writing a short
or empty corpus.

### `commoner-probe abhilekh-patal` — National Archives of India catalogue

```bash
commoner-probe abhilekh-patal \
  --out data/nai \
  --query "police" \
  --max-pages 20
```

Acquires the **catalogue** of Abhilekh Patal, the National Archives of India's
digital records portal — one record per archival description, carrying the
archive's own identifier, year, page count, language and keywords.

**It does not acquire documents, and it never claims to.** Search and metadata
are open, but the scans sit behind a paid reproduction-ordering flow (the
results page carries `Cart`/`Order` markup and the site publishes a
cancellation and refund policy). So `status` is always `metadata_only`; there
is no `dest` and no `sha256`. Live 2026-07-28, a `police` query reports 59,414
records across 5,942 pages.

Two access facts, both measured rather than assumed:

- **India-region egress is required.** From elsewhere the AWS WAF answers
  HTTP 202 with a Human Verification page and no catalogue, and a real headless
  Chromium executing JS does not clear it either — `commoner-probe render` is
  not a workaround. Run this from an India egress path.
- **The WAF challenges every `commoner-probe` User-Agent**, including the
  scheme-free form that cleared `mha.gov.in`. Acquiring this source therefore
  means deciding what identity to present, so the probe will not decide for
  you: the honest default is kept, a challenge **fails loudly with exit 1**
  rather than writing an empty corpus, and `--user-agent` lets an operator
  choose explicitly. Whatever is used is stamped into every record's
  `user_agent` field, so the corpus records how it was obtained.

Pagination does not use a query parameter — `?Page.Number=N` on the search URL
is silently ignored and returns page 0, so a crawler that trusted it would
re-record the first ten results forever. The adapter uses the site's own
`/Category/Search/PaginationScroll` endpoint instead. `--max-pages` and
`--max-records` are brakes; without either it walks the whole result set at ten
records per page.

### `commoner-probe bills` — bills & legislation catalog

```bash
commoner-probe bills \
  --out data/bills \
  --house both
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--house` | `both` | `ls`, `rs`, or `both` (the endpoint lives under `api_rs` for both) |
| `--bill-type` | all types | Filter by bill type, e.g. `Government` or `Private Member` |
| `--max-records` | — | Stop after N new records per house (smoke-test brake) |
| `--dry-run` | off | Emit one planning record per house without fetching |
| `--download` | off | Also fetch each bill's documents |
| `--retry-failed` | off | Re-request the documents the manifest records as failed |

**`--download` is off by default.** A full catalogue carries about 10,500 files
and 5 GB. Each of a bill's eight document fields gets its own outcome under a
`documents` key, because a URL that 404s and a URL nobody attempted are
different facts. A failed document never fails the bill.

**A resume makes no request for a URL whose outcome the manifest already
holds.** Without that rule a resume never reaches new work: 29 URLs in one live
corpus name a host that answers on no port, each costs about three minutes of
retry budget, and 134 minutes of resume across two runs wrote 14 documents.
`--retry-failed` re-requests the failed set and nothing else.

`bills` writes `_runs.jsonl` with one bucket per House. A House whose walk
raises makes the command exit non-zero. Each bucket records how many URLs it
fetched, held, failed and skipped, so a quiet run and a stalled one are
distinguishable.

### `commoner-probe debates` — Lok Sabha floor-debate transcripts

```bash
commoner-probe debates \
  --out data/debates \
  --loksabhas 18 \
  --download
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--loksabhas` | `18` | Comma-separated Lok Sabha numbers, e.g. `17,18` |
| `--sessions` | all | Comma-separated session numbers to limit to |
| `--from-date` / `--to-date` | — | ISO date bounds (YYYY-MM-DD) |
| `--max-records` | — | Stop after N new records per Lok Sabha |
| `--download` | off | Download each day's transcript PDF (+ sha256) |
| `--official` | off | Rajya Sabha only: read the official debates, 1952 onwards |
| `--dry-run` | off | List candidate sitting dates without fetching PDFs |

The Rajya Sabha has two sources. The default, the verbatim text, has nothing for
the early sessions. `--house rs --official` reads the official debates from session 1
in 1952. A day can hold several versions: Floor (as spoken), Hindi, English, and
Part-1 Questions and Answers. Each is one record, named in `segment`.

### `commoner-probe assurances` — promises that ministers made in Parliament

```bash
commoner-probe assurances --out data/assurances --house ls --loksabhas 18 --sessions 7
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--house` | `both` | `ls`, `rs` or `both` |
| `--loksabhas` | `18` | Comma-separated Lok Sabha numbers |
| `--sessions` | every session | Comma-separated session numbers |
| `--max-records` | no limit | Stop after N new or changed records |
| `--download` | off | Save the linked PDFs too |
| `--dry-run` | off | Print the records without writing anything |
| `--sleep` | `0.5` | Seconds between requests |

An assurance number is not unique, because one question can hold several promises.
Count by `key`. `question_key` joins an assurance to its question in a `sansad`
corpus.

Run the command again to record what changed. A changed assurance gets a new row,
so the last row for a key is the current one and the earlier rows are its history.
The command exits 1 when a session or a file did not arrive.

### `commoner-probe district-handbooks` — which census handbooks survive

```bash
commoner-probe district-handbooks --out data/handbooks --years 2011 --district Ahmadabad --compare-orgi
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--years` | 1951 to 2011 | Comma-separated census years |
| `--state` / `--district` | all | One name, as that census spelled it |
| `--max-books` | no limit | Stop after N books |
| `--compare-orgi` | off | Look for each district in the Census office's catalogue |
| `--dry-run` | off | Print the records without writing anything |
| `--sleep` | `1.0` | Seconds between requests |

It lists the Development Data Lab's District Handbook Archive and downloads no PDF.
Ask the Lab before you download the books in bulk. Each census is checked against the
archive's own totals, and every run looks for one book that the archive holds.

One district can have several books, and one book can cover several districts. Count
districts by `district_id` and files by `file_id`.

### `commoner-probe ministry-series` — what a ministry already publishes

```bash
commoner-probe ministry-series --out data/wcd-series --ministry wcd --vantage India --wayback
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--ministry` | `wcd` | Women and Child Development is the only one so far |
| `--vantage` | — | Where you run this. Recorded on each row |
| `--wayback` | off | Ask the Internet Archive for the first and latest capture |
| `--download` | off | Save each document, with its SHA-256 |
| `--dry-run` | off | Print the rows without writing anything |
| `--sleep` | `1.0` | Seconds between requests |

Each row is one series: a metric in the ministry's words, the levels it is cut by, and
the periods it covers. A site that refuses, or that needs a script, gets one row that
says so. Such a row is a gap in the inventory. It does not mean that the ministry
publishes nothing there.

`linked: false` marks a dashboard that the front page no longer links, although it
still answers.

Some sites answer only from India. Run it from two places and compare `access`.
`wayback_first` is the archive's first good capture, so the page was public by then.
It can be older than that.

### `commoner-probe indiacode` — state Acts, amendments, rules, notifications

```bash
commoner-probe indiacode --out data/indiacode --states "West Bengal,Sikkim"
```

Acquires state Acts from India Code (`indiacode.gov.in`), with every rule,
regulation, notification, order, circular, ordinance, statute, amendment, form,
schedule and appendix made under them. Sections hold no file and are left out.
Central Acts are out of scope. `--list-states` prints the 36 states and union
territories.

The site moved in 2026 and gave every document a new handle. **Use a new `--out`.**
Join old and new records on `act_id` or `actid`. The handles do not match.

The site changes some PDFs as it sends them, so one document can have a new
`sha256` on each download. Compare `source_md5` to see whether a document changed.

A large state is slow to list: Uttar Pradesh takes about 25 minutes before its
first download.

```bash
commoner-probe indiacode --list-states
commoner-probe indiacode --out data/indiacode --all-states --max-acts 5
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required unless `--list-states` | Output corpus directory |
| `--states` | — | Comma-separated state names, e.g. `'West Bengal,Sikkim'` |
| `--all-states` | off | Probe every registered state |
| `--list-states` | off | Print the state -> parent-handle table and exit |
| `--max-acts` | — | Stop after N Acts per state (smoke-test brake) |
| `--no-download` | off | Record instruments without downloading PDFs |
| `--rpp` | `100` | Results per listing page |
| `--dry-run` | off | Emit one planning record per state without fetching |

### `commoner-probe document-listing` — the documents of a government web page

```bash
commoner-probe document-listing --out data/external-debt \
  --url https://dea.gov.in/reports-external-debt --download
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory |
| `--url` | required | The first page of the list |
| `--match` | — | Keep only the titles that fit this pattern |
| `--download` | off | Save the files. Without it, the run only lists them |
| `--max-bytes` | `536870912` | Refuse a file larger than this |
| `--sleep` | `2.0` | Seconds between requests |
| `--dry-run` | off | Print the records without writing anything |

It reads two layouts: the cards of the shared government design, and a table with a row
for each document. It follows the "next page" link to the end of the list. A page with
no list that it can read is an error, never an empty result. A `no_file` row is a document
that the page names without a link. A table gives its PDF files
alone, and no date.

One address can hold a new report every year. The printed date is part of the key and of
the file's name, so a new edition does not replace an old one. A saved file is not
fetched again while its sha256 is right.

### `commoner-probe dataverse` — files of a Dataverse dataset

```bash
commoner-probe dataverse --out data/pisa --doi doi:10.7910/DVN/VCIN8G --all
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory |
| `--doi` | required | The dataset's DOI |
| `--host` | `dataverse.harvard.edu` | Any other Dataverse repository |
| `--files` | — | Save these files, by name or by id |
| `--all` | off | Save every file. Without this or `--files`, the run only lists them |
| `--max-bytes` | `536870912` | Refuse a file larger than this |
| `--force` | off | Fetch again, even when the file on disk is right |
| `--sleep` | `1.0` | Seconds between downloads |
| `--dry-run` | off | Print the records without writing anything |

Each saved file must match the size and the checksum that the dataset states. A file
that does not match is deleted, its row says `error`, and the command exits 1. A later
run checks the file on disk again and fetches it only when it is wrong.

Dataverse converts an uploaded table to its own format and serves that copy by default.
The stated checksum is that of the upload, so this command saves the upload.

A `restricted` file needs its owner's permission, and no download is tried. A file over
512 MiB needs `commoner-probe[http]` and a higher `--max-bytes`. Harvard sometimes
answers with a bot check, and the command then stops. It does not try to pass the check.
Several other Dataverse repositories ban crawlers in `robots.txt`, and it stops there too.

### `commoner-probe dspace` — DSpace 7 and later repositories

```bash
commoner-probe dspace \
  --out data/elibrary \
  --base-url https://elibrary.sansad.in \
  --portal-name elibrary \
  --query 'dc.date.issued:2000-08-11 AND dc.identifier.questionnumber:3127' \
  --download
```

Reads the REST API that every DSpace 7 or later repository has. Each item becomes
one record, with all its metadata and a list of its files. Checked against
Parliament's eLibrary, which holds Lok Sabha questions and debates and the
councils before 1952.

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory |
| `--base-url` | required | Repository root, without `/server/api` |
| `--portal-name` | required | Short slug for this repository |
| `--query` | one of these two is required | Solr query over the metadata fields |
| `--scope` | | UUID or handle of one community or collection |
| `--max-records` | no limit | Stop after N new records |
| `--page-size` | `100` | Items per listing page |
| `--sleep` | `1.0` | Seconds between requests |
| `--download` | off | Save the files too |
| `--dry-run` | off | Print the records without writing anything |

Query by field. A plain title search can miss an exact title. Write a query that
starts with a hyphen as `--query=-field:value`. The command stops
with an error when the server listed fewer items than it counted, so a short list
never reads as a complete one. It exits 1 when a file did not arrive.

For older installs without this API, use `legacy-dspace`.

### `commoner-probe legacy-dspace` — legacy DSpace (XMLUI/JSPUI) portals

```bash
commoner-probe legacy-dspace \
  --out data/assam-ala \
  --base-url https://aladigitallibrary.in \
  --portal-name assam-ala
```

Acquires items from a legacy DSpace instance with no working REST API
(state-legislature digital libraries and similar archives), via its browse
index and item/bitstream pages. Parameterised by `--base-url` and
`--handle-prefix` (default `123456789`, the DSpace default) — not specific
to any one portal. First verified target: the Assam Legislative Assembly
Digital Library (DSpace 6.3, 2,922 items). Metadata-only by default; use
`--download` to also fetch bitstream PDFs. `--dry-run` lists candidate
handles from the browse index without fetching item pages.

Distinct from `commoner-probe indiacode`, which reads a DSpace 9 site through its
REST API. This command reads the HTML of older installs.

### `commoner-probe koha` — Koha public REST APIs

```bash
commoner-probe koha \
  --out data/niti-library \
  --base-url https://library.niti.gov.in \
  --portal-name niti-aayog
```

Enumerates held items through `/api/v1/public/items`. It writes one
`koha_item` row per holding. It cannot see biblios with zero holdings.
Coverage is limited to held items and held biblios. Search stays downstream.

Use `--marc` to write one `koha_biblio` row per distinct held biblio. Each row
stores the server's MARC-in-JSON verbatim. This option is off by default
because it adds one request per held biblio.

Each `koha_biblio` row carries a `holdings_count` counted from the held items on
disk. So the source decides whether `--marc` runs. The run compares the held
items on disk against the live `X-Total-Count`. It withholds `--marc` when the
disk holds fewer items than the source reports. It also withholds `--marc` when
the total changed during the walk. The disk can hold more than the source
reports, because a library weeds items. That case does not withhold `--marc`.
`probe.log` and the run report name every skip.

Two counts cannot prove that the same items are on disk. A weeded item can pay
for an item that the walk missed, and both counts stay equal.

**When a title gains a copy, the next `--marc` run writes a new `koha_biblio`
row with the new `holdings_count`.** The older row stays. Read the last row for
each `key`, or you count that title twice. The run asks the source again only for
the titles whose count changed. A count never falls, because the disk keeps the
items that a library removes.

A `--marc` run over a corpus that the last walk completed still asks the source
for page 1. Zero requests cannot prove that a corpus is still complete. When the
source holds more items than the disk holds, the run walks again from page 1. A
new item can sort before any page, so a tail walk can miss it.

A resume point belongs to one page size. A run with a different `--per-page`
therefore walks from page 1 again, and skips the held items already on disk.
Lower `--per-page` to recover a corpus that timed out at a larger page size.

`probe.log` records truncation, failed units, and count changes. Failed units
remain retryable. The command exits with status 1 when any unit fails, and when
it withholds `--marc`.

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output corpus directory |
| `--base-url` | required | Koha portal base URL |
| `--portal-name` | required | Lowercase portal slug used in record keys |
| `--per-page` | `1000` | Held items per page, capped at 1000 |
| `--embed` | `biblio` | Repeatable `x-koha-embed` field |

Control flags:

| Flag | Default | What it does |
|---|---|---|
| `--marc` | off | Fetch MARC for each distinct held biblio |
| `--max-records` | — | Stop after N new held-item rows |
| `--sleep` | `1.0` | Minimum delay between requests to this host |
| `--dry-run` | off | Read page 1 and print live counts plus five rows; write nothing |

### `commoner-probe budget` — Union Budget & RBI State-Finances files

```bash
commoner-probe budget \
  --out data/budget \
  --sources union-budget \
  --demands 101
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory |
| `--sources` | `union-budget` | Comma-separated: `union-budget`, `rbi-state-finances` |
| `--demands` | `101` | Comma-separated Union Budget demand numbers, e.g. `101,1,33` |
| `--rbi-url` | RBI default | RBI State-Finances publication page to discover documents from |
| `--dry-run` | off | Print manifest records without writing (offline for `union-budget`) |

RBI's document host answers this tool with a bot check. The command does not try
to pass it. It takes the file from the Internet Archive and records the capture in
`wayback_url` and `wayback_timestamp`. A file with no whole copy there gets
`status: error`. A full State Finances edition has about 185 files, and the
archive is asked at most once every 4 seconds, so allow at least 25 minutes.

### `python -m commoner_probe.bihar_aangan visits` — Bihar's register of Anganwadi visits

```bash
python -m commoner_probe.bihar_aangan visits \
  --out data/visits \
  --fys 2425 2526 \
  --districts 209
```

One report holds every visit in one project for one financial year. Each report
becomes one file, `slices/<year>/<district>_<project>.jsonl.gz`.

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory |
| `--fys` | required | Financial years, for example `2526` for 2025-26 |
| `--districts` | one of these two is required | District codes |
| `--all-districts` | | Every district. One year is about 540 reports |
| `--project` | every project | Only this project code |
| `--rate` | `1.0` | Seconds between requests |
| `--insecure` | off | Turns off the TLS certificate check |

A report counts as blank only when the portal prints "No Record Available". The
run lists those in `confirmed_blank.jsonl`. Any other page without visits goes to
`errors.jsonl`, no file is written, and the command exits 1. Run it again to
fetch what failed. A large report can take 3 minutes.

The current financial year is still growing. A later run fetches its files again
once they are a week old, and once more after the year ends.

The rows hold inspectors' login names and free-text remarks, as the portal prints
them. Check them before you publish.

### `commoner-probe ckan` — CKAN open-data portal resources

```bash
commoner-probe ckan \
  --out data/ckan \
  --base-url https://data.opencity.in \
  --dataset gba-corporation-budgets-2026-27 \
  --formats XLSX \
  --dry-run
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory. Files land in `<out>/<host>/<dataset>/`. |
| `--base-url` | required | CKAN portal root, for example `https://data.opencity.in` |
| `--dataset` | required | Dataset slug. Repeat the flag for more than one dataset. |
| `--formats` | every format | Comma-separated resource formats to keep, for example `CSV,XLSX` |
| `--sleep` | `10.0` | Seconds between requests. 10 is the portal's `Crawl-Delay`. |
| `--dry-run` | off | Print records without downloading or writing `manifest.jsonl`. It still calls `package_show` to list each dataset. |

Each record carries the publishing body (`organization`), the license, the
dataset URL, the resource URL, `sha256`, `bytes`, and, for a PDF, `text_layer`.
A dataset slug that no longer exists yields one `status: "error"` record that
names the dataset, and the other datasets in the run still download. A resource
that is already on disk is recorded as `skipped_exists`. When two resources in
one dataset share a name, the probe appends each resource ID to the filename so
that the files don't overwrite one another.

OpenCity recipe. Bengaluru:

```bash
commoner-probe ckan --out data/ckan --base-url https://data.opencity.in \
  --dataset bbmp-budget \
  --dataset bbmp-budget-2023-24 \
  --dataset bbmp-budget-2024-25 \
  --dataset bbmp-budget-2025-26 \
  --dataset gba-corporation-budgets-2026-27 \
  --dataset bbmp-work-orders-by-ward-2013-2022 \
  --dataset bbmp-work-orders-and-bill-payment \
  --dataset bengaluru-mla-local-area-development-funds \
  --formats CSV,XLSX,XLS,JSON,GEOJSON
```

Chennai:

```bash
commoner-probe ckan --out data/ckan --base-url https://data.opencity.in \
  --dataset great-chennai-corporation-finances --formats CSV
```

**Decision A: the Action API and robots.txt.** OpenCity's `robots.txt`
disallows `/api/` and sets `Crawl-Delay: 10`. The disallow line is CKAN's stock
file, which keeps search engines off the Action API. The Action API is the
publisher's documented machine interface, so the probe calls
`/api/3/action/` with `respect_robots=False` and nothing else. Every resource
download keeps the robots check, and the 10-second crawl delay applies to every
request. The record's `organization` names the publisher; OpenCity is a mirror.

### `commoner-probe municipal-budget` — city budget documents

```bash
commoner-probe municipal-budget --list-portals

commoner-probe municipal-budget \
  --out data/municipal \
  --portal gnctd-budget-speech \
  --dry-run
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory. Files land in `<out>/<portal-code>/`. Not needed with `--list-portals`. |
| `--portal` | | Comma-separated portal codes. Run `--list-portals` to see them. |
| `--city` | | Comma-separated city names, such as `delhi`. Runs every portal of each city. |
| `--list-portals` | off | Print `code`, `city`, `body`, and `template` for each portal, then exit. |
| `--sleep` | `2.0` | Seconds between requests |
| `--max-menu-guides` | `40` | The most MCD menu guides one crawl fetches. A menu tree that loops or fans out past this stops here. |
| `--dry-run` | off | Print records without downloading or writing `manifest.jsonl`. It still fetches the index pages to list the documents. |

Pass exactly one of `--portal`, `--city`, and `--list-portals`.

The six portals:

| Code | Publisher | Documents |
|---|---|---|
| `gnctd-budget-at-a-glance` | Government of NCT of Delhi | Budget at a Glance, one PDF per fiscal year |
| `gnctd-receipts-budget` | Government of NCT of Delhi | Receipts Budget |
| `gnctd-budget-speech` | Government of NCT of Delhi | Budget Speech |
| `gnctd-gender-budget` | Government of NCT of Delhi | Gender Budget |
| `gnctd-detailed-demands` | Government of NCT of Delhi | Detailed Demands for Grants, through one detail page per year |
| `mcd-budget-documents` | Municipal Corporation of Delhi | Budget documents, through the MCD menu API |

Each record carries the publishing body, the page that listed the document, the
fiscal year, `sha256`, `bytes`, and `text_layer`. Two anchors that share a
label but point at different files get different keys and filenames. A link
that answers an HTML page instead of a PDF is recorded as `status: "error"`
with `error: "body isn't a PDF"`, and nothing is written. A page that can't be
fetched is one `error` record, and the run goes on.

**Decision B: `finance.delhi.gov.in` and robots.txt.** The host's `robots.txt`
answers 403 to every User-Agent while its pages answer 200. The probe skips the robots check for that one host,
for both pages and downloads. Every other host keeps the check. Re-verified on
November 12, 2026.

Two gaps are deliberate. The Detailed Demands volumes whose file names are bare
demand numbers, such as `d-1_8.pdf`, are dropped, as sevent4 drops them; the
follow-up is `commoner-probe-6e7`. The Drupal `?page=N` pagers are not followed.

### `commoner-probe datamart` — Environment and Climate Change Canada Datamart files

```bash
commoner-probe datamart --list air/monitor/national-air-pollution-surveillance-naps-program

commoner-probe datamart \
  --out data/datamart \
  --path air/monitor/national-air-pollution-surveillance-naps-program/Data-Donnees/2024/IntegratedData-DonneesPonctuelles/2024_VOC-COV.zip
```

| Flag | Default | What it does |
|---|---|---|
| `--list DIR` | off | List one Datamart directory, one entry per line, instead of fetching. |
| `--path` | none | Datamart file path, no leading slash. Repeat the flag for more than one file. |
| `--out` | none | Output directory. Required with `--path`. Files land in `<out>/run-<UTC time>/<path>`. |
| `--max-mb` | `500` | Refuse a file larger than this many MiB. |
| `--refresh` | off | Fetch again even when the file is already stored and intact. The new copy goes in a new run directory. |

Each fetch appends one `datamart_file` record to `<out>/manifest.jsonl` with
`sha256`, `bytes` and `fetched_at`. A rerun for a path whose stored file still
exists and matches its `sha256` makes no request and prints the earlier record.
A missing or changed file is fetched again. An unknown path is an error and
writes nothing. A file above `--max-mb` is an error that names the cap.

### `commoner-probe arcgis-query` — ArcGIS REST layer features

```bash
commoner-probe arcgis-query \
  --layer-url https://example.org/arcgis/rest/services/Boundaries/MapServer/0 \
  --out data/arcgis \
  --where "adminAreaId='06194'" \
  --bbox -82.5 42.8 -82.3 43.0
```

| Flag | Default | What it does |
|---|---|---|
| `--layer-url` | required | Layer URL, without `/query`. |
| `--out` | required | Output directory. Pages land in `<out>/run-<UTC time>/page-NNNN.geojson`. |
| `--where` | `1=1` | SQL where clause. |
| `--out-fields` | `*` | Fields to return. |
| `--bbox XMIN YMIN XMAX YMAX` | none | Envelope filter in WGS84. |
| `--no-geometry` | off | Do not return geometry. |
| `--out-sr` | `4326` | Output spatial reference. |
| `--page-size` | `2000` | Records per page. |

The command pages with `resultOffset` until the server stops reporting
`exceededTransferLimit`, and prints the feature count and page count. It stores
each page as received and appends one `arcgis_query_page` record per page to
`<out>/manifest.jsonl`, only after every page has succeeded. An error object, a
page that repeats the one before it, or a layer without pagination support
stops the run with an error and writes no record. Every call is a live
snapshot and fetches fresh.

### `commoner-probe sec-submissions` — SEC EDGAR filings index for one company

```bash
commoner-probe sec-submissions \
  --cik 49938 \
  --contact research@example.org \
  --out data/sec
```

| Flag | Default | What it does |
|---|---|---|
| `--cik` | required | Company CIK, 1 to 10 digits. Zero-padded to 10. |
| `--contact` | required | Email or URL for the User-Agent. SEC's fair-access policy requires it. |
| `--out` | required | Output directory. The file lands in `<out>/run-<UTC time>/CIK<10 digits>.json`. |

The probe refuses to run without `--contact` and sends
`commoner-probe/<version> (<contact>)` on every request. It appends one
`sec_edgar_submissions` record to `<out>/manifest.jsonl` after the body is
parsed and stored, and prints the CIK, the entity name and the output
directory. Every call is a live snapshot and fetches fresh.

### `commoner-probe portal-page` — one public web page

```bash
commoner-probe portal-page \
  --url https://www.parl.ca/legisinfo/en/bill/45-1/c-5/json \
  --expect json \
  --out data/portal-pages
```

| Flag | Default | What it does |
|---|---|---|
| `--url` | required | Page URL. |
| `--expect` | required | `html` or `json`. |
| `--out` | required | Output directory. The page lands in `<out>/run-<UTC time>/page.<html\|json>`. |

The body is stored unchanged, with its content type and `sha256`, and one
`portal_page` record is appended to `<out>/manifest.jsonl`. With `--expect json`
the probe refuses a WAF challenge, an empty body, or an HTML page, and writes
nothing; a body that is neither JSON nor HTML is a `ValueError`. With
`--expect html` only the WAF-header and empty-body checks run, so a WAF block
page that answers 200 with no WAF header, such as Imperva's "Request
unsuccessful", is stored as `downloaded`. Check the stored content. Every call is
a live snapshot and fetches fresh.

### `commoner-probe academic-jobs` — HEI faculty-recruitment ads

```bash
commoner-probe academic-jobs \
  --out data/academic-jobs \
  --institutions iit-kharagpur
```

| Flag | Default | What it does |
|---|---|---|
| `--out` | required | Output directory |
| `--institutions` | all in registry | Comma-separated institution ids (e.g. `iit-kharagpur`) |
| `--registry` | bundled | Path to an alternative `institutions_registry.json` |
| `--no-download` | off | Skip PDF download + text extraction (listing-page heuristics only) |
| `--dry-run` | off | List which institutions would be probed without fetching |

Two registry fields depart from the defaults. Each names its reason in the row
that uses it. `user_agent` sets the User-Agent for one institution's fetches.
It reaches the listing page, the robots.txt and the PDFs. `robots_override`
retries past a robots disallow.

`iim-bangalore` and `iim-bodhgaya` carry a browser User-Agent. Their WAF answers
403 to every `commoner-probe/...` spelling. `iim-bodhgaya` also carries the
override, because its gateway refuses `/robots.txt` to every User-Agent. Every
other institution uses the default identity. Prefer the User-Agent alone and
re-measure. The override suppresses a signal that may be real.

### `commoner-probe evidence dmft` — cross-source evidence bundle

```bash
commoner-probe evidence dmft \
  --mines-dmft-dir data/mines-dmft \
  --sansad-dir data/sansad/mines-dmft-pmkkky \
  --out data/evidence/dmft.json
```

Builds a JSON bundle with separate `executive_disclosure` and
`parliamentary_oversight` sections. It does not merge unlike source families
into one table.

### `commoner-probe wayback-recover` — recover a document the source deleted

```bash
# one dead PDF, verified complete
commoner-probe wayback-recover --out data/pab \
  --url https://dsel.education.gov.in/sites/default/files/AN_PAB_2018_2019.pdf

# every PDF the archive holds under one host
commoner-probe wayback-recover --out data/pab \
  --host dsel.education.gov.in --match '\.pdf$'
```

Answers the question `wayback` cannot: **give me the document**.

Three behaviours are load-bearing. It prefers the **largest** complete capture,
because the archive's own newest capture is frequently a truncated re-crawl — one
file carries captures of 14,561,108 and 14,561,045 bytes and a newest one cut off
at exactly 5 MiB. It **verifies** the bytes (a PDF must carry `%%EOF` near its
end) and falls back to the next-largest on failure. And it asks the CDX index
**once per host**, because per-URL concurrent queries get throttled and a
throttled response comes back empty rather than as an error.

Statuses are distinct on purpose: `no-capture` means the index served rows and
none was an HTTP 200 capture; `unverified` means bytes arrived and none formed a
whole document; `fetch-failed` means no bytes arrived; `throttled` means the
archive refused, which is never evidence of absence.

**The archive is a free public library, so ask for little.** Requests go at least 5
seconds apart. When the archive answers HTTP 429, the run sends it nothing more, marks
the remaining files `throttled`, and exits 1. Wait some hours before you run it again.

### `commoner-probe shrug` — SHRUG village-level socioeconomic tables

```bash
commoner-probe shrug --list-presets
commoner-probe shrug --list-tables
commoner-probe shrug --out data/shrug --preset caste
```

The catalogue is a JSON endpoint the download page's table is bound to, not the
page itself: scraping the rendered page finds no links at all. Files come from
presigned S3 URLs that are signed for GET only, so sizing uses a ranged GET —
a HEAD returns 403 on a URL that downloads fine.

Two facts travel with every row. **A shrid is not a village**: it can contain
several Census villages, so any per-unit rate on these rows is per shrid.
**Variable coverage differs by census**: `pc11_vd` carries 284 variables against
`pc91_vd`'s 100, and the public-library variable exists only in 2011.

Licence CC BY-NC-SA 4.0, share-alike. Cite `doi:10.7910/DVN/DPESAK`.

### `commoner-probe go-register` — state Government Orders Issue Register

```bash
# is the host serving? never judge this from a HEAD
commoner-probe go-register --reachable

commoner-probe go-register --out data/goir --department SE \
  --from-date 13-05-2025 --to-date 13-05-2025 --download
```

Drives a NIC "Government Orders Issue Register" through the shared WebForms
client. Written against Andhra Pradesh's `goir.ap.gov.in`; **whether it
generalises to another state is not verified.**

Dates are `dd-mm-yyyy` with hyphens. A slashed or impossible date returns the
blank search form with HTTP 200, which is indistinguishable from a genuine
no-results page — so a positive control runs before any empty result is
reported, and `--no-control` says out loud that the empty result then proves
nothing. The grid's document links are JavaScript calls rather than hrefs, and
some orders arrive as Word files, so each saved file is named from the bytes.

**`robots.txt` is not followed for `goir.ap.gov.in`.** The file asks every client
to stay off the whole site. Government Orders are official public records and the
server still answers, so the probe reads them. It keeps its real name and waits 5
seconds between requests. The exception covers this one host, and it does not get
around a bot filter, a captcha or a login.

### `commoner-probe doctor` — do the versions agree?

```bash
commoner-probe doctor
commoner-probe doctor --requirements path/to/consumer/requirements.txt
```

Three versions exist at once and each is read by something different: the source
version in `pyproject.toml`, the installed metadata that `__version__`, the
outbound User-Agent and every run log report, and a consumer's declared pin.
`importlib.metadata` serves the number recorded at **install** time, so a stale
editable install silently invalidates any gate built on it — and one venv shared
across worktrees reports whichever tree was installed last.

Exits 1 when two KNOWN numbers disagree. A number that cannot be read is reported
as unknown, never as agreement.

It also exits 1 when a `--requirements` file declares this package without an
exact pin. The org requires `==` or `@vX.Y.Z`, so a range, a bare name, or a
marker with no version is a finding rather than an absence. Reporting nothing
filed such a file beside the ones that never mention the package at all.

### `commoner-probe stats` — corpus health

```bash
commoner-probe stats --out data/climate
commoner-probe stats --out data/climate --json
```

### `commoner-probe validate` — schema validation

```bash
commoner-probe validate --out data/climate
```

Validates every JSONL file against its JSON Schema. Exits 1 on errors.
Requires `[dev]` extra.

---
