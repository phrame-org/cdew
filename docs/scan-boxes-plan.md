# Fact boxes on scans and photos: plan

**Goal:** a reviewer opening a scan or a photo in the Document view sees each fact boxed on its
source row, name through value. There are four options to get there. We try them one at a time and
measure each the same way, then keep what works best. This plan covers measuring (step 0) and the
first option (step 1). The others are planned once step 1 is measured.

**Status (2026-12-18):** step 1 is done and live on staging. All 245 corpus facts with a known
position are boxed right, up from 82. Options 3 and 4 aren't needed for these documents (see *Later
steps*). Every rule was tuned on this synthetic corpus, so the next check is a handful of real
scans.

## Where we are (2026-12-17, run r3 on staging)

Geometry for a scan or photo comes from Tesseract (`documents/geometry/engines.py`). A fact's box
comes from `documents/geometry/mapping.py`, which works in these steps:

1. Find the fact's name in a row of OCR words.
2. Box that row's words from the name through the value, units and range.
3. If no row matches, fall back to the quoted text (the snippet).

On the corpus's 15 scans and photos, 256 facts. These counts are from staging's own geometry; the
step 0 baseline below reruns Tesseract locally and boxes 239.

| | Facts |
|---|---|
| Get a box | 232 |
| Box includes a word matching the fact's value | 113 |
| Photo 31: box / box with value | 5 / 0 of 13 |

The boxes on scans matter more than on text documents. On scans the extractor reads the image
itself, and most facts' quotes aren't in the parsed text (`grounding = image`, offsets `0, 0`), so
the Text view can't highlight them. The box is the reviewer's only pointer to the source.

**Why boxes fail** (seen on page images with the boxes drawn on):

- **Tesseract can't read the page.** On photo 31 it read 81 words: none of the result values or
  units, and few test names. 8 of 13 facts get no box. Its `--psm 6` mode reads 25 of 26 expected
  words on that photo. Across all 15 documents, though, it only takes boxes with their value from
  113 to about 124, and some documents get worse.
- **Tilt splits rows.** `_rows` groups words by height on the page, within half a word's height.
  On a page tilted 2–3°, a row's name on the left and its value on the right fall into different
  groups, so the box stops at the name.
- **Values Tesseract can't see.** Document 29 prints its results as white text on dark bars.
  Tesseract doesn't read them and boxes bits of the bar instead.
- **A passing mention wins.** On photo 31, Estrone (E1) is boxed on the footnote "Estrone (E1)
  performed at Sonic Reference Laboratory…", because its own row was never found.

## Step 0: a way to tell right boxes from wrong ones

Today's numbers only say whether a box exists. They can't tell a right box from a wrong one: the
Estrone footnote box counts as boxed. Each later step needs a true answer to compare against.

- **Where the true positions come from.** Every corpus scan or photo is a clean PDF that was
  rendered, then tilted, blurred and saved as an image (`generate.py: scanify`).
  - Documents 23–30 have their clean twin in the corpus.
  - Photo 31 is a photo of document 30's second page, its results page.
  - For 02, 07, 09, 11, 19 and 22, `build_pdf(doc)` rebuilds the clean PDF.

  The clean PDF's text layer gives exact word positions. The script works out each scan page's
  rotation, scale and offset from words found in both versions, then carries each fact's true
  position onto the scan.
- **What counts as a fact's true position.**
  - For a lab-style row: the test name, and the nearest word right of it on its line that is the
    result value. A numeric value has to match as a number, so a unit or a word of the result's
    text ("Below range") can't stand in for it.
  - For a prose fact (consent, proxy): the quoted text.

  A fact found nowhere is counted as *no truth* and not scored. A fact found only on a page that
  didn't line up is counted as *unregistered*, with a warning.
- **Checked once by hand.** The true positions are drawn on every page and checked by eye before
  any score is trusted.
- **The script,** `test-corpus/geometry_eval.py`, runs locally: the same Tesseract and the real
  matching code, against a snapshot of staging's facts. No API cost, and staging isn't touched. For
  each document and in total, it counts facts whose box is:

  | Verdict | Meaning |
  |---|---|
  | right | covers the name and the value, or the quoted text |
  | partial | covers or touches only part of them: most boxes today cover the name only |
  | wrong | touches none of them |
  | none | no box |

  It also writes each page with the boxes and the true positions drawn on, to a directory given on
  the command line.

