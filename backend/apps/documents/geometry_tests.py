from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import Identity, Role, RoleAssignment
from apps.documents.geometry.engines import compute
from apps.documents.ingest import ingest_upload


class GeometryBoundaryTests(SimpleTestCase):
    """The geometry boundary — hermetic (test settings point GEOMETRY_OCR_FN at the
    double, so no engine runs). Real engines: geometry_engine_tests.py."""

    def test_double_tokenizes_words_with_normalized_boxes(self):
        r = compute(b"Sodium 140 mmol/L", "text/plain")
        assert r["engine"] == "test"
        assert r["pages"][0]["page"] == 1
        assert [t["text"] for t in r["tokens"]] == ["Sodium", "140", "mmol/L"]
        for t in r["tokens"]:
            assert t["page"] == 1
            assert all(0.0 <= c <= 1.0 for c in t["bbox"])


class GeometryServiceTests(TestCase):
    """execute_geometry (#67) computes + caches geometry via the Doc AI double."""

    def test_execute_geometry_caches_pages_and_tokens(self):
        from apps.documents.geometry.service import execute_geometry
        from apps.documents.models import GeometryStatus

        doc, _ = ingest_upload(SimpleUploadedFile("g.txt", b"Sodium 140 mmol/L", content_type="text/plain"), "GEO")
        geom = execute_geometry(doc.id)
        assert (geom.status, geom.engine) == (GeometryStatus.READY, "test")
        assert [t["text"] for t in geom.tokens] == ["Sodium", "140", "mmol/L"]
        assert geom.pages[0]["page"] == 1
        # idempotent re-compute → same row, still ready
        geom2 = execute_geometry(doc.id)
        assert geom2.id == geom.id and geom2.status == GeometryStatus.READY

    def test_geometry_task_fn(self):
        from apps.pipeline.tasks import geometry_task

        doc, _ = ingest_upload(SimpleUploadedFile("g2.txt", b"Calcium 9.4 mg/dL", content_type="text/plain"), "GEO2")
        r = geometry_task.fn(doc.id)
        assert r["engine"] == "test"
        assert [t["text"] for t in r["tokens"]] == ["Calcium", "9.4", "mg/dL"]


