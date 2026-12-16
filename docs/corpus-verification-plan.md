# Corpus verification plan

**Goal:** run the 39 documents in `test-corpus/` through staging, compare every pipeline stage with
`test-corpus/manifest.json`, and save a scorecard as the baseline for later prompt and code changes.

## Known gaps

| # | Gap | Effect on the corpus |
|---|---|---|
| G1 | Tesseract OCR at parse is lossy: on the scanned twins it keeps 64% of the original's numbers. | Scans are classified, and their snippets located, on lossy text. Extraction is unaffected: it reads the image. |
| G2 | No extractor covers imaging, cytometry, immunohistochemistry, full medical records, consent or advance directive (#32). | 10, 12, 13, 14, 17, 18, 19 and 20 classify but produce no facts. The office-visit extractor exists on staging only. |
| G3 | For a PDF or image, any non-empty snippet counts as grounded, whether or not it is in the parsed text. | The test set's **Grounded** is close to 100% for PDFs, scans and photos and doesn't reflect OCR quality. Phase 4 uses `snippet_in_text` instead. |

## OCR at parse

- **When:** always for an image; for a PDF whose text layer is under `GEOMETRY_MIN_TEXT_CHARS` (20)
  characters a page. For a PDF, the OCR text replaces markitdown's only when it is longer.
- **How:** Tesseract, page by page. Each page gets its own char span in `DocumentText.pages`, and
  `parser = "tesseract"`. Limits: `PARSE_OCR_MAX_PAGES` (30), and `PARSE_OCR_PAGE_TIMEOUT` (60 s) per
  page, after which that page reads as empty.
- **Consumers:** the classifier, and snippet location for provenance. Extraction sends the original
  PDF/image to the model.
- **Human queue:** a document with no text after OCR (Tesseract missing, an unreadable image,
  `PARSE_OCR_ENABLED` off).
- **Corpus:** the 15 image-only documents are OCR'd: 02, 07, 09, 11, 19, 22, the twin scans (23–26), the
  vendor scans (27–30) and the photo (31). They yield 600–23,500 characters, in 0.3–11 s each on a
  laptop. The 24 text documents aren't OCR'd.
- The review overlay runs its own Tesseract pass for boxes, so a scan is OCR'd twice.

### G1 baseline: Tesseract on the scanned twins

Numbers in the text-layer original that appear unchanged in the OCR of its scan:

| Twin | Numbers kept |
|---|---|
| 23 serum hormones, thyroid | 35 / 57 (61%) |
| 24 male hormone panel | 36 / 47 (77%) |
| 25 urine hormones, cortisol rhythm | 64 / 85 (75%) |
| 26 metabolic, vitamin panel | 40 / 50 (80%) |
| 27 DUTCH (11 pp) | 416 / 681 (61%) |
| 28 ZRT blood profile | 186 / 242 (77%) |
| 29 ZRT serum advanced | 155 / 238 (65%) |
| 30 SpectraCell (bar-graph rows) | 92 / 193 (48%) |
| **All** | **1,024 / 1,593 (64%)** |

A spacing change (`4.6 - 22.4` vs `4.6-22.4`) also counts as a miss. Typical slips: `1.8` read as `18`,
and `IGHV1-69*01` read as `|GHV1-69°01`.

### G1 measurement: model transcription

- Transcribe the same eight scans with Gemini (about one call per document, local key, synthetic data).
- Score numbers kept, as above, and **invented numbers**: numbers in the transcript that aren't in the
  original.
- **Switch rule:** at least 90% of numbers kept and almost none invented. The parse engines then become
  `["gemini", "tesseract"]`, with Tesseract as the fallback and the engine in dev and CI. Tesseract stays
  the geometry engine for boxes.
- Claude qualifies only with a BAA path (e.g. on Vertex).

## Phase 0: tooling

- **Patients:** each fictional patient uploads under its MRN as `patient_ref` (`SYN-100231` …), and the
  vendor samples under `SYN-VENDOR`. `--tag r1` appends `-r1`, so each run creates fresh documents.
  Duplicate detection is per patient; the twins have different bytes.
- **`test-corpus/load.py`:**
  - uploads every file through the API, three jobs in flight, and polls each job to the end, retrying
    on network errors and 5xx;
  - records job and document status, parser, text, routed types and extracted facts, with each fact's
    `snippet_in_text`, in `test-corpus/runs/<stamp>/results.json` (git-ignored);
  - re-uploads one file to check dedup;
  - auth: a refresh token from `$CDEW_REFRESH` or `test-corpus/.refresh` (git-ignored; the SPA's
    `localStorage.cdew_refresh`). It re-mints access tokens and never prints them.
- **`test-corpus/score.py`:** compares `results.json` with the manifest and writes `scorecard.md` and
  `scorecard.json` beside it. It records the classifier's active version, the extractor versions and the
  models that ran. It covers Phases 1–3.

## Phase 1: ingest and parse

- All 39 upload; every job completes; none ends in parse failure.
- **Parser:** markitdown for the 24 text documents (PDF, DOCX, XLSX, TXT, MD), Tesseract for the 15
  image-only ones; every document has at least 16 characters.
- **Per format:** XLSX keeps the dated rows; DOCX and Markdown keep their tables.
- **Dedup:** re-uploading a file for the same patient returns the same document and job.
- **Timing:** seconds per document, checked against the 60 s per-page timeout.

## Phase 2: classification (all 39)

- Scored over the 14 taxonomy types, for all documents and separately for **text documents** and **scans
  and photos**. The difference between the two is the OCR cost to classification (a G1 input).
- **Bar:** exact match ≥ 90% and label accuracy ≥ 98%; no single-type document routed to a wrong type.
- **Special cases:**
  - 16 gets both office_visit and lab_results.
  - 21 (insurance letter) lands in the human queue.
  - 11 (marrow report with IHC inside) is bone_marrow only.
  - 20 (records bundle) is full_medical_records.
  - 31 (SpectraCell photo): Tesseract reads about 600 characters. A miss there is a G1 signal.
- The same documents go into the classifier test set with Expected set to `expected_types`, for
  comparing prompt versions in the UI.

## Phase 3: routing

| Routed type | Extractor | Documents |
|---|---|---|
| lab_results | lab_report | 01, 02, 03, 16, 22, 23–30 (originals and scans), 31 |
| fish, cytogenetics, gep, mrd, bone_marrow | genetics_report | 04, 05, 08, 09, 11 |
| ngs | ngs_report | 06, 07 |
| office_visit | office visit (staging only) | 15, 16 |
| imaging, cytometry, IHC, records, consent, directive | none (G2) | 10, 12–14, 17, 18, 19, 20 |

`score.py` flags three cases:
- routing that differs from what the expected types imply;
- an extractor routed but producing 0 facts;
- facts from an extractor that wasn't routed.

It also lists expected types that have no extractor.

The review UI, for a classified document with no extractor, should say there is no extractor for the
type, not show an empty list.

## Phase 4: extraction quality (extractor test sets)

- **Test sets:**
  - `lab_report`: all lab documents; each scan gets the same Expected as its text twin.
  - `genetics_report`: 04, 05, 08, 09, 11.
  - `ngs_report`: 06, 07.
- **Gold:** Extract the text version, then **Set from extraction**, then correct it against `key_facts`.
- **Record:**
  - precision, recall, F1 and field accuracy;
  - **twin gap**, F1 of the text version minus F1 of its scan. Both read the image, so the gap is the
    model's reading of a degraded image;
  - **snippet located**, the share of facts whose snippet is in the parsed text (`snippet_in_text`), per
    text document and per scan. On scans it depends on OCR quality (a G1 input).

| Check | Documents | Pass when |
|---|---|---|
| Dated series | 03, 25 | One fact per date or time, not one per test |
| Censored values | 23 (`< 5`), 24 (`<= 4.0`) | Kept as written, not coerced |
| Historical dates | 08, 17 (2023) | Not shifted to the upload date |
| Verbatim source text | 05 (ISCN), 06 and 07 (HGVS) | Exact; no normalising of `*_source_value` |
| Negative findings | 04 (FISH "not detected") | Kept as facts, not dropped |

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
- The G1 measurement and a decision on whether to switch.
- Issues for G1 (if switching), G2 (#32), G3, and anything Phases 1–6 find.

**Cost per run:** 39 classifications plus about 31 routed extractions, about 70 LLM calls. The G1
measurement adds about 8 calls, once.

**Order:**
1. Phases 1–3.
2. The G1 measurement. A switch means re-running Phases 1–2 with a new tag.
3. Phases 4–7.

**Inputs:**
- A staging refresh token in `test-corpus/.refresh`.
- A Gemini key for the G1 measurement.