### Baseline (2026-12-17, run r3 facts, Tesseract 5.5.1)

Every scan page with facts lined up with its clean original, with at least 41 distinct words
agreeing. Only the cover page of document 30, which has no facts, didn't. The true positions were
checked by eye on documents 07, 19, 27, 29 and 31.

| Document | Facts | Right | Partial | Wrong | None | No truth |
|---|---|---|---|---|---|---|
| 02 SPEP scan | 14 | 7 | 6 | 0 | 1 | 0 |
| 07 NGS scan | 11 | 3 | 3 | 4 | 0 | 1 |
| 09 MRD photo | 5 | 4 | 0 | 0 | 1 | 0 |
| 11 bone marrow scan | 20 | 10 | 9 | 1 | 0 | 0 |
| 19 proxy scan | 5 | 2 | 1 | 2 | 0 | 0 |
| 22 CBC photo | 6 | 6 | 0 | 0 | 0 | 0 |
| 23 hormones scan | 14 | 8 | 6 | 0 | 0 | 0 |
| 24 male panel scan | 12 | 8 | 1 | 1 | 2 | 0 |
| 25 cortisol scan | 18 | 8 | 5 | 1 | 4 | 0 |
| 26 metabolic scan | 15 | 14 | 0 | 0 | 1 | 0 |
| 27 DUTCH scan | 61 | 3 | 48 | 2 | 0 | 8 |
| 28 ZRT blood scan | 23 | 1 | 17 | 4 | 0 | 1 |
| 29 ZRT serum scan | 26 | 4 | 20 | 1 | 0 | 1 |
| 30 SpectraCell scan | 13 | 4 | 9 | 0 | 0 | 0 |
| 31 SpectraCell photo | 13 | 0 | 4 | 1 | 8 | 0 |
| **Total** | **256** | **82** | **129** | **17** | **17** | **11** |

**Right: 82 of 245 (33.5%).** Partial boxes, nearly all name-only, outnumber right ones; that is
step 1's main target.

Other findings:
- On 27 (DUTCH), the result's text ("Below luteal range") sits between the name and the value.
  The box stops at that text, so 48 of its facts are partial.
- The wrong boxes are mostly a fact boxed on a heading that mentions it instead of its own
  sentence. On 07 that's "ATM, BIRC3, BTK, PLCG2" in a heading; on 19 it's the "Health Care Proxy"
  title.
- Scoring is by area, so on 29 a box made of bar-graph fragments that happens to cover the value
  counts as right.

## Step 1: find boxes better, one change at a time

Each change is a separate commit. After each one we compare the scores and the drawn pages before
the next. Anything that doesn't help is dropped.

| | Change | Fixes | Where |
|---|---|---|---|
| 1a | **Tesseract mode and image cleanup.** Try `--psm 6` / `--psm 11`, two passes merged, and more contrast for light text. | Photo 31's missing words | `geometry/engines.py` |
| 1b | **Rows that follow the page's tilt.** Measure the tilt from the found words, and group rows along it instead of by height alone. | Rows split on tilted pages | `geometry/mapping.py` |
| 1c | **Box the whole row, name to value.** If the value wasn't read, extend the box to where the row's value column ends, taken from the neighbouring rows. On a tilted page, draw the box as a few short boxes along the slope so it doesn't cover the next row. | Name-only boxes | `mapping.py` |
| 1d | **Allow OCR typos.** A one-letter mistake or a look-alike (`l`/`1`, `O`/`0`) in a name still matches. | Facts missed over one misread letter | `mapping.py` |
| 1e | **Prefer a table row over a passing mention,** only if that's still a problem after 1b–1d. | Boxes in the wrong place | `mapping.py` |

### Results

Scored with `test-corpus/geometry_eval.py` on the r3 facts (245 with a known position).

