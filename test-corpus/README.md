# Synthetic test corpus

39 clinical documents, 35 generated plus 4 vendor sample reports, named `NN_description.ext`, with a
`_scan` suffix on a scanned twin, for exercising CDEW end to end: upload, parse, geometry, classify, extract and review,
plus test sets. **Every patient, clinician, facility, ID and value is fictional.** Each page carries a
"SYNTHETIC TEST DOCUMENT" footer, so this corpus is safe for staging (synthetic data only until the BAA, #102).

Regenerate with `uv run test-corpus/generate.py`. The output is deterministic: scans use a fixed seed.
`manifest.json` lists, for each file, the expected classifier types and the key facts to check.

## Patients

| Key | Name | MRN | Disease |
|---|---|---|---|
| P1 | Marta Kovacs | SYN-100231 | multiple myeloma |
| P2 | Diane Okafor | SYN-100458 | breast cancer |
| P3 | Robert Lindqvist | SYN-100772 | CLL |
| P4 | Samuel Ortega | SYN-100915 | follicular lymphoma |
| P5 | Henry Baptiste | SYN-101104 | mantle cell lymphoma |

## Documents

| File | Format | Patient | Expected types | What it exercises |
|---|---|---|---|---|
| 01_lab_cbc_cmp.pdf | PDF (text) | P1 | lab_results | pdf_text geometry; flagged lab table |
| 02_lab_spep_flc_scan.png | PNG scan | P1 | lab_results | Tesseract OCR; SPEP, free light chains |
| 03_lab_tumor_marker_trend.xlsx | XLSX | P2 | lab_results | dated series (one fact per date) |
| 04_fish_myeloma_panel.pdf | PDF (text) | P1 | fish | positive and negative FISH findings |
| 05_karyotype_cll.docx | DOCX | P3 | cytogenetics | ISCN karyotype verbatim |
| 06_ngs_breast_panel.pdf | PDF (text) | P2 | ngs | genomic_variant: HGVS, VAF, tier |
| 07_ngs_cll_ighv_scan.pdf | PDF scan, 2 pp | P3 | ngs | multi-page OCR; IGHV and variants |
| 08_gep_recurrence_score.pdf | PDF (text) | P2 | gep | historical (2023) dates |
| 09_mrd_ngs_photo.jpg | JPG photo | P1 | mrd | skewed, tinted phone photo |
| 10_flow_cytometry_cll.pdf | PDF (text) | P3 | cytometry | qualitative marker table |
| 11_bone_marrow_biopsy_scan.pdf | PDF scan, 2 pp | P1 | bone_marrow | IHC inside a marrow report |
| 12_pet_ct_follicular.pdf | PDF (text) | P4 | imaging | sizes and SUVmax |
| 13_mammogram_report.txt | TXT | P2 | imaging | no geometry (plain view) |
| 14_whole_body_ct_myeloma.md | Markdown | P1 | imaging | findings table |
| 15_progress_note_mcl.docx | DOCX | P5 | office_visit | conditions, drugs, observations |
| 16_office_visit_breast_with_labs.pdf | PDF (text) | P2 | office_visit, lab_results | **multi-label** routing |
| 17_ihc_breast_biomarkers.pdf | PDF (text) | P2 | immunohistochemistry | ER/PR/HER2/Ki-67 |
| 18_consent_chemoimmunotherapy.pdf | PDF (text) | P4 | consent | classifies, few facts |
| 19_health_care_proxy_scan.png | PNG scan | P5 | advance_directive | scanned directive |
| 20_medical_records_bundle.pdf | PDF (text), 5 pp | P4 | full_medical_records | many encounters and dates |
| 21_insurance_prior_auth_letter.md | Markdown | P2 | *(none)* | **human-classification queue** |
| 22_cbc_ldh_photo.jpg | JPG photo | P5 | lab_results | OCR + geometry on a skewed image |
| 23_serum_hormones_thyroid.pdf (+ `_scan.pdf`) | PDF (text) + scanned twin | P2 | lab_results | borderless vendor-style table; `< 5` censored value |
| 24_male_hormone_panel.pdf (+ `_scan.pdf`) | PDF (text) + scanned twin | P5 | lab_results | long hormone panel; `<=` ranges |
| 25_urine_hormones_cortisol_rhythm.pdf (+ `_scan.pdf`) | PDF (text), 2 pp + scanned twin | P4 | lab_results | same test at 4 times in one day |
| 26_metabolic_vitamin_panel.pdf (+ `_scan.pdf`) | PDF (text) + scanned twin | P3 | lab_results | lipids, HbA1c, vitamins; one-sided ranges |
| 27_vendor_dutch_complete.pdf (+ `_scan.pdf`) | vendor PDF, 11 pp + scan | vendor | lab_results | dense tables and charts |
| 28_vendor_zrt_blood_profile.pdf (+ `_scan.pdf`) | vendor PDF, 5 pp + scan | vendor | lab_results | results page + age-range graphs |
| 29_vendor_zrt_serum_advanced.pdf (+ `_scan.pdf`) | vendor PDF, 5 pp + scan | vendor | lab_results | serum hormones, thyroid, ferritin |
| 30_vendor_spectracell_male_hormone.pdf (+ `_scan.pdf`) | vendor PDF, 4 pp + scan | vendor | lab_results | results in bar-graph rows, SAMPLE watermark |
| 31_vendor_spectracell_male_hormone_photo.jpg | JPG photo | vendor | lab_results | hardest case: Tesseract can't read the results |

### Scanned twins

Documents 23–26 each come as a text-layer PDF plus a `_scan.pdf` with **identical content**. Put both in an
extractor's test set with the **same Expected**. The gap in precision and recall between a document and its
twin is the cost of OCR. Typical slips seen locally: `1.8` read as `18`, and `4.6 - 22.4` read as `46-224`.

### Vendor sample reports

`27`–`30_vendor_*.pdf` (without `_scan`) are public vendor sample reports (DUTCH, ZRT, SpectraCell) with
placeholder patients ("Female Sample Report", "Jon Doe"), renamed to the corpus scheme. They are added by
hand, not generated. Their `_scan.pdf` twins and the photo (31) are generated from them, so, as with 23–26, a
report and its scan share one Expected. They carry the vendors' branding and
copyright, so decide whether they belong in the repo before committing them. `generate.py` skips the vendor
scans when the originals are absent.

Tesseract can't read the SpectraCell results page (30 page 2, and 31) even from the clean original, because
the values sit inside coloured bar-graph rows. Expect missing geometry boxes there; extraction has to rely
on the model reading the image.

Documents about the same patient agree with each other. For example, P1's FISH, bone marrow, labs,
whole-body CT and MRD reports tell one myeloma story, and P2's NGS, IHC, GEP, labs and visit note tell one
breast-cancer story. That makes them useful for per-patient views as well.

## Running it against a deployment

See [`docs/corpus-verification-plan.md`](../docs/corpus-verification-plan.md).

```sh
# refresh token from the SPA (localStorage.cdew_refresh) → test-corpus/.refresh (git-ignored)
uv run test-corpus/load.py --base https://cdew.onrender.com --tag r1   # upload, wait, record
uv run test-corpus/score.py                                             # scorecard for the latest run
```

Runs land in `test-corpus/runs/<stamp>/` (git-ignored): `results.json`, `scorecard.md`, `scorecard.json`.
A new `--tag` uploads fresh documents; reusing one hits dedup and re-reads the earlier results.

### Fact boxes on scans and photos

`geometry_eval.py` scores where the Document view boxes each fact on the 15 scans and photos.
The plan it supports is [`docs/scan-boxes-plan.md`](../docs/scan-boxes-plan.md).

**How it works:**
- **True positions.** Each scan is matched to the clean PDF it was made from, so each fact's true
  position on the scan is known.
- **Boxes under test.** They come from the backend's own Tesseract engine and fact-to-box mapping,
  run locally on the original file.
- **Requirement:** `tesseract` must be installed locally.

```sh
uv run test-corpus/geometry_eval.py fetch test-corpus/runs/<stamp>    # staging's facts → facts.json
uv run test-corpus/geometry_eval.py score test-corpus/runs/<stamp> --out /tmp/boxes [--only 29,31]
```

**Verdicts.** Each fact gets one of these:

| Verdict | Meaning |
|---|---|
| right | The box covers the fact's name (half its words) and value, or 70% of its quoted text's words. Words are judged one by one, so a name or quote that wraps onto a second line is scored fairly. |
| partial | The box covers only one of them, or touches them. |
| wrong | The box is somewhere else. |
| none | No box. |
| no truth | The fact's position on the clean PDF isn't known. Not scored. |
| unregistered | The fact is only on a page that didn't line up with its original. Not scored; the script prints a warning. |

**Pages.** With `--out`, every page is drawn with the true positions in green and the boxes colored
by verdict:
- blue: right;
- orange: partial;
- red: wrong;
- grey: no truth.

**Limitation:** a box is scored by the area it covers. A box made of stray marks that happens to
cover the value counts as right; this happens with the bar graphs in document 29.

## Using it with test sets

- **Classifier:** add the documents to the classifier's test set and set Expected to `expected_types`
  (`[]` for the insurance letter).
- **Extractors:** Extract, then use **Set from extraction** and correct the result against `key_facts`.
  Facts must match exactly to count as correct, so curate Expected from a real extraction rather than
  typing it by hand.
- The scans and photos produce realistic OCR slips (for example `0.9` read as `09`). Expect lower
  precision on those documents than on the text-layer PDFs; that gap is what they are there to measure.
