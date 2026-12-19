"""Map an extracted fact to bounding boxes in the cached Document AI tokens
(design §9, #68) — populates the reserved `provenance.bbox`.

A lab fact is a whole table row (name · value · range · units), so a fact maps
to *several* boxes, not one. We anchor on the fact's **name** (a distinctive
payload field), find its visual row in the OCR tokens, and return every box in
that row's data segment (name through units, stopping before the descriptive
range prose). Anchoring on the name — not the value — is deliberate: values
repeat all over a report (and can be mis-extracted), while the name locates the
row unambiguously, and the highlighted row then lets the reviewer see the true
source value even when the extracted one is wrong.

Facts with no recognizable name fall back to matching the verbatim
`provenance.snippet` as a contiguous token run. An unresolvable fact leaves
`bbox` null (still reviewable via the text fallback).

Decoupled from parsing: we match against Doc AI tokens (which carry their own
text), so no fragile char-offset alignment between markitdown and Doc AI.
"""
import logging
import math
import re
from collections.abc import Set as AbstractSet

from .grid import YBuckets

logger = logging.getLogger("apps.documents")

# Payload fields that read like a row label, in preference order: each catalog
# object type's primary field (promop alignment P0, genomics G), then the legacy
# json_schema extractors' names. A measurement's value/unit `*_source_value`
# fields are deliberately absent — they aren't labels.
_NAME_KEYS = (
    "measurement_source_value", "observation_source_value", "condition_source_value",
    "drug_source_value", "procedure_source_value", "gene", "assay_name",
    "test_name", "name", "label", "analyte", "title", "description", "code",
)
# Row grouping: tokens whose y-centers are within this are the same visual row.
_ROW_TOL = 0.012
# An alphabetic token longer than this, seen after the value, is descriptive
# prose (e.g. "Premeno-luteal") — the row's data segment ends before it.
_PROSE_LEN = 5
# At most this many words between a fact's name and its own value for the box to
# be stretched to it — a result's text ("High end of luteal range"), not prose.
_MAX_BETWEEN = 6
# The name "leads" its row if it starts within this of the row's left edge. A
# data row opens with the test name in the label column; in a prose summary the
# same name sits mid-sentence, so this tells the real row from a text mention.
_LEADING_TOL = 0.05


def _norm(s: str) -> str:
    return s.strip().lower().strip(".,;:()[]{}%\"'")


def _words(s) -> list[str]:
    """Normalized words, split on whitespace and '/' so multi-part names/units
    (e.g. "Pg/E2", "pg/mL") align with Doc AI's punctuation-split tokens."""
    return [w for w in (_norm(p) for p in re.split(r"[\s/]+", str(s or ""))) if w]


def _yc(token: dict) -> float:
    b = token["bbox"]
    return (b[1] + b[3]) / 2


def _wordlike(text: str) -> bool:
    """A token that carries letters or digits — not OCR noise such as the "|" a
    table border reads as, or a lone dash."""
    return any(ch.isalnum() for ch in text)


def snippet_to_bbox(snippet: str, tokens: list[dict]) -> dict | None:
    """Find a contiguous run of tokens matching the snippet's words on one page,
    ignoring punctuation-only tokens on both sides (OCR noise), and OCR
    look-alikes (_fold). Returns ``{"page": n, "rects": [[x0,y0,x1,y1], …]}``
    (normalized) or None."""
    words = [_fold(w) for w in (_norm(w) for w in (snippet or "").split()) if w and _wordlike(w)]
    if not words:
        return None

    by_page: dict[int, list[dict]] = {}
    for t in tokens:
        if _wordlike(_norm(t["text"])):
            by_page.setdefault(t["page"], []).append(t)

    n = len(words)
    for page, toks in by_page.items():
        texts = [_fold(_norm(t["text"])) for t in toks]
        for start in range(len(texts) - n + 1):
            if texts[start : start + n] == words:
                return {"page": page, "rects": [toks[start + k]["bbox"] for k in range(n)]}
    return None


# Quote matching (_quote_run): between two of the quote's words found in order, at
# most _QUOTE_SKIP other words may lie (another column's label read in between,
# OCR noise), and at least _QUOTE_MIN of the quote's words must be found (the rest
# misread). A quote of fewer than _QUOTE_MIN_WORDS words is too short to place.
_QUOTE_SKIP = 3
_QUOTE_MIN = 0.8
_QUOTE_MIN_WORDS = 3
# The quote's run replaces the row's box when it covers this much more of the
# quote: a sentence, a variant's whole row, a label with its value beneath.
_QUOTE_BETTER = 0.25


# Characters OCR confuses, folded to one so a misread still matches: "2-0H" is
# "2-OH" (DUTCH scan), "Ca1cium" is "Calcium". Applied to both sides of a word
# comparison — names and quotes — and only to a word with a letter in it: a
# number stays a number ("15" must not become "ls", the folded "is"; "8" must not
# become a name's "b").
_LOOKALIKE = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l", "5": "s", "8": "b"})


def _fold(word: str) -> str:
    return word.translate(_LOOKALIKE) if any(ch.isalpha() for ch in word) else word


def _quote_words(snippet: str) -> list[str]:
    """The quote's words, normalized and folded (_fold)."""
    return [_fold(w) for w in _words(snippet) if _wordlike(w)]


def _subwords(tokens: list[dict]) -> list[tuple[str, dict]]:
    """Each token's normalized, folded words (split like _words), with the token."""
    return [(_fold(w), t) for t in tokens for w in _words(t["text"]) if _wordlike(w)]