class BboxMappingTests(TestCase):
    """snippet → provenance.bbox mapping (#68)."""

    def test_snippet_to_bbox_contiguous_single_and_missing(self):
        from apps.documents.geometry.mapping import snippet_to_bbox

        tokens = [
            {"page": 1, "text": "Sodium", "bbox": [0.1, 0.1, 0.2, 0.12]},
            {"page": 1, "text": "140", "bbox": [0.25, 0.1, 0.3, 0.12]},
            {"page": 1, "text": "mmol/L", "bbox": [0.35, 0.1, 0.45, 0.12]},
        ]
        assert snippet_to_bbox("Sodium 140", tokens) == {
            "page": 1,
            "rects": [[0.1, 0.1, 0.2, 0.12], [0.25, 0.1, 0.3, 0.12]],
        }
        assert snippet_to_bbox("mmol/L", tokens)["rects"] == [[0.35, 0.1, 0.45, 0.12]]  # single token
        assert snippet_to_bbox("Potassium", tokens) is None  # not present → null

    def test_record_to_bbox_anchors_on_name_and_returns_row_boxes(self):
        """A lab fact maps to its whole row (name·value·range·units), anchored on
        the name, stopping before the descriptive range prose (#68)."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def row(y, *words):
            return [
                {"page": 1, "text": w, "bbox": [round(0.05 + i * 0.09, 5), y, round(0.13 + i * 0.09, 5), y + 0.02]}
                for i, w in enumerate(words)
            ]

        # Two rows; "5" appears on both, but the fact anchors on its name row.
        tokens = row(0.10, "Estradiol", "120", "43-180", "pg", "/", "mL", "Premenopausal", "range")
        tokens += row(0.20, "Progesterone", "5", "3.3-22.5", "ng", "/", "mL")
        rec = SimpleNamespace(
            payload={"test_name": "Estradiol", "value": 5},
            provenance={"snippet": "5", "bbox": None},
        )
        box = record_to_bbox(rec, tokens)
        assert box["page"] == 1
        # Estradiol · 120 · 43-180 · pg · / · mL  (6 boxes) — prose "Premenopausal" excluded.
        assert box["rects"] == [t["bbox"] for t in tokens[:6]]

    def test_record_to_bbox_prefers_data_row_over_prose_mention(self):
        """The name also appears in a summary paragraph (with more digits); the box
        must latch onto the leading-name data row, not the prose (#68)."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def tok(page, x, y, text):
            return {"page": page, "text": text, "bbox": [x, y, x + 0.03, y + 0.012]}

        # p1 data row: name leads at the left margin, carries a value.
        tokens = [tok(1, 0.03, 0.60, "TSH"), tok(1, 0.20, 0.60, "0.2"), tok(1, 0.30, 0.60, "0.5-3.0")]
        # p2 prose: name buried mid-sentence, with more surrounding numbers.
        prose = "Thyroid 1 markers 2 including TSH 3 were 4 within 5 range"
        tokens += [tok(2, 0.05 + i * 0.05, 0.20, w) for i, w in enumerate(prose.split())]
        rec = SimpleNamespace(payload={"test_name": "TSH", "value": 0.2}, provenance={"snippet": "0.2", "bbox": None})
        box = record_to_bbox(rec, tokens)
        assert box["page"] == 1  # the data row, not the p2 prose
        assert [r[0] for r in box["rects"][:3]] == [0.03, 0.20, 0.30]  # TSH · value · range
        assert all(0.06 <= r[0] < r[2] <= 0.30 for r in box["rects"][3:])  # + the gaps between them, filled

    def test_object_typed_fact_anchors_on_its_source_value(self):
        """Object-typed facts (promop alignment P2) name their row in the type's
        primary field — measurement_source_value here — not `test_name`. On OCR
        tokens with table-border noise ("|") the row is still found."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        words = ["|", "Hemoglobin", "|", "13.2", "|", "g/dL", "|", "12.0-15.5", "|"]
        tokens = [{"page": 1, "text": w, "bbox": [round(0.02 + i * 0.08, 5), 0.30, round(0.09 + i * 0.08, 5), 0.32]}
                  for i, w in enumerate(words)]
        rec = SimpleNamespace(
            payload={"measurement_source_value": "Hemoglobin", "value_as_number": 13.2, "unit_source_value": "g/dL"},
            provenance={"snippet": "Hemoglobin 13.2 g/dL 12.0-15.5", "bbox": None},
        )
        box = record_to_bbox(rec, tokens)
        assert box["page"] == 1
        assert [t["text"] for t in tokens if t["bbox"] in box["rects"]][0] == "Hemoglobin"
        assert tokens[3]["bbox"] in box["rects"]  # the value is in the highlighted row

    def test_row_with_the_facts_value_beats_a_leading_prose_mention(self):
        """Staging, Female Blood Profile: the DHEAS fact (47 µg/dL) boxed the page-4
        summary paragraph, which starts a line with "DHEAS" and has numbers, instead
        of the results row on page 1."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def line(page, y, words, x0=0.05, h=0.011):
            return [{"page": page, "text": w, "bbox": [round(x0 + i * 0.07, 5), y, round(x0 + i * 0.07 + 0.06, 5), y + h]}
                    for i, w in enumerate(words)]

        # page 1 results table: label column at x=0.05, DHEAS row carries 47
        table = line(1, 0.40, ["Cortisol", "12.1", "ug/dL"]) + line(1, 0.43, ["DHEAS", "47", "ug/dL", "40-290"])
        # page 1 prose that also leads with DHEAS and carries other numbers
        prose = line(1, 0.10, ["DHEAS", "(blood", "spot)", "is", "low-normal,", "16%", "below", "2017"])
        rec = SimpleNamespace(payload={"measurement_source_value": "DHEAS", "value_as_number": 47,
                                       "unit_source_value": "ug/dL", "value_source_value": "47"},
                              provenance={"snippet": "DHEAS 47", "bbox": None})
        box = record_to_bbox(rec, prose + table)
        assert box["rects"][0] == table[3]["bbox"]  # the DHEAS label in the results row
        assert table[4]["bbox"] in box["rects"]       # …and its value

    def test_dense_paragraph_lines_are_separate_rows(self):
        """OCR boxes jitter in height; lines ~0.014 apart must not chain into one row."""
        from apps.documents.geometry.mapping import _rows

        tokens = []
        for line_no in range(4):
            for i in range(6):
                y = 0.30 + line_no * 0.014 + (0.003 if i % 2 else 0)  # jittered tops
                tokens.append({"page": 1, "text": f"w{line_no}{i}", "bbox": [0.05 + i * 0.1, y, 0.13 + i * 0.1, y + 0.011]})
        rows = _rows(tokens)
        assert [len(r) for _, r in rows] == [6, 6, 6, 6]

    @staticmethod
    def tilted_table(slope):
        """A lab table on a tilted page: four rows of name · unit, then far right
        value · range; each row's y drifts by ``slope`` per x."""
        tokens = []
        for r, (name, value) in enumerate([("Estrone", "9.1"), ("Estradiol", "34"), ("Progesterone", "0.4"),
                                          ("Prolactin", "8.3")]):
            for x, text in [(0.08, name), (0.19, "serum"), (0.30, "pg/mL"),
                            (0.62, value), (0.73, "9"), (0.84, "36")]:
                y = 0.30 + r * 0.035 + slope * x
                tokens.append({"page": 1, "text": text, "bbox": [x, y, x + 0.09, y + 0.012]})
        return tokens

    def test_a_tilted_row_stays_one_row(self):
        """Photo 31: tilted ~2°, a row's value sits lower than its name by more than
        half a line, so grouping by height alone split the name from its value."""
        from apps.documents.geometry.mapping import _page_slope, _rows

        tokens = self.tilted_table(0.03)
        assert abs(_page_slope(tokens) - 0.03) < 1e-6
        rows = _rows(tokens)
        assert [[t["text"] for t in r] for _, r in rows][0] == ["Estrone", "serum", "pg/mL", "9.1", "9", "36"]
        assert [len(r) for _, r in rows] == [6, 6, 6, 6]

    def test_a_tilted_row_splits_without_the_tilt(self):
        """The same table read level splits every row — what the tilt fixes."""
        from unittest import mock

        from apps.documents.geometry import mapping

        with mock.patch.object(mapping, "_page_slope", return_value=0.0):
            rows = mapping._rows(self.tilted_table(0.03))
        estrone = next(r for _, r in rows if any(t["text"] == "Estrone" for t in r))
        assert "9.1" not in [t["text"] for t in estrone]

    def test_a_tilted_fact_is_boxed_through_its_value(self):
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = self.tilted_table(-0.03)  # tilted the other way
        rec = SimpleNamespace(payload={"measurement_source_value": "Progesterone", "value_as_number": 0.4},
                              provenance={"snippet": "Progesterone 0.4", "bbox": None})
        box = record_to_bbox(rec, tokens)
        texts = [t["text"] for t in tokens if t["bbox"] in box["rects"]]
        assert texts[0] == "Progesterone" and "0.4" in texts

    def test_a_word_read_twice_counts_its_line_once_and_is_one_box(self):
        """Review #154: two readings of a word (kept by the OCR merge) both lead to
        the next word; the line's slope must not be counted twice, and the fact's
        box must not carry the same rect twice."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import _page_slope, record_to_bbox

        tokens = self.tilted_table(0.03)
        assert abs(_page_slope(tokens + [dict(tokens[1])]) - 0.03) < 1e-6
        rec = SimpleNamespace(payload={"measurement_source_value": "Estrone", "value_as_number": 9.1},
                              provenance={"snippet": "", "bbox": None})
        box = record_to_bbox(rec, tokens + [dict(tokens[1])])
        assert len(box["rects"]) == len({tuple(r) for r in box["rects"]})

    def test_a_digit_in_the_name_is_not_the_value(self):
        """DUTCH: "Estrone (E1)" — the E1 used to count as the row's number, so the
        first long word after it ("luteal") ended the box before the value."""
        from apps.documents.geometry.mapping import _data_segment

        row = [{"page": 1, "text": w, "bbox": [i * 0.1, 0.5, i * 0.1 + 0.08, 0.51]}
               for i, w in enumerate(["Estrone", "(E1)", "High", "end", "of", "luteal", "range", "24.01", "ng/mg"])]
        seg = _data_segment(row, ["estrone", "e1"], set(), set())
        assert [t["text"] for t in seg] == [t["text"] for t in row]

    def test_the_segment_reaches_the_facts_own_value(self):
        """A long word between the name and the value — after a number in the row —
        no longer ends the box before the fact's value."""
        from apps.documents.geometry.mapping import _data_segment

        row = [{"page": 1, "text": w, "bbox": [i * 0.1, 0.5, i * 0.1 + 0.08, 0.51]}
               for i, w in enumerate(["Cortisol", "AM", "1", "Within", "luteal", "range", "3.0", "ng/mg", "Premenopausal"])]
        texts = [t["text"] for t in _data_segment(row, ["cortisol"], {3.0}, set())]
        assert texts == ["Cortisol", "AM", "1", "Within", "luteal", "range", "3.0", "ng/mg"]  # stops after the value

    def test_the_gap_between_name_and_range_is_filled(self):
        """ZRT reports print the result white on a dark bar, which OCR doesn't read:
        the box still spans the row from the name through the range, so it covers
        the result."""
        from apps.documents.geometry.mapping import _gap_pieces

        name = {"page": 1, "text": "Estradiol", "bbox": [0.05, 0.40, 0.11, 0.42]}
        rng = {"page": 1, "text": "43-180", "bbox": [0.42, 0.41, 0.47, 0.43]}  # tilted: a bit lower
        pieces = _gap_pieces([name, rng])
        assert pieces[0][0] == 0.11 and pieces[-1][2] == 0.42  # from the name to the range, no hole
        assert all(b[2] - b[0] <= 0.02 + 1e-9 for b in pieces)
        assert pieces[0][1] < pieces[-1][1]  # following the tilt
        assert all(a[2] == b[0] for a, b in zip(pieces, pieces[1:]))

    def test_a_narrow_gap_is_left_to_the_ui(self):
        from apps.documents.geometry.mapping import _gap_pieces

        a = {"page": 1, "text": "Sodium", "bbox": [0.10, 0.4, 0.20, 0.42]}
        b = {"page": 1, "text": "140", "bbox": [0.21, 0.4, 0.25, 0.42]}
        assert _gap_pieces([a, b]) == []

    def test_a_number_inside_a_word_is_not_the_value(self):
        """Document 29: "(vitamins C and B5)" in a page-5 paragraph matched the
        Progesterone fact's value 5, and the paragraph beat the results row."""
        from apps.documents.geometry.mapping import _has_fact_value

        assert not _has_fact_value([{"text": "B5)"}], {5.0}, set())
        assert not _has_fact_value([{"text": "2-OH-E1"}], {2.0}, set())
        assert _has_fact_value([{"text": "<5"}], {5.0}, set())
        assert _has_fact_value([{"text": "1,104,321"}], {1104321.0}, set())

    def test_a_flag_letter_is_not_the_value(self):
        """Document 29: FSH "15 H" — an "H" in a page-5 sentence passed for the value
        and pulled the box onto the sentence."""
        from apps.documents.geometry.mapping import _fact_values

        numbers, words = _fact_values({"value_source_value": "15 H", "value_as_number": 15})
        assert numbers == {15.0} and "h" not in words

    def test_a_value_with_a_flag_or_unit_glued_on_is_the_value(self):
        """Review #156: OCR often joins the H/L flag or the unit to the result."""
        from apps.documents.geometry.mapping import _has_fact_value

        for text, value in [("105H", 105.0), ("0.2L", 0.2), ("12.3*", 12.3), ("140mmol/L", 140.0)]:
            assert _has_fact_value([{"text": text}], {value}, set()), text

    def test_the_value_is_reached_across_six_words_not_seven(self):
        from apps.documents.geometry.mapping import _data_segment

        def row(between):
            """The name, then ``between`` words — a number first, so a long word
            after it ends the box unless the value is within reach — then the value."""
            words = ["Cortisol", "1", *["Within"] * (between - 1), "3.0", "ng/mg"]
            return [{"page": 1, "text": w, "bbox": [i * 0.05, 0.5, i * 0.05 + 0.04, 0.51]} for i, w in enumerate(words)]

        assert [t["text"] for t in _data_segment(row(6), ["cortisol"], {3.0}, set())][-2:] == ["3.0", "ng/mg"]
        assert [t["text"] for t in _data_segment(row(7), ["cortisol"], {3.0}, set())] == ["Cortisol", "1"]

    def test_a_joined_label_and_value_starts_the_box(self):
        """Review #156: OCR read "Glucose:95" as one token; the box starts there."""
        from apps.documents.geometry.mapping import _data_segment

        row = [{"page": 1, "text": w, "bbox": [i * 0.1, 0.5, i * 0.1 + 0.08, 0.51]}
               for i, w in enumerate(["Glucose:95", "70-99", "mg/dL"])]
        assert [t["text"] for t in _data_segment(row, ["glucose"], {95.0}, set())] == ["Glucose:95", "70-99", "mg/dL"]

    def test_name_variants(self):
        """The forms a name may take on the page: in full; without its bracket; the
        abbreviation alone; the first two words of a longer name (a wrapped cell's
        first line) — that one only on a row holding the fact's value."""
        from apps.documents.geometry.mapping import _fold, _name_variants

        def variants(name):
            return _name_variants({"measurement_source_value": name})

        def folded(*names):  # name words are compared folded (OCR look-alikes)
            return [[_fold(w) for w in n.split()] for n in names]

        assert variants("Follicle stimulating hormone (FSH)") == list(zip(
            folded("follicle stimulating hormone fsh", "follicle stimulating hormone", "fsh", "follicle stimulating"),
            [False, False, False, True]))
        assert [v for v, _ in variants("Metabolized cortisol (THF + THE)")][:3] == folded(
            "metabolized cortisol thf the", "metabolized cortisol", "thf the")  # no "+"
        assert variants("Sodium") == [(folded("sodium")[0], False)]
        assert _name_variants({}) == []

    def test_an_ocr_lookalike_still_matches_the_name(self):
        """Staging, DUTCH scan: OCR read "2-OH" as "2-0H" (zero for O), so the name
        "2-OH / 16-OH-E1 Balance" matched no row and the box (from the quote) left
        "2-OH" out."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        row = self.words_line(0.55, ["2-0H", "/", "16-OH-E1", "Balance", "Below", "range", "1.28", "ratio"], step=0.08)
        rec = SimpleNamespace(payload={"measurement_source_value": "2-OH / 16-OH-E1 Balance", "value_as_number": 1.28},
                              provenance={"snippet": "", "bbox": None})  # no quote: only the name can place it
        box = record_to_bbox(rec, row)
        assert box["rects"][0] == row[0]["bbox"]  # the box starts at "2-0H"

    def test_a_digit_that_tells_names_apart_is_not_folded(self):
        """Review #159: folding "1" to "l" made "Cortisol 2" match the rows of
        "Cortisol 1" and "Cortisol 3" — the "l" is in "cortisol"."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        rows = (self.words_line(0.30, ["Cortisol", "1", "2.0"]) + self.words_line(0.40, ["Cortisol", "2", "9.9"])
                + self.words_line(0.50, ["Cortisol", "3", "4.0"]))
        rec = SimpleNamespace(payload={"measurement_source_value": "Cortisol 2", "value_as_number": 7.7},
                              provenance={"snippet": "", "bbox": None})  # a mis-extracted value: no own value
        assert record_to_bbox(rec, rows)["rects"][0] == rows[3]["bbox"]

    def test_a_lookalike_value_is_not_part_of_the_name(self):
        """Review #159: "8" folded to "b" extended the name "Apolipoprotein B", so the
        prose stop never fired and the box ran to the end of the row."""
        from apps.documents.geometry.mapping import _data_segment

        row = self.words_line(0.30, ["Apolipoprotein", "B", "8", "mg/dL", "Optimal", "Desirable", "range"])
        seg = _data_segment(row, ["apolipoprotein", "b"], {8.0}, set())
        assert [t["text"] for t in seg] == ["Apolipoprotein", "B", "8", "mg/dL"]

    def test_a_number_is_not_folded_into_a_common_word(self):
        """Review #159: "15" folded to "ls", the folded "is", and was dropped from the
        quote's telling words."""
        from apps.documents.geometry.mapping import _COMMON, _fold

        assert _fold("15") == "15" and _fold("15") not in _COMMON
        assert _fold("2-0h") == _fold("2-oh")  # words come normalized (lower case)

    def test_the_exact_snippet_match_folds_too(self):
        from apps.documents.geometry.mapping import snippet_to_bbox

        tokens = self.words_line(0.30, ["2-0H", "ratio"])
        assert snippet_to_bbox("2-OH ratio", tokens) is not None

    def test_a_table_cell_is_found_from_its_row_label_and_column_header(self):
        """Staging, DUTCH page 3: a pie chart's legend is a small table — "Patient" /
        "Percentages" wrapped on the left, headers "■2-OH ■4-OH ■16-OH" read as
        "Mi20H", "M40H", "m16-0H". Each fact is the cell under its own header."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import _rows, record_to_bbox

        def tok(text, x0, y0, x1, y1):
            return {"page": 3, "text": text, "bbox": [x0, y0, x1, y1]}

        tokens = [
            tok("Patient", 0.686, 0.839, 0.719, 0.854), tok("Mi20H", 0.752, 0.846, 0.787, 0.853),
            tok("M40H", 0.799, 0.847, 0.834, 0.854), tok("m16-0H", 0.846, 0.847, 0.887, 0.855),
            tok("Percentages", 0.686, 0.854, 0.741, 0.863), tok("47.2%", 0.764, 0.857, 0.79, 0.863),
            tok("15.8%", 0.813, 0.857, 0.838, 0.864), tok("36.9%", 0.859, 0.858, 0.885, 0.864),
        ]
        rows = _rows(tokens)
        for name, value, header, cell in [("2-OH", 47.2, "Mi20H", "47.2%"), ("4-OH", 15.8, "M40H", "15.8%"),
                                          ("16-OH", 36.9, "m16-0H", "36.9%")]:
            rec = SimpleNamespace(payload={"measurement_source_value": f"Patient Percentages {name}",
                                           "value_as_number": value, "value_source_value": f"{value}%"},
                                  provenance={"snippet": "Patient Percentages 2-OH 4-OH 16-OH 47.2% 15.8% 36.9%",
                                              "bbox": None})
            box = record_to_bbox(rec, tokens, rows)
            boxed = {t["text"] for t in tokens if t["bbox"] in box["rects"]}
            assert boxed == {"Patient", "Percentages", header, cell}, name

    def test_a_cell_word_is_the_word_or_a_swatch_and_the_word(self):
        """Review #161: "2-OH" is "Mi20H" (swatch letters) but not "12-OH" (a digit
        before it) nor "2-OH-E1" (a longer word containing it)."""
        from apps.documents.geometry.mapping import _cell_word

        def word(text):
            return {"page": 1, "text": text, "bbox": [0, 0, 0.1, 0.01]}

        assert _cell_word(word("Mi20H"), "2oh") and _cell_word(word("2-OH"), "2oh")
        assert not _cell_word(word("12-OH"), "2oh") and not _cell_word(word("2-OH-E1"), "2oh")

    def test_a_clean_legend_still_boxes_each_cell(self):
        """Review #161: with clean headers the quote matches the whole legend; each
        fact must still get its own cell, not the legend."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def tok(text, x0, y0, x1, y1):
            return {"page": 1, "text": text, "bbox": [x0, y0, x1, y1]}

        tokens = [tok("2-OH", 0.75, 0.846, 0.787, 0.853), tok("4-OH", 0.80, 0.847, 0.834, 0.854),
                  tok("16-OH", 0.846, 0.847, 0.887, 0.855), tok("Patient", 0.686, 0.839, 0.719, 0.854),
                  tok("Percentages", 0.686, 0.854, 0.741, 0.863), tok("47.2%", 0.764, 0.857, 0.79, 0.863),
                  tok("15.8%", 0.813, 0.857, 0.838, 0.864), tok("36.9%", 0.859, 0.858, 0.885, 0.864)]
        rec = SimpleNamespace(payload={"measurement_source_value": "Patient Percentages 4-OH", "value_as_number": 15.8},
                              provenance={"snippet": "Patient Percentages 2-OH 4-OH 16-OH 47.2% 15.8% 36.9%",
                                          "bbox": None})
        rects = record_to_bbox(rec, tokens)["rects"]
        boxed = {t["text"] for t in tokens if t["bbox"] in rects}
        assert boxed == {"Patient", "Percentages", "4-OH", "15.8%"}
        # Only those words: no band over the cell to its left ("47.2%" at x 0.764–0.79).
        assert len(rects) == 4 and not any(r[0] < 0.79 and r[2] > 0.764 for r in rects)

    def test_a_cells_label_reads_as_one_band(self):
        """Review #162: the gap between a one-line label's words (and from the label
        to its value, with nothing between) is filled; only a gap holding another
        word stays open."""
        from apps.documents.geometry.mapping import _rects

        a, b, c = self.words_line(0.40, ["Free", "Cortisol", "4.1"], step=0.10)
        other = self.words_line(0.40, ["Low"], x0=0.52)[0]
        tokens = [a, b, c]
        assert len(_rects(tokens, one_row=False, page_tokens=tokens)) > 3  # gaps filled
        far = dict(c, bbox=[0.65, 0.40, 0.70, 0.412])  # the value further right, "Low" between
        pieces = _rects([a, b, far], one_row=False, page_tokens=[a, b, far, other])[3:]
        assert pieces and all(p[2] <= b["bbox"][2] + 0.1 for p in pieces)  # only Free→Cortisol
        assert not any(p[0] < 0.60 and p[2] > 0.52 for p in pieces)  # nothing over "Low"

    def test_a_label_over_its_value_beats_a_row_without_the_value(self):
        """ZRT label grid: "Height Waist" / "5 ft 8 in 30 in" / "Weight BMI" /
        "155 Ib 23.6". The row "Weight BMI" holds the name but not the value, so
        the cell — label, value, unit (read "Ib") — wins."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import _rows, record_to_bbox

        def tok(text, x0, y0, x1, y1):
            return {"page": 1, "text": text, "bbox": [x0, y0, x1, y1]}

        tokens = [tok("Height", 0.445, 0.267, 0.494, 0.283), tok("Waist", 0.534, 0.269, 0.576, 0.279),
                  tok("5", 0.445, 0.283, 0.453, 0.293), tok("ft", 0.457, 0.283, 0.466, 0.293),
                  tok("8", 0.472, 0.283, 0.48, 0.293), tok("in", 0.485, 0.286, 0.496, 0.293),
                  tok("30", 0.534, 0.284, 0.551, 0.294), tok("in", 0.557, 0.284, 0.568, 0.294),
                  tok("Weight", 0.443, 0.304, 0.497, 0.321), tok("BMI", 0.534, 0.307, 0.562, 0.317),
                  tok("155", 0.445, 0.321, 0.47, 0.331), tok("Ib", 0.476, 0.321, 0.487, 0.331),
                  tok("23.6", 0.533, 0.322, 0.564, 0.332)]
        rows = _rows(tokens)
        for name, value, want in [("Weight", "155 lb", ["Weight", "155", "Ib"]), ("Waist", "30 in", ["Waist", "30", "in"]),
                                  ("Height", "5 ft 8 in", ["Height", "5", "ft", "8", "in"])]:
            rec = SimpleNamespace(payload={"measurement_source_value": name, "value_source_value": value},
                                  provenance={"snippet": f"{name}\n{value}", "bbox": None})
            rects = record_to_bbox(rec, tokens, rows)["rects"]
            boxed = [t["text"] for t in tokens if t["bbox"] in rects]
            assert sorted(boxed) == sorted(want), name

    def test_a_value_starts_its_text(self):
        """"5 ft 8 in" is 5, not 58 (every digit run together)."""
        from apps.documents.geometry.mapping import _fact_values

        assert _fact_values({"value_source_value": "5 ft 8 in"})[0] == {5.0}
        assert _fact_values({"value_source_value": "0 per 1,104,321 cells"})[0] == {0.0}
        assert _fact_values({"value_source_value": "<0.5"})[0] == {0.5}
        assert _fact_values({"value_source_value": "MRD NEGATIVE"})[0] == set()

    def test_a_row_without_its_value_reaches_the_value_column(self):
        """ZRT symptom chart: OCR missed "40%" of "Low Cortisol"; the rows around
        it have their values in one column, so the box reaches there."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["High", "Androgens"], step=0.08) + self.words_line(0.20, ["4%"], x0=0.42)
                  + self.words_line(0.22, ["Low", "Cortisol"], step=0.08)
                  + self.words_line(0.24, ["High", "Cortisol"], step=0.08) + self.words_line(0.24, ["25%"], x0=0.42))
        rec = SimpleNamespace(payload={"measurement_source_value": "Low Cortisol", "value_as_number": 40},
                              provenance={"snippet": "Low Cortisol 40%", "bbox": None})
        rects = record_to_bbox(rec, tokens)["rects"]
        assert any(r[0] >= 0.42 - 1e-9 and r[1] < 0.232 and r[3] > 0.22 for r in rects)  # the value column, its line

    def test_a_short_exact_quote_elsewhere_does_not_beat_the_cell(self):
        """Review #165 (2): a 1–2 word quote ("155") found anywhere in the document
        is not the fact's place; the cell stands."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        history = [dict(t, page=1) for t in self.words_line(0.20, ["155"], x0=0.6)]
        page = [dict(t, page=2) for t in self.words_line(0.30, ["Weight", "BMI"])
                + self.words_line(0.32, ["155"], x0=0.05)]
        rec = SimpleNamespace(payload={"measurement_source_value": "Weight", "value_as_number": 155},
                              provenance={"snippet": "155", "bbox": None})
        box = record_to_bbox(rec, history + page)
        assert box["page"] == 2

    def test_a_value_on_another_row_must_line_up_with_its_label(self):
        """Review #165 (2): "Low Cortisol" with its value unread and a "40" on the row
        below, further right, is not a cell — the box reaches the value column."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["High", "Androgens"], step=0.08) + self.words_line(0.20, ["4%"], x0=0.42)
                  + self.words_line(0.22, ["Low", "Cortisol"], step=0.08)
                  + self.words_line(0.24, ["High", "Cortisol"], step=0.08) + self.words_line(0.24, ["40%"], x0=0.42))
        rec = SimpleNamespace(payload={"measurement_source_value": "Low Cortisol", "value_as_number": 40},
                              provenance={"snippet": "", "bbox": None})  # no quote: the cell rule alone
        rects = record_to_bbox(rec, tokens)["rects"]
        assert all(r[1] < 0.232 for r in rects)  # the fact's own line, not the "40%" row below

    def test_a_date_is_not_a_small_number(self):
        from apps.documents.geometry.mapping import _leading_number

        assert _leading_number("03/04/2019") is None and _leading_number("1:160") is None
        assert _leading_number("2019-03-04") is None and _leading_number("120 H") == 120.0

    def test_the_value_column_comes_from_the_same_table(self):
        """Review #165 (4): a two-column page's right column isn't the left
        table's value column."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["Temp"]) + self.words_line(0.20, ["Flu", "shot", "2019"], x0=0.55)
                  + self.words_line(0.22, ["Pulse"])
                  + self.words_line(0.24, ["BP"]) + self.words_line(0.24, ["Tdap", "booster", "2015"], x0=0.55))
        rec = SimpleNamespace(payload={"measurement_source_value": "Pulse", "value_as_number": 72},
                              provenance={"snippet": "", "bbox": None})
        assert record_to_bbox(rec, tokens)["rects"] == [tokens[4]["bbox"]]

    def test_a_number_in_the_name_is_not_a_read_value(self):
        """Review #165: "Cortisol 2" with its value unread still reaches the value
        column — the "2" is the name's."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["Cortisol", "1"], step=0.08) + self.words_line(0.20, ["12.1"], x0=0.42)
                  + self.words_line(0.22, ["Cortisol", "2"], step=0.08)
                  + self.words_line(0.24, ["Cortisol", "3"], step=0.08) + self.words_line(0.24, ["4.0"], x0=0.42))
        rec = SimpleNamespace(payload={"measurement_source_value": "Cortisol 2", "value_as_number": 9.9},
                              provenance={"snippet": "", "bbox": None})
        assert any(r[0] >= 0.42 - 1e-9 for r in record_to_bbox(rec, tokens)["rects"])

    def test_a_two_word_value_cell_starts_at_its_first_word(self):
        """Review #165: "Not detected" is anchored on "Not", never on "detected"
        alone (which reads as the opposite)."""
        from apps.documents.geometry.mapping import _rows, _table_cell

        tokens = self.words_line(0.30, ["HIV", "screen"]) + self.words_line(0.32, ["Not", "detected"])
        payload = {"observation_source_value": "HIV screen", "value_as_string": "Not detected"}
        cell = _table_cell(payload, _rows(tokens), set(), {"not", "detected"}, tokens, words_too=True)
        assert [t["text"] for t in cell[1]] == ["HIV", "screen", "Not", "detected"]

    def test_a_fact_without_a_value_does_not_reach_a_value_column(self):
        """Review #165: a diagnosis has no value; its box must not run on into the
        neighbours' date column."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["Diabetes"]) + self.words_line(0.20, ["2019"], x0=0.42)
                  + self.words_line(0.22, ["Hypertension"])
                  + self.words_line(0.24, ["Asthma"]) + self.words_line(0.24, ["2015"], x0=0.42))
        rec = SimpleNamespace(payload={"condition_source_value": "Hypertension"},
                              provenance={"snippet": "", "bbox": None})
        assert record_to_bbox(rec, tokens)["rects"] == [tokens[2]["bbox"]]

    def test_an_exact_quote_beats_a_cell_for_a_row_without_its_value(self):
        """Review #165: when the row lacks the value, the quote found exactly still
        beats a table cell."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["Weight", "stable"]) + self.words_line(0.24, ["Weight"], x0=0.6)
                  + self.words_line(0.26, ["70"], x0=0.6) + self.words_line(0.50, ["weight", "70", "kg", "today"]))
        rec = SimpleNamespace(payload={"measurement_source_value": "Weight", "value_as_number": 70},
                              provenance={"snippet": "weight 70 kg today", "bbox": None})
        box = record_to_bbox(rec, tokens)
        assert box["rects"][0] == tokens[4]["bbox"]

    def test_the_value_number_is_found_where_it_is(self):
        """Review #165: a number not at the start still counts ("VAF 18%"), ".5" is a
        number, a digit inside a word is not ("B12")."""
        from apps.documents.geometry.mapping import _leading_number

        assert _leading_number("VAF 18%") == 18.0 and _leading_number("Positive (45%)") == 45.0
        assert _leading_number(".5") == 0.5 and _leading_number("Grade 2") == 2.0
        assert _leading_number("Vitamin B12 low") is None

    def test_a_word_value_is_a_cell_when_no_row_holds_the_name(self):
        """Review #165: "HIV screen" over "Negative" — a short word value, and no row
        holds the name, so the cell is found."""
        from apps.documents.geometry.mapping import _rows, _table_cell

        tokens = self.words_line(0.30, ["HIV", "screen"]) + self.words_line(0.32, ["Negative"])
        payload = {"observation_source_value": "HIV screen", "value_as_string": "Negative"}
        cell = _table_cell(payload, _rows(tokens), set(), {"negative"}, tokens, words_too=True)
        assert cell is not None and [t["text"] for t in cell[1]] == ["HIV", "screen", "Negative"]

    def test_a_digit_in_the_name_is_not_a_read_value(self):
        """Review #165: "Vitamin B12" has a digit, but no value was read — the box
        still reaches the value column."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.20, ["Folate"]) + self.words_line(0.20, ["12%"], x0=0.42)
                  + self.words_line(0.22, ["Vitamin", "B12"], step=0.08)
                  + self.words_line(0.24, ["Iron"]) + self.words_line(0.24, ["8%"], x0=0.42))
        rec = SimpleNamespace(payload={"measurement_source_value": "Vitamin B12", "value_as_number": 40},
                              provenance={"snippet": "", "bbox": None})
        assert any(r[0] >= 0.42 - 1e-9 for r in record_to_bbox(rec, tokens)["rects"])

    def test_a_cells_flag_letter_is_part_of_its_value(self):
        from apps.documents.geometry.mapping import _value_tail

        row = self.words_line(0.30, ["120", "H", "43-180"], step=0.1)  # 0.02 apart
        assert [t["text"] for t in _value_tail(row, row[0], {"120", "h"})] == ["H"]

    def test_a_word_value_is_not_a_table_cell(self):
        """Proxy scan: the alternate agent's value "son" is a word in prose — a cell
        made of "health care proxy" words around it is not the fact."""
        from apps.documents.geometry.mapping import _rows, _table_cell

        tokens = self.words_line(0.30, ["health", "care", "proxy"]) + self.words_line(0.33, ["(son)", "phone"])
        payload = {"observation_source_value": "Health care proxy", "value_as_string": "son"}
        assert _table_cell(payload, _rows(tokens), set(), {"son"}, tokens) is None

    def test_a_unit_word_does_not_anchor_a_cell(self):
        """Review #161: "mg" of "95 mg/dL" is not the fact's value."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = self.words_line(0.30, ["Fasting"]) + self.words_line(0.33, ["glucose", "mg"])
        rec = SimpleNamespace(payload={"measurement_source_value": "Fasting glucose", "value_as_number": 95,
                                       "value_source_value": "95 mg/dL"}, provenance={"snippet": "", "bbox": None})
        assert record_to_bbox(rec, tokens) is None

    def test_a_header_from_another_column_is_not_taken(self):
        """Review #161: words above the value count only in its column or the label
        column to its left — not in a column further right."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = (self.words_line(0.30, ["4-OH"], x0=0.80)
                  + self.words_line(0.33, ["Percentages", "15.8%"], x0=0.30, step=0.12))
        rec = SimpleNamespace(payload={"measurement_source_value": "Percentages 4-OH", "value_as_number": 15.8},
                              provenance={"snippet": "", "bbox": None})
        assert record_to_bbox(rec, tokens) is None

    def test_a_cell_is_found_by_the_name_without_its_bracket(self):
        """Review #161: every form of the name is tried, not only the full one."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = self.words_line(0.30, ["2-OH"], x0=0.40) + self.words_line(0.32, ["Patient", "47.2%"], x0=0.30)
        rec = SimpleNamespace(payload={"measurement_source_value": "Patient 2-OH (Calculated)", "value_as_number": 47.2},
                              provenance={"snippet": "", "bbox": None})
        assert record_to_bbox(rec, tokens) is not None

    def test_an_exact_quote_beats_a_table_cell(self):
        """Review #161: a short quote found exactly is preferred to the cell guess."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        # A cell ("Fasting" / "glucose 95.0") and, elsewhere, the quote exactly ("Glucose 95").
        tokens = self.words_line(0.20, ["Fasting", "status"]) + self.words_line(0.24, ["glucose", "95.0"]) \
            + self.words_line(0.60, ["Glucose", "95"], x0=0.5)
        rec = SimpleNamespace(payload={"measurement_source_value": "Fasting glucose", "value_as_number": 95},
                              provenance={"snippet": "Glucose 95", "bbox": None})
        box = record_to_bbox(rec, tokens)
        assert box["rects"][0] == tokens[4]["bbox"]

    def test_a_table_cell_needs_the_facts_value(self):
        """Without its own value on the page, scattered name words are not a cell."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = self.words_line(0.30, ["Patient", "notes"]) + self.words_line(0.33, ["Percentages", "12.0%"])
        rec = SimpleNamespace(payload={"measurement_source_value": "Patient Percentages 2-OH", "value_as_number": 47.2},
                              provenance={"snippet": "", "bbox": None})
        assert record_to_bbox(rec, tokens) is None

    def test_a_qualifier_or_unit_in_brackets_is_not_an_abbreviation(self):
        """Review #157: "(Calculated)" or "(mg/dL)" would match many rows."""
        from apps.documents.geometry.mapping import _name_variants

        for name in ("LDL Cholesterol (Calculated)", "Glucose (mg/dL)", "Folate (Serum)"):
            assert len(_name_variants({"measurement_source_value": name})) == 2, name  # full, without the bracket

    def test_every_form_competes_and_the_row_with_the_value_wins(self):
        """Review #157: a summary line holds the full name "Luteinizing hormone (LH)";
        the table row, found only without the bracket, holds the value."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def line(y, words, x0=0.05):
            return [{"page": 1, "text": w, "bbox": [x0 + i * 0.12, y, x0 + i * 0.12 + 0.1, y + 0.012]}
                    for i, w in enumerate(words)]

        prose = line(0.10, ["Luteinizing", "hormone", "(LH)", "is", "elevated"])
        table = line(0.40, ["Luteinizing", "hormone", "9.8", "IU/L"]) + line(0.42, ["(LH)"])
        rec = SimpleNamespace(payload={"measurement_source_value": "Luteinizing hormone (LH)", "value_as_number": 9.8},
                              provenance={"snippet": "", "bbox": None})
        box = record_to_bbox(rec, prose + table)
        assert table[2]["bbox"] in box["rects"] and prose[0]["bbox"] not in box["rects"]

    def test_a_two_word_prefix_needs_the_value(self):
        """Review #157: "Thyroid stimulating hormone (TSH)" must not land on a
        "Thyroid stimulating immunoglobulin" row; the TSH row has the value."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def line(y, words, x0=0.05):
            return [{"page": 1, "text": w, "bbox": [x0 + i * 0.12, y, x0 + i * 0.12 + 0.1, y + 0.012]}
                    for i, w in enumerate(words)]

        tsi = line(0.30, ["Thyroid", "stimulating", "immunoglobulin", "0.4", "IU/L"])
        tsh = line(0.40, ["TSH", "2.1", "mIU/L"])
        rec = SimpleNamespace(payload={"measurement_source_value": "Thyroid stimulating hormone (TSH)",
                                       "value_as_number": 2.1}, provenance={"snippet": "", "bbox": None})
        box = record_to_bbox(rec, tsi + tsh)
        assert box["rects"][0] == tsh[0]["bbox"]

    def test_a_name_the_report_prints_without_its_bracket_is_found(self):
        """Corpus 24–26: the extractor named "Luteinizing hormone (LH)"; the report's
        cell wraps it, "Luteinizing hormone" on the value's line, "(LH)" below."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        def line(y, words, x0=0.05):
            return [{"page": 1, "text": w, "bbox": [x0 + i * 0.12, y, x0 + i * 0.12 + 0.1, y + 0.012]}
                    for i, w in enumerate(words)]

        tokens = line(0.30, ["Luteinizing", "hormone", "9.8", "IU/L", "1.7-8.6"]) + line(0.32, ["(LH)"])
        rec = SimpleNamespace(payload={"measurement_source_value": "Luteinizing hormone (LH)", "value_as_number": 9.8},
                              provenance={"snippet": "", "bbox": None})
        box = record_to_bbox(rec, tokens)
        assert box is not None and tokens[2]["bbox"] in box["rects"]  # the row with the value

    @staticmethod
    def words_line(y, words, x0=0.05, step=0.1, page=1):
        return [{"page": page, "text": w, "bbox": [x0 + i * step, y, x0 + i * step + 0.08, y + 0.012]}
                for i, w in enumerate(words)]

    def test_the_quoted_sentence_beats_a_heading_listing_the_gene(self):
        """Corpus 07: "ATM" is in the heading "Targeted sequencing (…, ATM, BIRC3 …)"
        and in the sentence the extractor quoted; the sentence shares the quote's words."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        heading = self.words_line(0.30, ["Targeted", "sequencing", "(TP53,", "ATM,", "BIRC3)"])
        sentence = self.words_line(0.50, ["No", "variants", "detected", "in", "ATM,", "BIRC3"])
        rec = SimpleNamespace(payload={"gene": "ATM"},
                              provenance={"snippet": "No variants detected in ATM, BIRC3", "bbox": None})
        box = record_to_bbox(rec, heading + sentence)
        assert sentence[4]["bbox"] in box["rects"] and heading[3]["bbox"] not in box["rects"]

    def test_a_quote_is_found_across_lines_and_around_other_words(self):
        """Corpus 19 and 29: a sentence wraps; a label's value sits on the line below,
        with the next label read in between ("Height Waist / 5 ft 8 in")."""
        from apps.documents.geometry.mapping import _quote_run

        tokens = self.words_line(0.30, ["Height", "Waist"]) + self.words_line(0.32, ["5", "ft", "8", "in", "30", "in"])
        page, matched, share = _quote_run("Height / 5 ft 8 in", tokens)
        assert [t["text"] for t in matched] == ["Height", "5", "ft", "8", "in"] and share == 1.0
        assert _quote_run("Weight / 155 lb", tokens) is None  # not there
        assert _quote_run("Height 5", tokens) is None  # too short to place

    def test_a_misread_word_still_finds_the_quote(self):
        from apps.documents.geometry.mapping import _quote_run

        tokens = self.words_line(0.30, ["I", "do", "want", "cornfcrt", "care", "and", "pain", "relief"])
        _, matched, share = _quote_run("I do want comfort care and pain relief", tokens)
        assert len(matched) == 7 and share == 7 / 8

    def test_the_box_runs_on_to_the_quotes_last_word(self):
        """Corpus 07: a variant row's box stopped at "Pathogenic" (a long word after
        numbers); the extractor quoted the whole row."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        row = self.words_line(0.40, ["TP53", "c.743G>A", "p.Arg248Gln", "18.0%", "Pathogenic"], step=0.15)
        rec = SimpleNamespace(payload={"gene": "TP53"},
                              provenance={"snippet": "TP53 c.743G>A p.Arg248Gln 18.0% Pathogenic", "bbox": None})
        assert row[-1]["bbox"] in record_to_bbox(rec, row)["rects"]

    def test_the_box_does_not_run_onto_a_common_word_further_along(self):
        """Review #158: running on to "the quote's last word anywhere in the row"
        stretched a box to a far "in" in another cell. It follows the quote's words
        in order, a few at a time."""
        from apps.documents.geometry.mapping import _through_quote

        row = self.words_line(0.40, ["Waist", "30", "in", "Hip", "38", "cm", "BMI", "23.6", "Height", "66", "in"],
                              step=0.08)
        seg = row[:2]
        out = _through_quote(row, seg, ["waist", "30", "in"])
        assert [t["text"] for t in out] == ["Waist", "30", "in"]

    def test_the_box_stops_at_a_gutter(self):
        from apps.documents.geometry.mapping import _through_quote

        row = (self.words_line(0.40, ["TP53", "c.743G>A", "Pathogenic"], step=0.1)
               + self.words_line(0.40, ["Pathogenic"], x0=0.80))
        out = _through_quote(row, row[:1], ["tp53", "c.743g>a", "pathogenic"])
        assert [t["text"] for t in out] == ["TP53", "c.743G>A", "Pathogenic"]  # not the far column's

    def test_the_box_starts_where_the_quote_does(self):
        """Corpus 07: the name "ATM" is mid-sentence; the quote starts "No variants
        detected in" — and repeats "no" later, which mustn't stop the walk back."""
        from apps.documents.geometry.mapping import _quote_words, _through_quote

        row = self.words_line(0.50, ["No", "variants", "detected", "in", "ATM,", "BIRC3", "(no", "BTK)"], step=0.08)
        out = _through_quote(row, row[4:], _quote_words("No variants detected in ATM, BIRC3 (no BTK)"))
        assert out[0]["text"] == "No" and len(out) == len(row)

    def test_the_quote_is_not_searched_when_the_row_covers_it(self):
        """Review #158: the tolerant search is skipped when the row already covers
        so much of the quote that it couldn't do clearly better."""
        from types import SimpleNamespace
        from unittest import mock

        from apps.documents.geometry import mapping

        row = self.words_line(0.40, ["Sodium", "140", "mmol/L", "136-145"])
        rec = SimpleNamespace(payload={"measurement_source_value": "Sodium", "value_as_number": 140},
                              provenance={"snippet": "Sodium 140 mmol/L 136-145", "bbox": None})
        with mock.patch.object(mapping, "_quote_run", wraps=mapping._quote_run) as run:
            mapping.record_to_bbox(rec, row)
        run.assert_not_called()

    def test_common_words_do_not_pick_the_row(self):
        """Review #158: a sentence sharing only common words with the quote ("in the
        sample") must not beat the data row the quote names."""
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        data = self.words_line(0.30, ["ATM", "detected"])
        prose = self.words_line(0.60, ["testing", "in", "the", "sample", "included", "ATM"])
        rec = SimpleNamespace(payload={"gene": "ATM"}, provenance={"snippet": "ATM detected in the sample",
                                                                   "bbox": None})
        box = record_to_bbox(rec, prose + data)
        assert box["rects"][0] == data[0]["bbox"]

    def test_a_quote_over_lines_is_not_banded_across_them(self):
        from apps.documents.geometry.mapping import _rects

        a = self.words_line(0.30, ["unable,", "unwilling"])
        b = self.words_line(0.33, ["telephone"])
        pieces = _rects(a + b, one_row=False)[3:]
        assert pieces and all(p[3] <= 0.30 + 0.012 + 1e-9 for p in pieces)  # only between the first line's words

    def test_a_gutter_is_not_filled(self):
        """Review #156: a gap wider than a third of the page is a gutter between
        columns, not a cell of the fact's row."""
        from apps.documents.geometry.mapping import _gap_pieces

        a = {"page": 1, "text": "TSH", "bbox": [0.05, 0.4, 0.10, 0.42]}
        b = {"page": 1, "text": "0.2", "bbox": [0.55, 0.4, 0.60, 0.42]}
        assert _gap_pieces([a, b]) == []

    def test_too_few_lines_to_measure_means_level(self):
        from apps.documents.geometry.mapping import _page_slope

        tokens = self.tilted_table(0.03)[:6]  # one line: not enough to trust a tilt
        assert _page_slope(tokens) == 0.0
        assert _page_slope([]) == 0.0

    def test_snippet_fallback_ignores_punctuation_only_ocr_tokens(self):
        from apps.documents.geometry.mapping import snippet_to_bbox

        tokens = [{"page": 1, "text": t, "bbox": [i / 10, 0.1, i / 10 + 0.05, 0.12]}
                  for i, t in enumerate(["former", "|", "smoker,", "—", "quit", "2019"])]
        box = snippet_to_bbox("former smoker, quit 2019", tokens)
        assert box == {"page": 1, "rects": [tokens[i]["bbox"] for i in (0, 2, 4, 5)]}

    def test_record_to_bbox_falls_back_to_snippet_without_name(self):
        from types import SimpleNamespace

        from apps.documents.geometry.mapping import record_to_bbox

        tokens = [
            {"page": 1, "text": "Sodium", "bbox": [0.1, 0.1, 0.2, 0.12]},
            {"page": 1, "text": "140", "bbox": [0.25, 0.1, 0.3, 0.12]},
        ]
        rec = SimpleNamespace(payload={}, provenance={"snippet": "Sodium 140", "bbox": None})
        assert record_to_bbox(rec, tokens) == {"page": 1, "rects": [[0.1, 0.1, 0.2, 0.12], [0.25, 0.1, 0.3, 0.12]]}

    def _rec(self, doc, snippet, **extra):
        from apps.documents.models import ExtractionRecord, ExtractionStatus

        return ExtractionRecord.objects.create(
            document=doc,
            extractor_key=extra.pop("key", "lab_report"),
            domain="labs",
            payload={},
            provenance={"snippet": snippet, "bbox": None},
            extractor_version_id=extra.pop("extractor_version_id", 1),
            status=ExtractionStatus.STAGED,
            **extra,
        )

    def test_geometry_ready_populates_record_bbox(self):
        from apps.documents.geometry.service import execute_geometry

        doc, _ = ingest_upload(
            SimpleUploadedFile("d.txt", b"Sodium 140 mmol/L Calcium 9.4 mg/dL", content_type="text/plain"), "BB"
        )
        rec = self._rec(doc, "Sodium 140")
        execute_geometry(doc.id)  # computes geometry (double) + maps bboxes
        rec.refresh_from_db()
        box = rec.provenance["bbox"]
        assert box is not None and box["page"] == 1 and len(box["rects"]) == 2

    def test_rows_are_worked_out_once_per_document(self):
        """Review #154: rows (and each page's tilt) cost more than a sort now, so
        mapping a document's facts works them out once, not once per fact."""
        from unittest import mock

        from apps.documents.geometry import mapping
        from apps.documents.geometry.service import execute_geometry

        doc, _ = ingest_upload(
            SimpleUploadedFile("d.txt", b"Sodium 140 mmol/L Calcium 9.4 mg/dL", content_type="text/plain"), "BC"
        )
        for snippet in ("Sodium 140", "Calcium 9.4", "mmol/L"):
            self._rec(doc, snippet)
        with mock.patch.object(mapping, "_rows", wraps=mapping._rows) as rows:
            execute_geometry(doc.id)
        assert rows.call_count == 1

    def test_remap_record_after_geometry_ready(self):
        from apps.documents.geometry.mapping import remap_record
        from apps.documents.geometry.service import execute_geometry

        doc, _ = ingest_upload(SimpleUploadedFile("d2.txt", b"Calcium 9.4 mg/dL", content_type="text/plain"), "BB2")
        execute_geometry(doc.id)  # geometry ready, no records yet
        rec = self._rec(doc, "Calcium 9.4", key="manual", extractor_version_id=0)
        remap_record(rec)  # e.g. reviewer just added the fact
        rec.refresh_from_db()
        assert rec.provenance["bbox"]["page"] == 1 and len(rec.provenance["bbox"]["rects"]) == 2


