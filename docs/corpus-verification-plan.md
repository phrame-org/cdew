# Corpus verification plan

**Goal:** run the 39 documents in `test-corpus/` through staging, compare every pipeline stage with
`test-corpus/manifest.json`, and save a scorecard as the baseline for later prompt and code changes.

## Pipeline under test

### OCR at parse (design §5)

- **When:** always for an image; for a PDF whose text layer is under `GEOMETRY_MIN_TEXT_CHARS` (20)
  characters a page. For a PDF, the OCR text replaces markitdown's only when it is longer.
- **Engines** (`PARSE_OCR_ENGINES`, first to read text wins):
  1. `model`: the deployment's multimodal LLM transcribes the original verbatim, one section per page.
     `parser = "llm:<model>"`.
  2. `tesseract`: local OCR, page by page, used when the model is off, fails, or reads nothing.
     `parser = "tesseract"`.
- **Consumers:** the classifier, and snippet location for provenance. Extraction sends the original
  PDF/image to the model.
- **Human queue:** a document with no text after OCR.
- **Corpus:** the 15 image-only documents are OCR'd: 02, 07, 09, 11, 19, 22, the twin scans (23–26), the
  vendor scans (27–30) and the photo (31). The 24 text documents aren't.

**Transcription accuracy on the scanned twins:** value-like numbers (a decimal point, or three or more
digits) in the text-layer original that appear unchanged in the transcript of its scan.

| Twin | `gemini-2.5-flash` | Tesseract |
|---|---|---|
| 23 serum hormones, thyroid | 34 / 34 | 28 / 34 |
| 24 male hormone panel | 30 / 30 | 28 / 30 |
| 25 urine hormones, cortisol rhythm | 41 / 41 | 40 / 41 |
| 26 metabolic, vitamin panel | 35 / 35 | 32 / 35 |
| 27 DUTCH (11 pp) | 344 / 364 | 221 / 364 |
| 28 ZRT blood profile | 78 / 95 | 74 / 95 |
| 29 ZRT serum advanced | 93 / 99 | 70 / 99 |
| 30 SpectraCell (bar-graph rows) | 89 / 140 | 70 / 140 |
| **All** | **744 / 838 (88.8%)** | **563 / 838 (67.2%)** |

The model adds no numbers on 23–26. On the vendor reports, most of its extra numbers are chart labels
that the text layer lacks.

### Grounding (design §9)

Each fact's `provenance.grounding` is one of:
- `exact`, `normalized` or `offsets`: located in the parsed text;
- `image`: read from the original, not found in the parsed text;
- `none`: flagged.

The test set's **Grounded** counts only facts located in the text, so on scans it reflects OCR quality.

### Routing

| Classifier type(s) | Extractor | Corpus documents |
|---|---|---|
| lab_results | `lab_report` | 01, 02, 03, 16, 22, 23–30 (originals and scans), 31 |
| fish, cytogenetics, gep, mrd, bone_marrow | `genetics_report` | 04, 05, 08, 09, 11 |
| ngs | `ngs_report` | 06, 07 |
| office_visit | `office_visit` | 15, 16 |
| full_medical_records | `medical_records` | 20 |
| imaging | `imaging_report` | 12, 13, 14 |
| cytometry, immunohistochemistry | `marker_report` | 10, 17 |
| consent, advance_directive | `consent_directive` | 18, 19 |

A seeded extractor is skipped where its key already exists or an enabled extractor already covers its
types, so on staging the office-visit extractor authored in the UI may stand in for `office_visit`. The
scorecard records which extractor keys ran.

## Phase 0: tooling

- **Patients:** each fictional patient uploads under its MRN as `patient_ref` (`SYN-100231` …), and the
  vendor samples under `SYN-VENDOR`. `--tag r1` appends `-r1`, so each run creates fresh documents.
  Duplicate detection is per patient; the twins have different bytes.
- **`test-corpus/load.py`:**
  - uploads every file through the API, three jobs in flight, and polls each job to the end, retrying on
    network errors and 5xx;
  - records job and document status, parser, text, routed types and extracted facts in
    `test-corpus/runs/<stamp>/results.json` (git-ignored);
  - re-uploads one file to check dedup;
  - auth: a refresh token from `$CDEW_REFRESH` or `test-corpus/.refresh` (git-ignored; the SPA's
    `localStorage.cdew_refresh`). It re-mints access tokens and never prints them.
- **`test-corpus/score.py`:** compares `results.json` with the manifest and writes `scorecard.md` and
  `scorecard.json` beside it. It records the classifier's active version, the extractor versions and the
  models that ran. It covers Phases 1–3.

