# /// script
# requires-python = ">=3.11"
# dependencies = ["django>=5", "httpx>=0.27", "numpy", "pillow", "pypdfium2", "pytesseract", "reportlab"]
# ///
"""Score fact boxes on the corpus's scans and photos against where each fact
really is (docs/scan-boxes-plan.md, step 0).

Every scan or photo here is a clean PDF that was rendered, tilted, blurred and
saved as an image (generate.py: scanify). The clean PDF's text layer gives
exact word positions; each scan page's rotation, scale and offset are worked
out from words found in both, and each fact's true position is carried onto
the scan. The boxes under test come from the real code: the Tesseract engine
(backend documents/geometry/engines.py) and the fact→box mapping (mapping.py),
run locally on the original file. Staging isn't touched except by `fetch`.

    uv run test-corpus/geometry_eval.py fetch <run dir>    # staging's facts → <run dir>/facts.json
    uv run test-corpus/geometry_eval.py score <run dir> [--out DIR] [--only 29,31]

A fact's true position:
  row   — a lab-style fact: its name (mapping's name fields) and its value, on one
          line of the clean page;
  text  — otherwise its quoted snippet, as a run of words (three or more);
  none  — neither found: reported as "no truth" and not scored.
Every place it occurs counts (a summary table can repeat a result); a box on
any of them is scored. Verdicts, best over those places:
  right   — the box covers the name and the value (row), or the text;
  partial — it covers the name or the value only, or part of the text;
  wrong   — it is somewhere else;
  none    — no box.

Prints counts only; the pages written to --out show the corpus's synthetic data.
"""
import json
import random
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "backend"))
sys.path.insert(0, str(ROOT))

from django.conf import settings  # noqa: E402

settings.configure(  # what engines.py reads — the defaults in config/settings/base.py
    GEOMETRY_ENGINES=["pdf_text", "tesseract"],
    GEOMETRY_RENDER_SCALE=2.0,
    GEOMETRY_OCR_SCALE=3.0,
    GEOMETRY_MIN_TEXT_CHARS=20,
    GEOMETRY_MAX_IMAGE_WIDTH=2000,
    GEOMETRY_TESSERACT_PASSES=["--psm 3", "--psm 11"],
    DOCAI_ENABLED=False,
    DOCAI_PROCESSOR_ID="",
)

from apps.documents.geometry import engines  # noqa: E402
from apps.documents.geometry.mapping import (  # noqa: E402
    _NUMERIC,
    _fact_values,
    _has_fact_value,
    _name_words,
    _norm,
    _number,
    _wordlike,
    record_to_bbox,
)

DOCS_DIR = ROOT / "documents"
STAGING = "https://cdew.onrender.com"


# ── which scans, and their clean originals ──────────────────────────────────

def scans() -> list[dict]:
    """``{file, clean: pdf bytes (lazy), pages: {scan page: clean page}}`` for each scan or photo."""
    import generate

    out = []
    for doc in generate.DOCS:
        if doc["fmt"] in ("scan-pdf", "png", "photo"):
            out.append({"file": doc["file"], "clean": lambda d=doc: generate.build_pdf(d), "pages": None})
        if doc.get("twin_scan"):
            out.append({"file": Path(doc["file"]).stem + "_scan.pdf",
                        "clean": lambda d=doc: (DOCS_DIR / d["file"]).read_bytes(), "pages": None})
    for v in generate.VENDOR:
        pages = {1: v.get("page", 0) + 1} if v["fmt"] == "photo" else None
        out.append({"file": v["file"], "clean": lambda v=v: (DOCS_DIR / v["src"]).read_bytes(), "pages": pages})
    return [s for s in out if (DOCS_DIR / s["file"]).exists()]