def _token_words(token: dict) -> set[str]:
    return {_fold(w) for w in _words(token["text"])}


QuoteIndex = dict[int, tuple[list[tuple[str, dict]], dict[str, list[int]]]]


def _quote_index(tokens: list[dict]) -> QuoteIndex:
    """Per page: the words in reading order (with their tokens), and where each
    word occurs — built once per document for every fact's quote."""
    by_page: dict[int, list[dict]] = {}
    for t in tokens:
        by_page.setdefault(t["page"], []).append(t)
    index: QuoteIndex = {}
    for page, toks in by_page.items():
        seq = _subwords(toks)
        at: dict[str, list[int]] = {}
        for i, (w, _) in enumerate(seq):
            at.setdefault(w, []).append(i)
        index[page] = (seq, at)
    return index


def _quote_run(snippet: str, tokens: list[dict], index: QuoteIndex | None = None
               ) -> tuple[int, list[dict], float] | None:
    """Where the fact's quote is, tolerantly: its words found in order on one page,
    across lines, allowing a few other words between them and a few of its own
    misread. Returns (page, the matched tokens in order, the share of the quote's
    words found), or None. The quote may start at any of its first 3 words (the
    first may be misread). ``index`` is ``_quote_index(tokens)``, passed in when
    mapping many facts."""
    words = _quote_words(snippet)
    if len(words) < _QUOTE_MIN_WORDS:
        return None
    need = math.ceil(_QUOTE_MIN * len(words))
    best = None  # ((found, -skipped), page, positions, seq)
    for page, (seq, at) in (index if index is not None else _quote_index(tokens)).items():
        for j0 in range(min(3, len(words) - need + 1)):
            for start in at.get(words[j0], ()):
                found, pos, skipped, missing = [start], start, 0, j0
                for w in words[j0 + 1:]:
                    nxt = next((p for p in range(pos + 1, min(len(seq), pos + 2 + _QUOTE_SKIP)) if seq[p][0] == w),
                               None)
                    if nxt is None:
                        missing += 1
                        if len(words) - missing < need:
                            break
                        continue
                    skipped += nxt - pos - 1
                    pos = nxt
                    found.append(nxt)
                if len(found) >= need:
                    key = (len(found), -skipped)
                    if best is None or key > best[0]:
                        best = (key, page, found, seq)
    if best is None:
        return None
    (n, _), page, found, seq = best
    matched: list[dict] = []
    for p in found:
        if not any(seq[p][1] is t for t in matched):
            matched.append(seq[p][1])
    return page, matched, n / len(words)


def _xc(token: dict) -> float:
    b = token["bbox"]
    return (b[0] + b[2]) / 2


# The tilt is measured from at least this many runs of words (lines), each of at
# least _MIN_RUN words; fewer and the page is taken as level.
_MIN_RUNS = 3
_MIN_RUN = 3
# A tilt steeper than this is not a scan's tilt but a measuring error; the page
# is taken as level. It is dy/dx in page-normalized units, so the angle depends on
# the page's shape: about 7° on a portrait US Letter page, 4° on a landscape one.
_MAX_SLOPE = 0.1


def _next_word(t: dict, toks: list[dict], grid: YBuckets) -> dict | None:
    """The word right after ``t`` on its line: close on the right, at about the
    same height, in the same text size."""
    h = t["bbox"][3] - t["bbox"][1]
    if h <= 0:
        return None
    right = [u for u in (toks[i] for i in grid.near(_yc(t) - h / 2, _yc(t) + h / 2)) if u is not t
             and -0.2 * h <= u["bbox"][0] - t["bbox"][2] <= 3 * h
             and abs(_yc(u) - _yc(t)) < h / 2
             and 0.6 * h <= u["bbox"][3] - u["bbox"][1] <= 1.6 * h]
    return min(right, key=lambda u: u["bbox"][0]) if right else None


def _fit_slope(run: list[dict]) -> float | None:
    """Least-squares slope of a run of words' centres — over the whole run, so
    OCR's word-to-word height jitter averages out."""
    xs, ys = [_xc(t) for t in run], [_yc(t) for t in run]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var if var > 0 else None