## Phase 1: ingest and parse

- All 39 upload; every job completes; none ends in parse failure.
- **Parser:** markitdown for the 24 text documents (PDF, DOCX, XLSX, TXT, MD); `llm:<model>` for the 15
  image-only ones. A `tesseract` parser on one of them is a model fallback; list each one.
- Every document has at least 16 characters.
- **Per format:** XLSX keeps the dated rows; DOCX and Markdown keep their tables.
- **Dedup:** re-uploading a file for the same patient returns the same document and job.
- **Timing:** seconds per document. A scan adds one model call, about 5–60 s; the 11-page DUTCH scan
  is the slowest.

## Phase 2: classification (all 39)

- Scored over the 14 taxonomy types, for all documents and separately for **text documents** and **scans
  and photos**.
- **Bar:** exact match ≥ 90% and label accuracy ≥ 98%; no single-type document routed to a wrong type.
- **Special cases:**
  - 16 gets both office_visit and lab_results.
  - 21 (insurance letter) lands in the human queue.
  - 11 (marrow report with IHC inside) is bone_marrow only.
  - 20 (records bundle) is full_medical_records.
- The same documents go into the classifier test set with Expected set to `expected_types`, for
  comparing prompt versions in the UI.

## Phase 3: routing

Every routed document reaches the extractor in the routing table and produces facts. `score.py` flags:
- routing that differs from what the expected types imply;
- an extractor routed but producing 0 facts;
- facts from an extractor that wasn't routed.

## Phase 4: extraction quality (extractor test sets)

- **Test sets:**

| Extractor | Documents |
|---|---|
| `lab_report` | all lab documents; each scan gets the same Expected as its text twin |
| `genetics_report` | 04, 05, 08, 09, 11 |
| `ngs_report` | 06, 07 |
| `office_visit` | 15, 16 |
| `medical_records` | 20 |
| `imaging_report` | 12, 13, 14 |
| `marker_report` | 10, 17 |
| `consent_directive` | 18, 19 |

- **Gold:** Extract the text version, then **Set from extraction**, then correct it against `key_facts`.
- **Record:**
  - precision, recall, F1, field accuracy and Grounded;
  - **twin gap**, F1 of the text version minus F1 of its scan;
  - Grounded per text document and per scan.

| Check | Documents | Pass when |
|---|---|---|
| Dated series | 03, 25 | One fact per date or time, not one per test |
| Censored values | 23 (`< 5`), 24 (`<= 4.0`) | Kept as written, not coerced |
| Historical dates | 08, 17 (2023), 20 (encounters) | Not shifted to the upload or print date |
| Verbatim source text | 05 (ISCN), 06 and 07 (HGVS) | Exact; no normalising of `*_source_value` |
| Negative findings | 04 (FISH "not detected") | Kept as facts, not dropped |
| Study, not history | 12, 13 | One procedure for the study; no technique details; no procedures from the history |
| Markers | 10, 17 | One fact per marker; the diagnosis as one condition |
| Third parties | 19 | Proxy by relationship; no person's name in any field |
| Lab panels in a visit note | 16 | Labs from `lab_report` only; `office_visit` has vitals |

## Phase 5: geometry and provenance

| Format | Expected |
|---|---|
| Text-layer PDFs | Every fact boxed from the PDF text layer (`located=N/N` in the logs) |
| Scans and photos | Boxes from the geometry Tesseract pass; none expected on 30 page 2 and 31 |
| TXT, MD, DOCX, XLSX | No overlay; the plain document view with snippet highlighting |

Spot-check five documents, two of them scans: each box sits on the row that carries the fact's value
(#131).

## Phase 6: review flow

On 01, 16, 06 and 02 (a scan), correct one fact and approve. The edits persist, and a re-run doesn't
duplicate rows.

## Phase 7: baseline

Save the scorecard as `test-corpus/baselines/<date>.md`, plus a JSON copy. After any prompt, extractor or
parser change, re-run `load.py` with a new tag and `score.py`, and compare against the baseline.

## Deliverables

- The baseline scorecard.
- Issues for anything Phases 1–6 find.

**Cost per run:**

| Calls | Count |
|---|---|
| Transcriptions (one per scan) | 15 |
| Classifications | 39 |
| Routed extractions | about 39 |
| **Total** | **about 93 LLM calls** |

**Order:** Phases 1–3, then Phases 4–7.

**Input:** a staging refresh token in `test-corpus/.refresh`.