def mime_of(name: str) -> str:
    return {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg"}[Path(name).suffix]


# ── fetch: staging's facts for the run's scans ──────────────────────────────

def fetch(run_dir: Path) -> None:
    import os

    from load import Api

    token = os.environ.get("CDEW_REFRESH") or (
        (ROOT / ".refresh").read_text().strip() if (ROOT / ".refresh").exists() else "")
    if not token:
        sys.exit("no refresh token: set CDEW_REFRESH or write it to test-corpus/.refresh")
    api = Api(STAGING, token)
    results = json.loads((run_dir / "results.json").read_text())
    ids = {r["file"]: r["id"] for r in results["documents"] if r.get("id")}  # none: the upload failed
    out = {}
    for s in scans():
        if s["file"] not in ids:
            continue
        facts = api.get(f"/documents/{ids[s['file']]}/extractions/")
        out[s["file"]] = [{"object_type": f["object_type"], "payload": f["payload"],
                           "snippet": (f["provenance"] or {}).get("snippet", "")} for f in facts]
        print(f"{s['file']:46} {len(facts):3} facts", flush=True)
    (run_dir / "facts.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"wrote {run_dir / 'facts.json'}")


# ── words ───────────────────────────────────────────────────────────────────

def subwords(tokens: list[dict]) -> list[dict]:
    """Tokens split on '/' like mapping._words, word-like only, each keeping its token's box."""
    out = []
    for t in tokens:
        for part in re.split(r"[\s/]+", t["text"]):
            w = _norm(part)
            if w and _wordlike(w):
                out.append({**t, "w": w})
    return out


def ocr_words(image, config: str) -> list[dict]:
    """Tesseract's words on one page image, in pixels (for registration only)."""
    import pytesseract

    d = pytesseract.image_to_data(image, config=config, output_type=pytesseract.Output.DICT)
    out = []
    for i, text in enumerate(d["text"]):
        w = _norm(text)
        if w and float(d["conf"][i]) >= 0 and len(w) >= 3 and any(c.isalpha() for c in w):
            x, y, bw, bh = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
            out.append({"w": w, "c": (x + bw / 2, y + bh / 2)})
    return out


# ── registration: clean page (points) → scan page (pixels) ──────────────────

def _solve(src, dst):
    """Similarity transform x = aX - bY + tx, y = bX + aY + ty, least squares."""
    import numpy as np

    A, b = [], []
    for (X, Y), (x, y) in zip(src, dst):
        A += [[X, -Y, 1, 0], [Y, X, 0, 1]]
        b += [x, y]
    sol, *_ = np.linalg.lstsq(np.array(A, float), np.array(b, float), rcond=None)
    return tuple(sol)


def _apply(t, X, Y):
    a, b, tx, ty = t
    return a * X - b * Y + tx, b * X + a * Y + ty


def register(clean_words: list[dict], scan_passes: list[list[dict]], diag: float):
    """Fit the transform from words unique on the clean page and within an OCR
    pass (RANSAC, then least squares on the inliers). Returns (transform or
    None, distinct words that agree); None when fewer than 8 agree. A word read
    by both passes is one word, not two."""
    import math
    from collections import Counter

    cc = Counter(w["w"] for w in clean_words)
    cpos = {w["w"]: w["c"] for w in clean_words if cc[w["w"]] == 1 and len(w["w"]) >= 3}
    pairs = []  # (word, clean point, scan point)
    for scan_words in scan_passes:
        sc = Counter(w["w"] for w in scan_words)
        pairs += [(w["w"], cpos[w["w"]], w["c"]) for w in scan_words if sc[w["w"]] == 1 and w["w"] in cpos]
    if len({w for w, _, _ in pairs}) < 8:
        return None, len({w for w, _, _ in pairs})
    tol = 0.006 * diag
    rng = random.Random(0)
    best, best_words = [], 0
    for _ in range(600):
        (_, p1, q1), (_, p2, q2) = rng.sample(pairs, 2)
        if math.dist(p1, p2) < 20:
            continue
        t = _solve([p1, p2], [q1, q2])
        if abs(math.degrees(math.atan2(t[1], t[0]))) > 6:
            continue
        inl = [(w, p, q) for w, p, q in pairs if math.dist(_apply(t, *p), q) < tol]
        words = len({w for w, _, _ in inl})
        if words > best_words:
            best, best_words = inl, words
    if best_words < 8:
        return None, best_words
    return _solve([p for _, p, _ in best], [q for _, _, q in best]), best_words


# ── truth ───────────────────────────────────────────────────────────────────

def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _runs(words: list[dict], target: list[str]) -> list[list[dict]]:
    n = len(target)
    seq = [w["w"] for w in words]
    return [words[i : i + n] for i in range(len(seq) - n + 1) if seq[i : i + n] == target]


def truth_for(fact: dict, clean_pages: dict[int, list[dict]]) -> tuple[str, list[dict]]:
    """(kind, places) on the clean pages; each place ``{page, name, value}`` (row) or
    ``{page, text}`` — boxes normalized to the clean page."""
    payload = fact["payload"]
    name = [w for w in _name_words(payload) if _wordlike(w)]  # as subwords() keeps the page's words
    numbers, value_words = _fact_values(payload)

    def is_value(text: str) -> bool:
        # A numeric value matches only a token that is that number, so a unit word
        # can't stand in for it, nor a word with a digit in it ("B5").
        if numbers:
            return bool(_NUMERIC.fullmatch(_norm(text))) and _number(_norm(text)) in numbers
        return _has_fact_value([{"text": text}], numbers, value_words)

    places = []
    # A row: a number, or a short value ("Negative") — not a sentence-long value,
    # whose words recur around the name ("I do not want … mechanical ventilation").
    if name and (numbers or 0 < len(value_words) <= 3):
        for page, words in clean_pages.items():
            for run in _runs(words, name):
                nb = _union([w["bbox"] for w in run])
                yc, h = (nb[1] + nb[3]) / 2, nb[3] - nb[1]
                values = [w["bbox"] for w in words
                          if w["bbox"][0] >= nb[2] - 0.002 and abs((w["bbox"][1] + w["bbox"][3]) / 2 - yc) <= h
                          and is_value(w["text"])]
                if values:  # the nearest to the name, not a range bound or a prior result further on
                    places.append({"page": page, "name": nb, "value": min(values, key=lambda b: b[0]),
                                   "name_words": [w["bbox"] for w in run]})
    if places:
        return "row", places
    snippet = [w for w in (_norm(p) for p in re.split(r"[\s/]+", fact.get("snippet") or "")) if w and _wordlike(w)]
    if len(snippet) >= 3:
        for page, words in clean_pages.items():
            for run in _runs(words, snippet):
                places.append({"page": page, "text": _union([w["bbox"] for w in run]),
                               "words": [w["bbox"] for w in run]})
    return ("text", places) if places else ("none", [])


# ── scoring ─────────────────────────────────────────────────────────────────

def _covered(region, rects, margin=0.003) -> float:
    """Fraction of a region's sample points inside any box."""
    x0, y0, x1, y1 = region
    pts = [(x0 + (x1 - x0) * (i + 0.5) / 6, y0 + (y1 - y0) * (j + 0.5) / 3) for i in range(6) for j in range(3)]
    inside = sum(any(r[0] - margin <= x <= r[2] + margin and r[1] - margin <= y <= r[3] + margin for r in rects)
                 for x, y in pts)
    return inside / len(pts)


def _touches(region, rects, margin=0.003) -> bool:
    x0, y0, x1, y1 = region
    return any(r[0] - margin < x1 and x0 < r[2] + margin and r[1] - margin < y1 and y0 < r[3] + margin for r in rects)


def _words_covered(words, rects) -> float:
    """Share of the words at least half covered by the boxes — a name or quote
    that wraps onto a second line is judged word by word, not by one rectangle
    around both lines."""
    return sum(_covered(w, rects) >= 0.5 for w in words) / len(words) if words else 0.0


def verdict(kind: str, places: list[dict], box: dict | None) -> str:
    """Best over the fact's places. A box that only touches its name, value or
    text is partial; one that touches none of them is wrong."""
    if box is None:
        return "none"
    rank = {"right": 2, "partial": 1, "wrong": 0}
    best = "wrong"
    for p in places:
        if p["page"] != box["page"]:
            continue
        rects = box["rects"]
        if kind == "row":
            hits = (_words_covered(p["name_words"], rects) >= 0.5) + (_covered(p["value"], rects) >= 0.5)
            v = "right" if hits == 2 else "partial" if hits or _touches(p["name"], rects) or \
                _touches(p["value"], rects) else "wrong"
        else:
            v = "right" if _words_covered(p["words"], rects) >= 0.7 else \
                "partial" if _touches(p["text"], rects) else "wrong"
        if rank[v] > rank[best]:
            best = v
    return best


# ── drawing ─────────────────────────────────────────────────────────────────

def draw(image, places_by_fact, boxes_by_fact, verdicts, page: int, path: Path) -> None:
    """Truth in green (name, value or text), each fact's box in red (wrong),
    orange (partial) or blue (right), labelled with the fact's index."""
    from PIL import ImageDraw

    img = image.convert("RGB")
    if img.width > 1600:
        img = img.resize((1600, round(img.height * 1600 / img.width)))
    d = ImageDraw.Draw(img)
    W, H = img.size
    sc = lambda r: [r[0] * W, r[1] * H, r[2] * W, r[3] * H]  # noqa: E731
    for i, places in places_by_fact.items():
        for p in places:
            if p["page"] == page:
                for key in ("name", "value", "text"):
                    if key in p:
                        d.rectangle(sc(p[key]), outline=(0, 160, 0), width=1)
    colour = {"right": (0, 90, 255), "partial": (255, 140, 0), "wrong": (220, 0, 0), "no truth": (128, 128, 128),
              "unregistered": (128, 128, 128)}
    for i, box in boxes_by_fact.items():
        if box and box["page"] == page:
            for r in box["rects"]:
                d.rectangle(sc(r), outline=colour[verdicts[i]], width=2)
            d.text((sc(box["rects"][0])[0] - 16, sc(box["rects"][0])[1]), str(i), fill=colour[verdicts[i]])
    img.save(path)


# ── score ───────────────────────────────────────────────────────────────────

def score(run_dir: Path, out: Path | None, only: set[str] | None) -> None:
    import math

    facts_by_file = json.loads((run_dir / "facts.json").read_text())
    if out:
        out.mkdir(parents=True, exist_ok=True)
    cols = ("right", "partial", "wrong", "none", "no truth", "unregistered")
    totals = dict.fromkeys(cols, 0)
    report = []
    print(f"{'file':46} {'facts':>5} " + " ".join(f"{c[:8]:>8}" for c in cols) + "  words per page")
    for s in scans():
        if s["file"] not in facts_by_file or (only and s["file"][:2] not in only):
            continue
        content = (DOCS_DIR / s["file"]).read_bytes()
        mime = mime_of(s["file"])

        # The clean pages' words, by scan page.
        clean_layer = engines.pdf_text(s["clean"](), "application/pdf")
        clean_words = subwords(clean_layer["tokens"])
        sizes = {p["page"]: (p["width"], p["height"]) for p in clean_layer["pages"]}

        # Register each scan page to its clean page, and carry the truth over.
        images = list(engines.page_images(content, mime))
        page_map = s["pages"] or {n: n for n, _, _ in images}
        transforms, regs = {}, []
        for n, image, _ in images:
            cp = page_map.get(n)
            if cp not in sizes:
                continue
            cw, ch = sizes[cp]
            cwords = [{"w": w["w"], "c": ((w["bbox"][0] + w["bbox"][2]) / 2 * cw, (w["bbox"][1] + w["bbox"][3]) / 2 * ch)}
                      for w in clean_words if w["page"] == cp]
            passes = [ocr_words(image, "--psm 11"), ocr_words(image, "--psm 6")]
            t, k = register(cwords, passes, math.hypot(*image.size))
            regs.append(k if t else f"p{n}:{k}✗")
            if t:
                transforms[n] = (t, cp, (cw, ch), image.size)

        def to_scan(rect, n):
            t, _, (cw, ch), (w, h) = transforms[n]
            xs, ys = zip(*(_apply(t, x * cw, y * ch) for x in (rect[0], rect[2]) for y in (rect[1], rect[3])))
            return [min(xs) / w, min(ys) / h, max(xs) / w, max(ys) / h]

        clean_by_page = {}
        for w in clean_words:
            clean_by_page.setdefault(w["page"], []).append(w)
        scan_of_clean = {cp: n for n, (_, cp, _, _) in transforms.items()}

        # The boxes under test: the real engine and mapping.
        geometry = engines.tesseract(content, mime) or {"tokens": []}
        tokens = geometry["tokens"]

        counts = dict.fromkeys(cols, 0)
        places_by_fact, boxes_by_fact, verdicts, rows = {}, {}, {}, []
        scanned = set(page_map.values())
        for i, fact in enumerate(facts_by_file[s["file"]]):
            kind, found = truth_for(fact, {cp: ws for cp, ws in clean_by_page.items() if cp in scanned})
            places = [{"page": scan_of_clean[p["page"]],
                       **{k: [to_scan(r, scan_of_clean[p["page"]]) for r in v] if k.endswith("words")
                          else to_scan(v, scan_of_clean[p["page"]]) for k, v in p.items() if k != "page"}}
                      for p in found if p["page"] in scan_of_clean]
            rec = SimpleNamespace(payload=fact["payload"], provenance={"snippet": fact["snippet"]})
            box = record_to_bbox(rec, tokens)
            # A fact found only on a page that didn't register isn't scored, but is counted.
            v = verdict(kind, places, box) if places else "unregistered" if found else "no truth"
            counts[v] += 1
            places_by_fact[i], boxes_by_fact[i], verdicts[i] = places, box, v
            rows.append({"i": i, "kind": kind, "places": len(places), "verdict": v})
        for c in cols:
            totals[c] += counts[c]
        report.append({"file": s["file"], "counts": counts, "facts": rows, "registered": regs})
        print(f"{s['file'][:46]:46} {len(rows):5} " + " ".join(f"{counts[c]:8}" for c in cols) + f"  {regs}",
              flush=True)
        if out:
            for n, image, _ in images:
                draw(image, places_by_fact, boxes_by_fact, verdicts, n, out / f"{s['file'][:2]}_{Path(s['file']).stem[3:]}_p{n}.png")

    scored = sum(totals[c] for c in cols[:4])
    print(f"{'TOTAL':46} {sum(totals.values()):5} " + " ".join(f"{totals[c]:8}" for c in cols))
    if scored:
        print(f"right {totals['right'] / scored:.1%} of {scored} facts with a known position")
    if totals["unregistered"]:
        print(f"WARNING: {totals['unregistered']} facts are on pages that didn't line up with their original "
              "(✗ in the words column) and aren't scored")
    (run_dir / "geometry_eval.json").write_text(json.dumps({"totals": totals, "documents": report}, indent=1))


if __name__ == "__main__":
    cmd, run = sys.argv[1], Path(sys.argv[2])
    args = sys.argv[3:]
    out_dir = Path(args[args.index("--out") + 1]) if "--out" in args else None
    only_set = set(args[args.index("--only") + 1].split(",")) if "--only" in args else None
    if cmd == "fetch":
        fetch(run)
    elif cmd == "score":
        score(run, out_dir, only_set)
    else:
        sys.exit(__doc__)
