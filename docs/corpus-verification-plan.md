# Corpus verification plan

**Goal:** run the 39 documents in `test-corpus/` through staging, compare every pipeline stage with
`test-corpus/manifest.json`, and save a scorecard as the baseline for later prompt and code changes.

## Gaps the code already predicts

| # | Gap | Effect on the corpus |
|---|---|---|
| G1 | Parsing (markitdown) doesn't run OCR. An image-only document parses to no text, goes straight to the human queue, and is never auto-classified. Classification reads only the parsed text, so "Classify now" doesn't help either. | **15 of 39** never auto-classify: 02, 07, 09, 11, 19, 22, the four twin scans (23–26), the vendor scans (27–30) and the photo (31). |
| G2 | No extractor covers imaging, cytometry, immunohistochemistry, full medical records, consent or advance directive. | 10, 12, 13, 14, 17, 18, 19 and 20 classify but produce no facts (#32). The office-visit extractor exists on staging only. |
| G3 | The classifier test set can't score scans until G1 is fixed. Extractor test sets can, because extraction reads the original image. | The twin comparison works for extraction only. |

## Phase 0: setup and tooling

- **Patients:** map the five fictional patients to staging test patients (or all to one). Duplicate
  detection is per patient; the twins have different bytes, so they don't collide.
- **`test-corpus/load.py`:** upload every file through the API with its patient ref, and poll each job
  to completion. Record document ID, status, routed types, extracted facts and geometry status in
  `results.json`. It authenticates with a `CDEW_TOKEN` the operator supplies.
- **`test-corpus/score.py`:** compare `results.json` with the manifest and write a Markdown scorecard
  covering the phases below.
- Record what ran: the classifier and extractor version IDs and the LLM model.

## Phase 1: ingest and parse

- All 39 upload. Uploading the same file again for the same patient creates no new job.
- **Expected:** the 24 documents with text (PDF, DOCX, XLSX, TXT, MD) parse; the 15 image-only
  documents land in the human queue (G1); nothing ends in parse failure.
- **Per format:** XLSX keeps the dated rows; DOCX and Markdown keep their tables.

## Phase 2: classification (the 24 text documents)

- Load them into the classifier test set with Expected set to `expected_types`, then Extract.
- **Proposed bar:** exact match at least 90%; label accuracy at least 98%; no single-type document
  routed to a wrong type.
- **Special cases:**
  - 16 gets both office_visit and lab_results.
  - 21 (insurance letter) lands in the human queue.
  - 11 (marrow report with IHC inside) is bone_marrow only.
  - 20 (records bundle) is full_medical_records.

## Phase 3: routing

| Routed type | Extractor | Documents |
|---|---|---|
| lab_results | lab_report | 01, 03, 16, 23–30 (originals) |
| fish, cytogenetics, gep, mrd, bone_marrow | genetics_report | 04, 05, 08 (09 and 11 only after G1) |
| ngs | ngs_report | 06 (07 only after G1) |
| office_visit | office visit (staging only) | 15, 16 |
| imaging, cytometry, IHC, records, consent, directive | none | 10, 12–14, 17, 18, 20 |

Confirm what the review UI shows for a classified document with no extractor. It should say there is no
extractor for the type, not just show an empty list.

## Phase 4: extraction quality (extractor test sets)

- **Test sets:** `lab_report` (all lab documents; each twin scan gets the same Expected as its text
  version), `genetics_report` (04, 05, 08, 09, 11), `ngs_report` (06, 07).
- **Gold:** Extract the text version, then **Set from extraction** and correct it against `key_facts`.
- **Record:** precision, recall, F1, field accuracy, grounded, and the **twin gap** (F1 of the text
  version minus F1 of its scan).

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
| Scans and photos | Boxes from Tesseract; on 31, missing boxes are expected |
| TXT, MD, DOCX, XLSX | No overlay; the plain document view with snippet highlighting |

Spot-check five documents: each box sits on the row that carries the fact's value (#131).

## Phase 6: review flow

On 01, 16 and 06, correct one fact and approve. Confirm the edits persist and a re-run doesn't duplicate
rows.

## Phase 7: baseline

Save the scorecard as `test-corpus/baselines/<date>.md`, plus a JSON copy. Re-run `load.py` and
`score.py` after any prompt or extractor publish and compare against the baseline.

## Deliverables

- `load.py` and `score.py`, and the first baseline scorecard.
- Issues for every confirmed gap: G1 (likely OCR at parse through the existing Tesseract engine chain),
  G2 (#32), and anything Phases 1–6 turn up.

**Cost:** one LLM classification per text document plus one extraction per routed extractor, about 60
calls per full run.

**Order:** Phase 0, then Phases 1–3 (cheap; they confirm G1 and G2), then fix G1, which unblocks 15
documents, then Phases 4–7.