class GeometryEndpointTests(APITestCase):
    """Geometry trigger/status + page-image endpoints (#69), reviewer-gated."""

    def setUp(self):
        rev = Identity.objects.create(issuer="urn:local", sub="rev-geo", email="rev@x.org")
        RoleAssignment.objects.create(identity=rev, role=Role.REVIEWER)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(rev).access_token}")
        self.doc, _ = ingest_upload(
            SimpleUploadedFile("e.txt", b"Sodium 140 mmol/L", content_type="text/plain"), "EP"
        )

    def test_post_computes_and_get_polls(self):
        r = self.client.post(f"/api/v1/documents/{self.doc.id}/geometry/")
        assert r.status_code == 200, r.content
        assert r.json()["status"] == "ready"  # local dispatch runs inline
        assert r.json()["pages"][0]["has_image"] is True
        assert self.client.get(f"/api/v1/documents/{self.doc.id}/geometry/").json()["status"] == "ready"

    def test_page_image_streams(self):
        self.client.post(f"/api/v1/documents/{self.doc.id}/geometry/")
        r = self.client.get(f"/api/v1/documents/{self.doc.id}/pages/1/image/")
        assert r.status_code == 200
        assert r["Content-Type"] == "image/png"

    def test_geometry_requires_reviewer(self):
        plain = Identity.objects.create(issuer="urn:local", sub="plain-geo", email="p@x.org")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(plain).access_token}")
        assert self.client.post(f"/api/v1/documents/{self.doc.id}/geometry/").status_code == 403