def _page_slope(toks: list[dict]) -> float:
    """A page's tilt, as dy/dx in normalized coordinates. A scan or a phone photo
    is often tilted a degree or more, so a row's y drifts from its left end to its
    right. Words are chained to the next word on their line; the tilt is the
    median slope fitted through each run of _MIN_RUN or more words. A word joins
    one run only, so two readings of a word (kept by the OCR merge) that both lead
    to the same next word don't count that line twice."""
    grid = YBuckets([t["bbox"] for t in toks])
    nxt = {id(t): u for t in toks if (u := _next_word(t, toks, grid)) is not None}
    followed = {id(u) for u in nxt.values()}
    slopes, used = [], set()
    for t in toks:
        if id(t) in followed or id(t) not in nxt:
            continue  # not the start of a run
        run = [t]
        used.add(id(t))
        while id(run[-1]) in nxt and id(nxt[id(run[-1])]) not in used:
            run.append(nxt[id(run[-1])])
            used.add(id(run[-1]))
        if len(run) >= _MIN_RUN and (slope := _fit_slope(run)) is not None:
            slopes.append(slope)
    if len(slopes) < _MIN_RUNS:
        return 0.0
    slopes.sort()
    slope = slopes[len(slopes) // 2]
    return slope if abs(slope) <= _MAX_SLOPE else 0.0


def _rows(tokens: list[dict]) -> list[tuple[int, list[dict]]]:
    """Group tokens into visual rows (per page), each sorted by x.

    Rows follow the page's tilt (_page_slope): each token is compared at the
    height it would have on a level page, so a tilted row's name on the left and
    its value on the right stay one row. A token joins the row when that height is
    close to the row's *first* token's — within half that token's height (capped
    at _ROW_TOL). Comparing to the previous token instead lets OCR's height jitter
    chain a dense paragraph's lines into one "row"."""
    rows: list[tuple[int, list[dict]]] = []
    for page in sorted({t["page"] for t in tokens}):
        toks = [t for t in tokens if t["page"] == page]
        slope = _page_slope(toks)

        def level(t: dict, slope: float = slope) -> float:
            return _yc(t) - slope * _xc(t)

        cur: list[dict] = []
        anchor, tol = 0.0, _ROW_TOL
        for t in sorted(toks, key=level):
            if cur and level(t) - anchor > tol:
                rows.append((page, sorted(cur, key=lambda x: x["bbox"][0])))
                cur = []
            if not cur:
                height = t["bbox"][3] - t["bbox"][1]
                anchor, tol = level(t), min(_ROW_TOL, height / 2) if height > 0 else _ROW_TOL
            cur.append(t)
        if cur:
            rows.append((page, sorted(cur, key=lambda x: x["bbox"][0])))
    return rows


def _number(text: str) -> float | None:
    """A token's numeric value, ignoring operators and thousands separators ("<0.5" → 0.5)."""
    try:
        return float(re.sub(r"[^\d.\-]", "", text.replace(",", "")) or "x")
    except ValueError:
        return None


def _fact_values(payload: dict) -> tuple[set[float], set[str]]:
    """The fact's own value, as numbers and as normalized words, to recognise its row.
    A one-letter word is a flag ("15 H"), not the value: an "H" in a sentence must
    not pass for the fact's value."""
    numbers, words = set(), set()
    for key in ("value_as_number", "value"):
        v = payload.get(key)
        if isinstance(v, int | float) and not isinstance(v, bool):
            numbers.add(float(v))
    for key in ("value_source_value", "value_as_string", "value"):
        v = payload.get(key)
        if isinstance(v, str) and v.strip():
            words.update(w for w in _words(v) if len(w) > 1 or w.isdigit())
            n = _leading_number(v)
            if n is not None:
                numbers.add(n)
    return numbers, words


_A_NUMBER = r"(-?(?:\d[\d,]*(?:\.\d+)?|\.\d+))"
_LEADING_NUMBER = re.compile(r"\s*[<>=≤≥~±+]*\s*" + _A_NUMBER)
_ANY_NUMBER = re.compile(r"(?<![\w.])" + _A_NUMBER)


def _leading_number(text: str) -> float | None:
    """The value's number: the one its text starts with ("120 H" → 120, "<0.5" →
    0.5, ".5", "5 ft 8 in" → 5), else the first one in it ("VAF 18%" → 18,
    "Positive (45%)" → 45), or None. Never every digit run together, which turned
    "5 ft 8 in" into 58 and "0 per 1,104,321 cells" into 1104321 — nor the first
    part of a date, ratio or titer ("03/04/2019", "1:160"), which would match
    every "3" or "1" on the page."""
    m = _LEADING_NUMBER.match(text) or _ANY_NUMBER.search(text)
    if not m or _PART_OF_MORE.match(text, m.end()):
        return None
    return float(m.group(1).replace(",", ""))


_PART_OF_MORE = re.compile(r"\s*[/:-]\s*\d")


# A token that is a number: an optional comparison or sign, digits with decimal
# points or thousands separators, then optionally a flag or unit OCR glued on
# ("<0.5", "1,104,321", "105H", "12.3*", "140mmol/L"). Not a word with a digit in
# it ("B5", "2-OH-E1").
_NUMERIC = re.compile(r"[<>=≤≥~±+\-]*\d[\d.,]*(?:[a-zµ*]+(?:/[a-zµ]+)?)?")


def _has_fact_value(tokens: list[dict], numbers: set[float], words: set[str]) -> bool:
    """Any token is the fact's value: one of its words, or its number. Only a token
    that is a number counts as one — "B5" in "vitamins C and B5" is not 5."""
    for t in tokens:
        txt = _norm(t["text"])
        if txt in words or (numbers and _NUMERIC.fullmatch(txt) and _number(txt) in numbers):
            return True
    return False


def _name_words(payload: dict) -> list[str]:
    for k in _NAME_KEYS:
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return _words(v)
    return []


# An abbreviation in brackets: capital letters (digits and marks allowed), at
# most this many letters and digits — "LH", "6-OHMS", "THF + THE"; not a
# qualifier or unit ("Calculated", "Serum", "mg/dL").
_ABBREV_LEN = 12


def _is_abbreviation(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and all(ch.isupper() for ch in letters) and sum(ch.isalnum() for ch in text) <= _ABBREV_LEN


def _name_variants(payload: dict) -> list[tuple[list[str], bool]]:
    """The forms a fact's name may take on the page, most specific first, each
    with whether a row found by it must hold the fact's value. An extractor often
    adds a bracketed abbreviation or qualifier the report prints differently:
    "Melatonin (6-OHMS)" as "Melatonin"; "Luteinizing hormone (LH)" wrapped as
    "Luteinizing hormone" / "(LH)" in its cell; "Follicle stimulating hormone
    (FSH)" as "Follicle stimulating" / "hormone (FSH)". So:
    1. the full name;
    2. without the bracket;
    3. the abbreviation alone;
    4. the first two words of a longer name (a wrapped cell's first line) — only
       on a row that holds the fact's value, since other tests can start the same
       way ("Thyroid stimulating immunoglobulin" for "Thyroid stimulating hormone").
    Only word-like words count — a lone "+" or "-" is often not read at all."""
    raw = next((payload[k] for k in _NAME_KEYS if isinstance(payload.get(k), str) and payload[k].strip()), "")
    variants: list[tuple[list[str], bool]] = []

    def add(text: str, needs_value: bool = False) -> None:
        words = [_fold(w) for w in _words(text) if _wordlike(w)]  # compared folded, as OCR may misread
        if words and all(words != v for v, _ in variants):
            variants.append((words, needs_value))

    add(raw)
    base = re.sub(r"\([^)]*\)", " ", raw)
    add(base)
    for inner in re.findall(r"\(([^)]*)\)", raw):
        if _is_abbreviation(inner):
            add(inner)
    base_words = [w for w in _words(base) if _wordlike(w)]
    if len(base_words) >= 3:
        add(" ".join(base_words[:2]), needs_value=True)
    return variants


def _row_has_name(row: list[dict], name_words: list[str]) -> bool:
    """Every name word appears in the row (as a token or a token substring —
    forgiving of Doc AI splitting or joining punctuation). A word of one or two
    characters must be a whole word of a token ("pg" of "Pg/E2"), not just inside
    one: "2" of "Cortisol 2" is inside "2.0", and a short word is inside almost
    anything. Both sides are folded (_fold)."""
    texts = [_fold(_norm(t["text"])) for t in row]
    whole = {w for w, _ in _subwords(row)} | set(texts)
    return all(w in whole or (len(w) > _SHORT_NAME_WORD and any(w in tx for tx in texts))
               for w in map(_fold, name_words))


_SHORT_NAME_WORD = 2


def _data_segment(row: list[dict], name_words: list[str], numbers: AbstractSet[float],
                  value_words: AbstractSet[str]) -> list[dict]:
    """Tokens from the first name token through the value/range/units, stopping at
    the first long prose word that follows a numeric token. The name's own words
    don't count as that number ("Estrone (E1)", "2-OH-E1"), and the segment
    reaches the fact's own value when at most _MAX_BETWEEN words lie between the
    name and it — a result's text can sit there ("Below luteal range" on a DUTCH
    report); a sentence that happens to hold the same number is longer."""
    # The name starts at a token that is one of its words, or that begins with the
    # first one when that word is long enough to be distinctive — OCR joins a
    # label and its value ("Glucose:95").
    name_words = [_fold(w) for w in name_words]  # compared folded (idempotent), as OCR may misread
    lead = name_words[0] if name_words and len(name_words[0]) >= 4 else None
    folded = [_fold(_norm(t["text"])) for t in row]
    start = next((i for i, f in enumerate(folded) if f in name_words or (lead and f.startswith(lead))), None)
    if start is None:
        return []
    name_end = start  # the name's last token — never a number, which is the value
    while (name_end + 1 < len(row) and folded[name_end + 1] in name_words
           and not _NUMERIC.fullmatch(_norm(row[name_end + 1]["text"]))):
        name_end += 1
    own = [i for i in range(name_end + 1, min(len(row), name_end + 2 + _MAX_BETWEEN))
           if _has_fact_value([row[i]], numbers, value_words)]
    reach = own[0] if own else start  # the segment runs at least this far
    seg: list[dict] = []
    seen_num = False
    for i, t in enumerate(row[start:], start):
        txt = _norm(t["text"])
        if i > reach and seen_num and txt.isalpha() and len(txt) > _PROSE_LEN:
            break
        seg.append(t)
        if folded[i] not in name_words and any(ch.isdigit() for ch in txt):
            seen_num = True
    return seg


def _has_number(tokens: list[dict]) -> bool:
    return any(any(ch.isdigit() for ch in _norm(t["text"])) for t in tokens)


def record_to_bbox(rec, tokens: list[dict], rows: list[tuple[int, list[dict]]] | None = None,
                   quotes: QuoteIndex | None = None, slopes: dict[int, float] | None = None) -> dict | None:
    """Locate a fact's row and return every box in its data segment. Falls back to
    snippet matching when the fact has no recognizable name / row. ``rows`` is
    ``_rows(tokens)``, ``quotes`` is ``_quote_index(tokens)`` and ``slopes`` a
    cache of pages' tilts (filled as needed), passed in when mapping many facts so
    they're worked out once."""
    payload = rec.payload or {}
    snippet = (rec.provenance or {}).get("snippet", "")
    numbers, value_words = _fact_values(payload)
    if rows is None:
        rows = _rows(tokens)
    if slopes is None:
        slopes = {}
    qwords = _quote_words(snippet)
    telling = set(qwords) - _COMMON  # the quote's words that tell rows apart
    best = None  # (score, page, row, segment)
    # Rows found by every form of the name compete together, so a prose line
    # holding the full name can't beat the table row a shorter form finds with the
    # fact's value.
    for rank, (name_words, needs_value) in enumerate(_name_variants(payload)):
        for page, row in rows:
            if not _row_has_name(row, name_words):
                continue
            seg = _data_segment(row, name_words, numbers, value_words)
            if not seg:
                continue
            # The row that carries the fact's own value wins — a name is also
            # mentioned in summary prose, often leading a line. Then the row that
            # shares the most words with the fact's quote: of a heading listing
            # genes and the sentence quoted about them, the sentence; of four
            # timed rows of one test, the quoted time. Then the more specific
            # form of the name. Then: a data row opens with the name (left edge)
            # and carries some value, where a prose mention does neither; then the
            # earliest/topmost such row (the main table beats later repeats). A
            # mis-extracted value just falls through to those rules.
            own_value = _has_fact_value(seg[1:], numbers, value_words)
            if needs_value and not own_value:
                continue
            seg = _through_quote(row, seg, qwords)
            # Counted over the fact's own segment, not the whole visual row (which
            # can run into another column), and without common words.
            shared = len(telling & {w for w, _ in _subwords(seg)})
            leading = seg[0]["bbox"][0] - min(t["bbox"][0] for t in row) <= _LEADING_TOL
            has_value = _has_number(seg[1:])
            row_yc = sum(_yc(t) for t in row) / len(row)
            score = (own_value, shared, -rank, leading, has_value, -page, -row_yc)
            if best is None or score > best[0]:
                best = (score, page, row, seg, name_words)
    covered, own_row = 0.0, False
    if best is not None:
        (own_row, *_), page, row, seg, best_name = best
        covered = _share_found(qwords, seg)
    # No row holds the name with the fact's value: a table cell (the value, with
    # its label and header around it) — "Waist" over "30 in" in a label grid,
    # where the row "Height Waist" holds the name but not the value. On the best
    # row's page — or elsewhere when it covers clearly more of the quote than that
    # row ("Weight" over "155 lb" on page 1, not the checklist's "Weight Gain -
    # Hips" on page 4). A word value only when no row holds the name at all.
    cell = (_table_cell(payload, rows, numbers, value_words, tokens, words_too=best is None, slopes=slopes)
            if not own_row else None)
    if best is not None and cell is not None and cell[0] != page \
            and _share_found(qwords, cell[1]) < covered + _QUOTE_BETTER:
        cell = None
    # The quote's own run, unless the row already covers so much of it that the
    # run couldn't do clearly better.
    run = _quote_run(snippet, tokens, quotes) if covered + _QUOTE_BETTER <= 1 else None
    if best is not None and cell is not None:
        # The cell, unless the quote places the fact itself: a run that holds no
        # other value ("Height Waist / 5 ft 8 in 30 in" holds 8), or an exact
        # match long enough to be the fact's (not "155" found anywhere) on the
        # row's or the cell's page.
        if run is not None and not _has_other_values(run[1], numbers, value_words):
            return {"page": run[0], "rects": _rects(run[1], one_row=False)}
        exact = snippet_to_bbox(snippet, tokens) if len(qwords) >= _QUOTE_MIN_WORDS else None
        if exact is not None and exact["page"] in (page, cell[0]):
            return exact
        cpage, cell_tokens = cell
        return {"page": cpage, "rects": _rects(cell_tokens, one_row=False, page_tokens=_on_page(tokens, cpage))}
    if best is not None and (run is None or run[2] < covered + _QUOTE_BETTER):
        if not own_row and numbers:  # its value wasn't read: box where the row's value column is
            seg = _to_value_column(rows, page, row, seg, best_name)
        return {"page": page, "rects": _rects(seg)}
    # No row holds the name. A table cell beats a quote run that spans other
    # values too — a quote of a whole legend would box every cell for each fact.
    if run is not None and not (cell is not None and _has_other_values(run[1], numbers, value_words)):
        page, matched, _ = run  # the quote covers clearly more than any row: a sentence, a label over its value
        # Its gaps are filled even over other words: those are often the quote's own
        # words, misread ("04" for "0.4" between "ng/mL" and "0.27").
        return {"page": page, "rects": _rects(matched, one_row=False)}
    exact = snippet_to_bbox(snippet, tokens)
    if exact is not None or cell is None:
        return exact
    page, cell_tokens = cell
    # A gap that holds another word stays open: between the row label and the
    # value lie the row's other cells ("47.2%" between "Percentages" and "15.8%").
    return {"page": page, "rects": _rects(cell_tokens, one_row=False, page_tokens=_on_page(tokens, page))}


def _on_page(tokens: list[dict], page: int) -> list[dict]:
    return [t for t in tokens if t["page"] == page]


# The value column is taken from rows up to this many above and below the fact's
# row, within this distance (page-normalized).
_COLUMN_ROWS = 2
_COLUMN_NEAR = 0.05
# A row of the same table has a word starting within this of the fact's name.
_COLUMN_ALIGN = 0.03


def _to_value_column(rows: list[tuple[int, list[dict]]], page: int, row: list[dict], seg: list[dict],
                     name_words: list[str] = ()) -> list[dict]:
    """The segment, run on into the row's value column when OCR didn't read its
    value: no number follows the name, but the rows around it have one to the
    right — their values' column. ZRT symptom chart: "Low Cortisol" with "40%"
    unread, between "Androgens … 4%" and "High Cortisol 25%". Only rows of the
    same table count — those that start where the fact's row starts, not another
    column's lines beside it. The column's place is their median; its height
    follows their tilt. Adds a word-less box there, which the box's gap filling
    joins to the name."""
    # A number after the name — a numeric token that isn't one of the name's own
    # words ("Cortisol 2"), nor a digit inside a word ("B12").
    name = {_fold(w) for w in name_words}
    after_name = [t for t in seg[1:] if _fold(_norm(t["text"])) not in name]
    if not seg or any(_NUMERIC.fullmatch(_norm(t["text"])) for t in after_name):
        return seg
    idx = next((i for i, (p, r) in enumerate(rows) if p == page and r is row), None)
    if idx is None:
        return seg
    end = seg[-1]["bbox"]
    yc_row = sum(_yc(t) for t in row) / len(row)
    start = seg[0]["bbox"][0]  # where the fact's name starts — its table's label column
    found = []  # (value box, slope from the row's first word to it)
    for j in range(idx - _COLUMN_ROWS, idx + _COLUMN_ROWS + 1):
        if j == idx or not 0 <= j < len(rows) or rows[j][0] != page:
            continue
        other = rows[j][1]
        if abs(sum(_yc(t) for t in other) / len(other) - yc_row) > _COLUMN_NEAR:
            continue
        if not any(abs(t["bbox"][0] - start) <= _COLUMN_ALIGN for t in other if t["bbox"][2] <= end[2]):
            continue  # not a row of this table: no label where the fact's starts
        nums = [t for t in other if t["bbox"][0] > end[2] and _NUMERIC.fullmatch(_norm(t["text"]))]
        if nums:
            v = min(nums, key=lambda t: t["bbox"][0])
            dx = _xc(v) - _xc(other[0])
            found.append((v["bbox"], (_yc(v) - _yc(other[0])) / dx if dx > 0 else 0.0))
    if not found:
        return seg

    def median(xs: list[float]) -> float:
        xs = sorted(xs)
        return xs[len(xs) // 2]

    x0, x1 = median([b[0] for b, _ in found]), median([b[2] for b, _ in found])
    if x0 - end[2] > _MAX_GAP:
        return seg
    drop = median([s for _, s in found]) * ((x0 + x1) / 2 - (end[0] + end[2]) / 2)  # the tilt, name to column
    return seg + [{"page": page, "text": "", "bbox": [x0, end[1] + drop, x1, end[3] + drop]}]


def _has_other_values(tokens: list[dict], numbers: AbstractSet[float], value_words: AbstractSet[str]) -> bool:
    """Do the tokens hold a number that isn't the fact's value?"""
    return any(_NUMERIC.fullmatch(_norm(t["text"])) and not _has_fact_value([t], numbers, value_words)
               for t in tokens)


def _squash(word: str) -> str:
    return "".join(ch for ch in word if ch.isalnum())


# A table cell's name may be spread over the lines up to this far above its value
# (page-normalized, tilt taken out): a row label wrapped onto two lines, a column
# header. Its words lie at most _CELL_LEFT to the value's left (the label column)
# and _CELL_SLACK to its right (a header a little wider than the value).
_CELL_ABOVE = 0.06
_CELL_LEFT = 0.25
_CELL_SLACK = 0.03
# A token stands for a name word that it ends with after at most this many
# letters of noise: a legend swatch OCR reads as a letter ("■4-OH" as "M40H").
_CELL_NOISE = 2


def _cell_word(token: dict, word: str) -> bool:
    """Does the token read as the (squashed, folded) name word? Exactly, or with a
    swatch's letter or two before it — never a digit ("12-OH" is not "2-OH"), nor
    a longer word that only contains it ("2-OH-E1")."""
    raw = _squash(_norm(token["text"]))
    seen = _squash(_fold(_norm(token["text"])))
    if seen == word:
        return True
    noise = len(seen) - len(word)
    return 0 < noise <= _CELL_NOISE and seen.endswith(word) and raw[:noise].isalpha()


# A value's unit or flag follows it within this gap ("30" "in", "155" "lb").
_TAIL_GAP = 0.03
# A word value is looked for as a cell only when this short ("Negative", "O+").
_CELL_WORD_VALUE = 2


def _value_tail(row: list[dict], v: dict, value_words: AbstractSet[str]) -> list[dict]:
    """The words right after a value token in its row that are part of the value
    (its unit or flag: "30 in", "155 lb", "120 H"), up to the first that isn't.
    ``value_words`` are all the words of the value's text, one-letter flags too."""
    tail, last = [], v
    folded = {_fold(w) for w in value_words}  # "Ib" read for "lb"
    for t in sorted((t for t in row if t["bbox"][0] >= v["bbox"][2]), key=lambda t: t["bbox"][0]):
        if t["bbox"][0] - last["bbox"][2] > _TAIL_GAP or _fold(_norm(t["text"])) not in folded:
            break
        tail.append(t)
        last = t
    return tail


def _table_cell(payload: dict, rows: list[tuple[int, list[dict]]], numbers: AbstractSet[float],
                value_words: AbstractSet[str], tokens: list[dict],
                words_too: bool = False, slopes: dict[int, float] | None = None) -> tuple[int, list[dict]] | None:
    """A fact whose name no single row holds, found as a table cell: its own value,
    and every word of its name either in the value's row to its left (the row
    label) or in the lines just above it within the value's column or the label
    column (a wrapped label, a column header) — each word the nearest such token
    to the value. DUTCH page 3: "Patient Percentages 2-OH" is the label "Patient" /
    "Percentages" left of 47.2% and the header "2-OH" above it. Every form of the
    name is tried (the fuller wins a tie); its common words are left out. The
    fact's own value is required: its number — never a unit word — or, with
    ``words_too`` (no row holds the name at all), a value of at most
    _CELL_WORD_VALUE words ("Negative" under "HIV screen"). A word value found
    beside a row holding the name is prose, not a cell ("son" of a proxy's
    alternate agent); a word value anchors on its first word ("Not" of "Not
    detected"). A value on another row than its name words must sit right under
    or over one of them (a label grid, a column header) — a name in a row and an
    equal number on the row below, further right, is not a cell. ``slopes``
    caches pages' tilts across facts. Returns (page, name tokens + value + its
    unit or flag)."""
    word_value = words_too and not numbers and 0 < len(value_words) <= _CELL_WORD_VALUE
    if not numbers and not word_value:
        return None
    value_text = next((payload[k] for k in ("value_source_value", "value_as_string")
                       if isinstance(payload.get(k), str) and payload[k].strip()), "")
    tail_words = set(_words(value_text))
    first_word = _fold(next(iter(_words(value_text)), ""))
    names = []
    for words, _ in _name_variants(payload):
        # Letters and digits only: a cell's header is often small print beside a
        # legend swatch, which OCR reads with the hyphen lost ("■2-OH" as "Mi20H").
        name = [s for w in words if w not in _COMMON and (s := _squash(w))]
        if name:
            names.append(name)
    if not names:
        return None
    slopes = {} if slopes is None else slopes

    def level(t: dict) -> float:  # the token's height on a level page (_rows' order)
        if t["page"] not in slopes:
            slopes[t["page"]] = _page_slope([u for u in tokens if u["page"] == t["page"]])
        return _yc(t) - slopes[t["page"]] * _xc(t)

    def is_value(t: dict) -> bool:
        if numbers:
            return bool(_NUMERIC.fullmatch(_norm(t["text"]))) and _number(_norm(t["text"])) in numbers
        return bool(first_word) and _fold(_norm(t["text"])) == first_word

    def lines_up(names_picked: list[dict], v: dict, row: list[dict]) -> bool:
        above = [t for t in names_picked if not any(t is r for r in row)]
        return not above or any(t["bbox"][0] < v["bbox"][2] and v["bbox"][0] < t["bbox"][2] for t in above)

    best = None  # ((form, distance), page, tokens)
    for idx, (page, row) in enumerate(rows):
        for v in row:
            if not is_value(v):
                continue
            vx, vy = _xc(v), _yc(v)

            def in_reach(t: dict, v: dict = v) -> bool:
                return v["bbox"][0] - _CELL_LEFT <= t["bbox"][0] and t["bbox"][0] <= v["bbox"][2] + _CELL_SLACK

            context = [t for t in row if t["bbox"][2] <= v["bbox"][0] and in_reach(t)]
            i = idx - 1
            while i >= 0 and rows[i][0] == page and level(v) - sum(map(level, rows[i][1])) / len(rows[i][1]) \
                    <= _CELL_ABOVE:
                context += [t for t in rows[i][1] if in_reach(t)]
                i -= 1
            for form, name in enumerate(names):
                picked, total = [], 0.0
                for w in name:
                    near = [t for t in context if _cell_word(t, w)]
                    if not near:
                        break
                    t = min(near, key=lambda t: math.hypot(_xc(t) - vx, _yc(t) - vy))
                    total += math.hypot(_xc(t) - vx, _yc(t) - vy)
                    if not any(t is p for p in picked):
                        picked.append(t)
                else:
                    if lines_up(picked, v, row) and (best is None or (form, total) < best[0]):
                        best = ((form, total), page, picked + [v] + _value_tail(row, v, tail_words))
                    break  # the fullest form found at this value
    if best is None:
        return None
    _, page, cell = best
    # In reading order: _rects(one_row=False) fills only between consecutive words.
    return page, sorted(cell, key=lambda t: (_yc(t), t["bbox"][0]))


# Words too common to tell one row from another by the quote they share.
_COMMON = frozenset(_fold(w) for w in "a an and are as at be by for from in is it of on or the to was were with".split())


def _share_found(qwords: list[str], tokens: list[dict]) -> float:
    """The share of the quote's words (repeats counted, as _quote_run counts
    them) that the tokens hold."""
    have = {w for w, _ in _subwords(tokens)}
    return sum(w in have for w in qwords) / len(qwords) if qwords else 0.0


def _through_quote(row: list[dict], seg: list[dict], qwords: list[str]) -> list[dict]:
    """The segment, run on along its row both ways while the row keeps following
    the fact's quote: the extractor quoted the row it read ("TP53 c.743G>A …
    18.0% Pathogenic"), so the box shouldn't stop at a word the stop rule took for
    prose, nor start at the name when the quote starts before it ("No variants
    detected in ATM, …"). It follows the quote's words in order, with at most
    _QUOTE_SKIP other words between two of them, and stops at a gap wider than
    _MAX_GAP (a gutter) — so a common word further along, in another cell or
    column, can't stretch it."""
    if not qwords or not seg:
        return seg
    qwords = [_fold(w) for w in qwords]  # idempotent: callers may pass them folded or not
    at = [i for i, t in enumerate(row) if any(t is s for s in seg)]
    first, end = min(at), max(at)
    have = {w for w, _ in _subwords(seg)}
    reached = [j for j, w in enumerate(qwords) if w in have]
    if not reached:
        return seg
    last = _follow(row, qwords, end, max(reached), +1)
    # Back from the quote's word the segment starts with — not merely the
    # quote's first word the segment holds: a word can recur ("No variants …
    # (no BTK-inhibitor …").
    head = _token_words(seg[0])
    k0 = next((j for j, w in enumerate(qwords) if w in head), None)
    start = _follow(row, qwords, first, k0, -1) if k0 is not None else first
    return row[start:first] + seg + row[end + 1 : last + 1]


def _follow(row: list[dict], qwords: list[str], i0: int, k: int, step: int) -> int:
    """From row[i0] (at the quote's word k), the furthest row index — going right
    (step +1) or left (-1) — reached while the row follows the quote's words in
    that direction."""
    best, misses, i = i0, 0, i0 + step
    while 0 <= i < len(row):
        left, right = (row[i - 1], row[i]) if step > 0 else (row[i], row[i + 1])
        if right["bbox"][0] - left["bbox"][2] > _MAX_GAP:
            break
        words = _token_words(row[i])
        window = range(k + step, k + step * (2 + _QUOTE_SKIP), step)
        nxt = next((j for j in window if 0 <= j < len(qwords) and qwords[j] in words), None)
        if nxt is None:
            misses += 1
            if misses > _QUOTE_SKIP:
                break
        else:
            k, best, misses = nxt, i, 0
        i += step
    return best


def _rects(tokens: list[dict], one_row: bool = True, page_tokens: list[dict] | None = None) -> list[list[float]]:
    """The tokens' boxes (a word the OCR merge kept twice is one box), and the
    gaps between them filled:
    - one_row: across the fact's row (its segment is the row's run of words);
    - else (a quote over lines, a table cell): only between consecutive words
      (in reading order) on the same line — and, given ``page_tokens`` (a table
      cell), only where no other word of the page sits in the gap: a cell's label
      reads as one band, while the row's other cells between its label and its
      value stay unmarked."""
    rects: list = []
    for t in tokens:
        if t["bbox"] not in rects:
            rects.append(t["bbox"])
    if one_row:
        return rects + _gap_pieces(tokens)
    pieces = []
    for a, b in zip(tokens, tokens[1:]):
        if b["bbox"][0] > a["bbox"][2] and _same_line(a, b) \
                and not any(_in_gap(u, a, b) for u in page_tokens or () if u is not a and u is not b):
            pieces += _gap_pieces([a, b])
    return rects + pieces


def _same_line(a: dict, b: dict) -> bool:
    ha, hb = a["bbox"][3] - a["bbox"][1], b["bbox"][3] - b["bbox"][1]
    return min(a["bbox"][3], b["bbox"][3]) - max(a["bbox"][1], b["bbox"][1]) >= min(ha, hb) / 2


def _in_gap(u: dict, a: dict, b: dict) -> bool:
    """Does word u sit between a and b on their line?"""
    return a["bbox"][2] <= _xc(u) <= b["bbox"][0] and (_same_line(u, a) or _same_line(u, b))


# Gaps between a row's words wider than this are filled (the review UI already
# bridges narrower ones), in pieces at most _BAND_STEP wide.
_MIN_GAP = 0.012
_BAND_STEP = 0.02
# A gap wider than this (a third of the page) is left open: it is more likely a
# gutter between columns than a cell of the fact's row. The widest the corpus
# needs is a ZRT result bar, about 0.31.
_MAX_GAP = 0.35


def _gap_pieces(seg: list[dict]) -> list[list[float]]:
    """Boxes that fill the gaps between a row's words, so the fact reads as one
    band from its name to its last word. The band covers what OCR didn't read in
    between — a result printed white on a dark bar is the usual case. Each piece's
    top and bottom are interpolated between the two words it joins, so on a tilted
    page the band follows the row instead of spilling into the next."""
    toks = sorted(seg, key=lambda t: t["bbox"][0])
    pieces = []
    for a, b in zip(toks, toks[1:]):
        x0, x1 = a["bbox"][2], b["bbox"][0]
        if not _MIN_GAP < x1 - x0 <= _MAX_GAP:
            continue
        n = math.ceil((x1 - x0) / _BAND_STEP)
        for k in range(n):
            f = (k + 0.5) / n
            pieces.append([
                round(x0 + (x1 - x0) * k / n, 5),
                round(a["bbox"][1] + (b["bbox"][1] - a["bbox"][1]) * f, 5),
                round(x0 + (x1 - x0) * (k + 1) / n, 5),
                round(a["bbox"][3] + (b["bbox"][3] - a["bbox"][3]) * f, 5),
            ])
    return pieces


def map_record(rec, tokens: list[dict], rows: list[tuple[int, list[dict]]] | None = None,
               quotes: QuoteIndex | None = None, slopes: dict[int, float] | None = None) -> bool:
    """Set `provenance.bbox` for one ExtractionRecord from the tokens. Returns True
    if the stored value changed."""
    prov = dict(rec.provenance or {})
    box = record_to_bbox(rec, tokens, rows, quotes, slopes)
    if prov.get("bbox") == box:
        return False
    prov["bbox"] = box
    rec.provenance = prov
    rec.save(update_fields=["provenance", "updated_at"])
    return True


def populate_bboxes(doc) -> int:
    """Map every fact's row → bbox for a document whose geometry is ready.
    Returns the number of records updated. No-op if geometry isn't ready."""
    from apps.documents.models import DocumentGeometry, ExtractionRecord, GeometryStatus

    geom = DocumentGeometry.objects.filter(document=doc, status=GeometryStatus.READY).first()
    if geom is None:
        return 0
    tokens = geom.tokens or []
    records = list(ExtractionRecord.objects.filter(document=doc))
    # Once for the document, not once per fact; page tilts are filled in as needed.
    rows, quotes, slopes = _rows(tokens), _quote_index(tokens), {}
    updated = sum(map_record(rec, tokens, rows, quotes, slopes) for rec in records)
    located = sum(1 for rec in records if (rec.provenance or {}).get("bbox"))
    logger.info("geometry: mapped bboxes doc=%s located=%s/%s changed=%s",
                doc.id, located, len(records), updated)
    return updated


def remap_record(rec) -> None:
    """Re-map one record's bbox from its document's geometry, if ready (used when a
    reviewer edits a span or adds a fact)."""
    from apps.documents.models import DocumentGeometry, GeometryStatus

    geom = DocumentGeometry.objects.filter(document_id=rec.document_id, status=GeometryStatus.READY).first()
    if geom is not None:
        map_record(rec, geom.tokens or [])