| Step | Right | Partial | Wrong | None | Kept |
|---|---|---|---|---|---|
| Baseline | 82 | 129 | 17 | 17 | |
| 1a: two Tesseract passes, merged | 113 | 106 | 17 | 9 | yes |
| 1b: rows that follow the page's tilt | 178 | 45 | 16 | 6 | yes |
| 1c-i: the box reaches the fact's own value (+ merge fix) | 201 | 28 | 11 | 5 | yes |
| 1c-ii: gaps between a row's words filled (+ #156 review fixes) | 218 | 11 | 11 | 5 | yes |
| 1d: name variants (+ #157 review fixes) | 222 | 13 | 10 | 0 | yes |
| *rescored word by word (see 1e)* | *226* | *9* | *10* | *0* | |
| 1e: the quote picks the row; quotes across lines | 238 | 5 | 2 | 0 | yes |
| OCR look-alikes (#159), table cells (#161, #162) | 238 | 5 | 2 | 0 | yes |
| *row truth only for short values (see 1f)* | *240* | *5* | *0* | *0* | |
| 1f: label over value, value column, leading number | **245** | 0 | 0 | 0 | yes |

**1a.** The Tesseract variants scored:

| Variant | Right | Partial | Wrong | None |
|---|---|---|---|---|
| default layout (`--psm 3`), today | 82 | 129 | 17 | 17 |
| `--psm 4` | 87 | 116 | 20 | 22 |
| `--psm 6` | 109 | 97 | 23 | 16 |
| `--psm 11` | 102 | 110 | 22 | 11 |
| **`--psm 3` + `--psm 11`, merged** | **113** | 106 | 17 | **9** |
| `--psm 3` + `--psm 6`, merged | 111 | 108 | 15 | 11 |
| `--psm 6` + `--psm 11`, merged | 112 | 105 | 17 | 11 |
| `--psm 3` + `--psm 11`, gray and autocontrast | 107 | 108 | 20 | 10 |
| `--psm 3` + `--psm 11` + an inverted pass | 113 | 103 | 18 | 11 |

Kept: `--psm 3` + `--psm 11`, merged (`GEOMETRY_TESSERACT_PASSES`). The sparse-text pass finds a
table's isolated values that the layout pass drops. When both passes read the same word, it is kept
once, as the more confident reading.

What it means for the documents:
- **Better:** 27 (3 → 13), 28 (1 → 12) and 29 (4 → 9).
- **Cost:** it doubles OCR time (DUTCH, 11 pages: about 11 s → 22 s). Geometry is computed in the
  background when a reviewer opens the Document view, so this costs time, not a blocked page.
- **Still wrong on tilted pages:**
  - Photo 31 stays at 0 right.
  - 22 drops 6 → 4: the extra words get pulled into the wrong row on its tilted page, so WBC's box
    reaches the header row. That's 1b's job.
- **Not worth it:** image cleanup (gray and autocontrast) and the inverted pass for white-on-dark
  text.

**1b.** `mapping._page_slope` measures each page's tilt, and `_rows` groups words at the height they
would have on a level page.
- **How the tilt is measured.** Each word is chained to the next word on its line. A straight line
  is fitted through each run of 3 or more words, and the page's tilt is the median of those slopes.
  Fitting over a whole run averages out OCR's word-to-word height jitter; a first try with one slope
  per pair of neighbouring words was thrown off by it.
- **When it isn't used.** Fewer than 3 runs, or a tilt steeper than about 6°, and the page is taken
  as level.

What it means for the documents:
- **Fixed tilted pages:**
  - Photo 31: 0 → 12 of 13.
  - Photo 22: back to 6 of 6.
  - 23: 9 → 14.
  - 25: 8 → 15.
  - 27: 13 → 37.

  Each row is now boxed from its name through value, units and range. On 31 the row also takes in
  the bar graph's axis numbers, which sit on the row.
- **Still partial:** mostly
  - 29's white-on-dark values (13), which Tesseract doesn't read: 1c's job;
  - 27 and 28's rows, where the box still stops before the value (11 and 9).

**1c.** The 45 boxes still partial after 1b, by cause (`why_partial`, a one-off script):

| Cause | Facts |
|---|---|
| The value was read and is in the name's row, but the box stops before it | 17 |
| OCR didn't read the value | 18 |
| Prose facts, or a box on another row or mention (left to 1e) | 26 |

- **1c-i: the box reaches the fact's value.**
  - **The stopping rule.** `_data_segment` ended the box at the first long word after a number,
    and a digit in the name counted as that number ("Estrone (E1)", "2-OH-E1"). On the DUTCH
    report that stopped the box at "luteal" in "High end of luteal range", before the result.
    The name's words no longer count. The box reaches the fact's own value when at most 6 words
    (`_MAX_BETWEEN`) separate the name from it; more than that is a sentence.
  - **Numbers inside words.** Only a token that *is* a number matches the value now. "B5" in a
    paragraph ("vitamins C and B5") had matched Progesterone's 5 and pulled its box onto that
    paragraph. The scoring script had the same flaw and scored that box right; both are fixed.
  - **Merge fix.** The #154 review rule "a reading replaces a word only when about as wide" kept
    the layout pass's guess "cenatbesceleced" (confidence 0). The sparse pass had read the same
    spot as "clonotypes" and "detected" (91 and 96), so photo 09's "residual myeloma clonotypes"
    lost its box. Several later words inside a kept word now replace it when it is a guess
    (confidence below 50); inside a confident word they're still dropped as fragments.
- **1c-ii: gaps filled** (`_gap_pieces`). The box now runs as one band from the name to the row's
  last word.
  - **Filling:** gaps between words wider than 0.012 and up to 0.35 are filled with pieces at most
    0.02 wide. The review UI already bridges narrower gaps, and a wider gap is more likely a gutter
    between columns.
  - **Tilt:** each piece's top and bottom are interpolated between the words it joins, so the band
    follows a tilted row.
  - **What it covers:** whatever OCR didn't read in between, most often a result printed white on
    a dark bar (28, 29).
  - **In the review UI** (`review/bands.ts`, replacing `mergeRects`), a fact's boxes are drawn as
    one band per line of text. Boxes chain into a line when each touches the line's last box and
    overlaps it vertically, so the lines of a wrapped quote stay apart. Each band's top and bottom
    follow the line's fitted slope.
    - **Before:** merged level boxes stepped along a tilted row and could reach into the next row
      (seen on DUTCH, `/review/124`).
    - **Now:** photo 31 and DUTCH both draw about one band per fact, each on its own row.
- **Review fixes (#156):**
  - A value with a flag or unit glued on ("105H", "140mmol/L") is a number again.
  - A one-letter flag ("15 H") is not a value word, so an "H" in a sentence no longer passes for
    FSH's value.
  - A guess is replaced only by later words that lie within it and cover 80% of its width.
  - A word found inside a confident joined token ("95" in "Glucose:95") stays as a new word, and a
    box can start at a token that begins with the name ("Glucose:95").

What it means for the documents:
- **Now all right:** 02 is 14 of 14, 27 (DUTCH) 52 of 53, 28 19 of 22, 29 20 of 25, and 30 and
  photo 31 13 of 13 each.
- **Left:** 11 partial and 11 wrong:
  - mostly prose facts (07, 19), whose quoted text spans several lines;
  - boxes on a mention instead of the row: 1e's job;
  - a few labels with their value on the line below (Height, Waist and Weight on 29).

**1d: name variants** (`mapping._name_variants`). This step was planned as OCR typos. The data
showed something else: the 5 facts with no box all have a bracketed abbreviation or qualifier that
the report prints differently, or a name that wraps in its cell.

| Extracted name | On the page |
|---|---|
| "Melatonin (6-OHMS)" | "Melatonin" |
| "LDL cholesterol (calculated)" | "LDL cholesterol" / "(calculated)", wrapped |
| "Luteinizing hormone (LH)" | "Luteinizing hormone" / "(LH)", wrapped |
| "Follicle stimulating hormone (FSH)" | "Follicle stimulating" / "hormone (FSH)", wrapped |

A row must contain every word of the name, so none of these were found. Now the name is tried in
these forms:
1. the full name;
2. without the bracket;
3. the abbreviation alone: capital letters only, at most 12 letters and digits;
4. its first two words, when it has three or more (a wrapped cell's first line).

Rows found by every form compete together. A row holding the fact's value wins, then the more
specific form. A row found only by the two-word prefix must hold the value, since other tests can
start the same way ("Thyroid stimulating immunoglobulin" for "Thyroid stimulating hormone"). These
last rules came from the #157 review.

Only word-like words count, so a lone "+" that OCR may not read is skipped. A bracket holding a
qualifier or unit ("Calculated", "mg/dL") is not taken as an abbreviation.

All 5 are now boxed. Two of them score as partial even though they're boxed on the right row: the
true name includes the wrapped second line, which the box doesn't reach.

**1e: the fact's quote.** Every fact carries the text it was read from (its snippet), but boxes
used it only as a last resort, as an exact run of words. The 17 facts scored by their quote, plus 3
wrong rows, needed it:
- **The quote picks the row** (`record_to_bbox`). Among rows that tie on holding the fact's value,
  the one sharing the most words with the quote wins. That chooses "No variants detected in ATM,
  BIRC3…" over the heading "Targeted sequencing (…, ATM, BIRC3 …)", and the quoted timepoint out of
  four "Free cortisol" rows.
- **The box runs on to the quote's last word** (`_through_quote`). A variant row's box stopped
  before "Pathogenic", a long word after numbers, though the extractor quoted the whole row.
- **Tolerant quote match** (`_quote_run`). The quote's words are found in order on one page and may
  run across lines. Up to 3 other words may sit between two of them, such as the next label in
  "Height Waist / 5 ft 8 in". At least 80% of the quote's words must be found, so a few may be
  misread. When this run covers at least 25% more of the quote than the best row's box does, the
  box is the run: a sentence, or a label over its value. A run's gaps are filled only between
  consecutive words on the same line.

**Review fixes (#158).**
- **Following the quote:** a row's box follows the quote's words in order, both ways, with at most 3
  other words between two of them, and stops at a gutter. It no longer runs on to any later word
  the quote holds, which could be a far "in" or a unit in another column. It also starts where the
  quote starts ("No variants detected in ATM, …").
- **Common words:** the words a row shares with the quote are counted over the fact's segment
  only, leaving out common words ("in", "the", "of").
- **Speed:** the tolerant search runs only when it could do clearly better than the row, and its
  word index is built once per document. 30 pages of 600 words with 300 facts take about 4 s, in
  the worst case of common words everywhere.
- **OCR merge:** a word with no first-pass word on its line now goes before the nearest word below
  it in its column, not at the end of the page.

**Scoring change.** A name or quote that wraps onto a second line was scored against one rectangle
around both lines. A box over the words themselves couldn't fill that rectangle, so wrapped names
(LDL, metabolized cortisol) and multi-line sentences (19) scored as partial even when boxed
correctly. Now they are judged word by word: a name needs half its words covered, a quote 70%.
`dev` rescored this way is 226 right (the italic row above), against which 1e's 238 compares.

After 1e, 7 were left: the Waist and Weight labels in the ZRT reports' label grid (28, 29), two
symptom-chart rows on 29, and one sentence on 19.

**Found on staging after 1e** (DUTCH, `/review/124`), none of them in the score:
- **OCR look-alikes (#159).** OCR read "2-OH" as "2-0H", so the ratio row's box left "2-OH" out.
  Names and quotes are now compared with look-alikes folded (0/O, 1/l/I, 5/S, 8/B), but only words
  that contain a letter, so numbers stay numbers. A name word of 1–2 characters must be a whole
  word of a token.
- **Tilted bands in the review UI (#160).** See 1c-ii.
- **Table cells (#161).** "Patient Percentages 2-OH / 4-OH / 16-OH" are cells of a pie chart's
  legend. The label "Patient / Percentages" wraps on the left, and the headers ("■2-OH", read as
  "Mi20H") sit above the values. No row holds a whole name, so they had no box.
  - `_table_cell` finds the fact's number, then each name word nearest to it, in its row to the
    left or up to 0.06 above in its column.
  - Words are matched on letters and digits only, with at most 2 letters of swatch noise in front.
  - An exact quote beats the cell, and the cell beats a quote run that spans other values.
- **Cell gaps (#162).** A cell's box fills a gap only where no other word sits in it. That keeps it
  off the row's other cells.

**1f: the last misses.**
- **Label over its value** ("Waist" / "30 in" in a label grid). A row held the name ("Height
  Waist") but not the value, so the row won. Now, when the best row lacks the fact's value, a table
  cell holding it wins.
  - The cell also takes in the value's unit or flag right after it ("30 in"; "155 Ib", the "lb"
    misread).
  - A cell's value is a number. A word value of at most 2 words ("Negative" under "HIV screen") is
    looked for only when no row holds the name at all; next to a row with the name, it is prose
    ("son" of a proxy's alternate agent). A word value anchors on its first word ("Not" of "Not
    detected").
  - A value on a different row from its name words must sit right under or over one of them, as
    in a label grid or under a column header.
  - When a row lacks the value, an exact quote (3+ words, on the row's or the cell's page) and a
    quote run holding no other value still beat the cell.
- **Value column** (`_to_value_column`). OCR missed "40%" and "38%" on the ZRT symptom chart. When a
  kept row of a numeric fact has no number after its name (the name's own numbers don't count), its
  box runs on into the value column of the rows around it (up to 2 above and below). Only rows that
  start where the fact's row starts count, i.e. the same table. The column's place is their median,
  and its height follows their tilt.
- **The value's number.** `_fact_values` used to run every digit of a value's text together: "5 ft
  8 in" became 58, and "0 per 1,104,321 cells" became 1104321. It now takes the number the text
  starts with, or else the first one in it ("VAF 18%"). It skips the start of a date, ratio or
  titer ("03/04/2019", "1:160").
- **Scoring change.** A fact counts as a row (name and value) only when its value is a number or at
  most 3 words. A sentence-long value's words recur around the name, so the script took the next
  sentence's "I" as the value of "I do not want … mechanical ventilation". Rescored this way, the
  code before 1f has 240 right (the italic row).

### Shipping step 1

- **PRs.** Each step shipped as its own PR, with tests for each rule. The tests use made-up word
  positions, as `geometry_engine_tests.py` does.

  | Steps | PRs |
  |---|---|
  | 1a and 1b | #154 |
  | 1c | #156 |
  | 1d | #157 |
  | 1e | #158 |
  | OCR look-alikes | #159 |
  | Tilted bands | #160 |
  | Table cells | #161, #162 |
  | 1f | #165 |

  The `recompute_geometry` command shipped in #155.
- **Existing facts keep their old boxes** until those boxes are recomputed. Geometry is cached once
  a reviewer opens the Document view. `manage.py recompute_geometry` refreshes it:
  - `--doc ID …` or `--all` (every document with geometry) reruns OCR, which 1a needs, then
    re-maps the boxes;
  - `--remap-only` re-maps the boxes from the stored words, which is enough for a mapping-only
    change like 1b–1e.

  On staging, run it over `render ssh`. A one-off Render job won't do: it can't see the persistent
  disk that holds the originals.
- **Checked on staging** with photo 31 (`/review/128`), DUTCH (`/review/124`, all 61 facts boxed)
  and document 29.

Staging's Tesseract comes from Debian and may be a different version from a local one (5.5.1 here),
so the scores on staging can differ a little from the local ones.

## Later steps

Each is measured with the step 0 script, so all four options compare the same way. With step 1 at
245 of 245 on the corpus, options 3 and 4 aren't needed for these documents. They come back if real
scans show Tesseract can't read what reviewers need.

Open follow-ups in the review UI: #163 (merge a fact's overlapping boxes into one outline) and #164
(zoom in the Document view).

2. **Tesseract tuning on its own:** folded into 1a.
3. **Google Document AI.** Its OCR is much stronger on photos, tables and white-on-dark text, and it
   returns words in the same format as Tesseract (`geometry/docai.py`). To try it:
   - Put `docai` before `tesseract` in `GEOMETRY_ENGINES`. Tesseract handles every scan, so today
     Document AI never runs.
   - Set `DOCAI_ENABLED` and a processor id.
   - It sends PHI to Google: the processor (`ht-phr`) is configured as covered by a BAA, but whether
     staging may use it has to be decided first.
4. **Boxes from the extraction model.** The model that already reads the scan returns a box for each
   fact, with no OCR involved. How precise its boxes are on a dense table is unknown, so this starts
   as a trial on the corpus.
