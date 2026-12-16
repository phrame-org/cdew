# /// script
# requires-python = ">=3.11"
# ///
"""Score a ``load.py`` run against ``manifest.json`` (docs/corpus-verification-plan.md).

    uv run test-corpus/score.py [test-corpus/runs/<stamp>]   # default: the latest run

Writes ``scorecard.md`` and ``scorecard.json`` next to ``results.json``. Covers
Phase 1 (ingest and parse), Phase 2 (classification) and Phase 3 (routing).
"""
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
TAXONOMY = ["lab_results", "fish", "cytogenetics", "ngs", "gep", "mrd", "cytometry", "bone_marrow", "imaging",
            "full_medical_records", "consent", "advance_directive", "office_visit", "immunohistochemistry"]
BAR = {"exact": 0.90, "labels": 0.98}


def image_only(name: str) -> bool:
    return "_scan" in name or "_photo" in name or name.endswith((".png", ".jpg", ".jpeg"))


def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def ratio(a, b):
    return round(a / b, 4) if b else None


def prf(c: Counter) -> tuple:
    p, r = ratio(c["tp"], c["tp"] + c["fp"]), ratio(c["tp"], c["tp"] + c["fn"])
    f = round(2 * p * r / (p + r), 4) if p and r else (0.0 if p is not None and r is not None else None)
    return p, r, f


def routed(row) -> list[str]:
    c = row.get("classification") or {}
    return sorted(c.get("routed_types") or [])


def table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


# ── Phase 1 ─────────────────────────────────────────────────────────────────

def phase1(docs, manifest, meta):
    rows, problems = [], []
    for d in docs:
        m, t = manifest[d["file"]], d.get("text") or {}
        want = "llm:<model>" if image_only(d["file"]) else "markitdown"
        parser = t.get("parser") or ""
        checks = []
        if d.get("upload_error"):
            checks.append(f"upload HTTP {d['upload_error']}")
        if (d.get("job") or {}).get("status") != "completed":
            checks.append(f"job {(d.get('job') or {}).get('status')} {(d.get('job') or {}).get('errors') or ''}".strip())
        if d.get("status") == "parse_failed":
            checks.append("parse failed")
        if image_only(d["file"]):
            if parser == "tesseract":
                checks.append("parser tesseract (model transcription fell back)")
            elif not parser.startswith("llm:"):
                checks.append(f"parser {parser or '—'} (want {want})")
        elif parser != want:
            checks.append(f"parser {parser or '—'} (want {want})")
        if (t.get("char_len") or 0) < 16:
            checks.append("no text")
        if m["format"] in ("xlsx", "docx", "md") and "|" not in (t.get("content") or ""):
            checks.append("table lost")
        if m["format"] == "xlsx" and "2026" not in (t.get("content") or "") and "2025" not in (t.get("content") or ""):
            checks.append("dated rows lost")
        problems += [f"{d['file']}: {c}" for c in checks]
        rows.append([d["file"], (d.get("job") or {}).get("status"), d.get("status"), t.get("parser"),
                     t.get("char_len"), t.get("pages"), d.get("seconds"), "ok" if not checks else "; ".join(checks)])
    dd = meta.get("dedup_check") or {}
    dedup_ok = bool(dd) and dd.get("deduplicated") and dd.get("same_document") and dd.get("same_job")
    if dd and not dedup_ok:
        problems.append(f"re-upload of {dd.get('file')} was not deduplicated: {dd}")
    md = ["## Phase 1: ingest and parse", "",
          f"{len(docs) - len({p.split(':')[0] for p in problems})}/{len(docs)} documents clean. "
          f"Re-upload dedup: {'ok' if dedup_ok else 'not checked' if not dd else '**failed**'}.", "",
          table(["File", "Job", "Doc status", "Parser", "Chars", "Pages", "Sec", "Check"], rows)]
    return {"problems": problems, "dedup_ok": dedup_ok}, md


# ── Phase 2 ─────────────────────────────────────────────────────────────────

def classify_stats(docs, manifest, types):
    exact, labels, counts, by_type = 0, 0, Counter(), {t: Counter() for t in types}
    for d in docs:
        exp, got = set(manifest[d["file"]]["expected_types"]), set(routed(d))
        exact += exp == got
        labels += sum((t in exp) == (t in got) for t in types)
        for t in types:
            k = "tp" if t in exp and t in got else "fp" if t in got else "fn" if t in exp else None
            if k:
                counts[k] += 1
                by_type[t][k] += 1
    n = len(docs)
    return {"docs": n, "exact": ratio(exact, n), "exact_n": exact, "labels": ratio(labels, n * len(types)),
            "counts": dict(counts), "prf": prf(counts), "by_type": {t: dict(c) for t, c in by_type.items() if c}}


def phase2(docs, manifest):
    types = sorted(set(TAXONOMY) | {t for d in docs for t in routed(d)}
                   | {t for d in docs for t in manifest[d["file"]]["expected_types"]})
    groups = {"all": docs, "text documents": [d for d in docs if not image_only(d["file"])],
              "scans and photos": [d for d in docs if image_only(d["file"])]}
    stats = {g: classify_stats(ds, manifest, types) for g, ds in groups.items() if ds}
    s = stats["all"]
    passed = (s["exact"] or 0) >= BAR["exact"] and (s["labels"] or 0) >= BAR["labels"]
    mismatches = [[d["file"], ", ".join(manifest[d["file"]]["expected_types"]) or "*(none)*",
                   ", ".join(routed(d)) or "*(none)*", d.get("status"),
                   ((d.get("classification") or {}).get("reason") or "")[:90].replace("|", "/")]
                  for d in docs if set(manifest[d["file"]]["expected_types"]) != set(routed(d))]
    md = ["## Phase 2: classification", "",
          f"Bar: exact match ≥ {pct(BAR['exact'])} and label accuracy ≥ {pct(BAR['labels'])} → "
          f"**{'pass' if passed else 'fail'}**.", "",
          table(["Set", "Docs", "Exact match", "Label accuracy", "Precision", "Recall", "F1"],
                [[g, x["docs"], f"{pct(x['exact'])} ({x['exact_n']})", pct(x["labels"]), *map(pct, x["prf"])]
                 for g, x in stats.items()]), "",
          "### Per type (all documents)", "",
          table(["Type", "Right", "Wrong", "Missed", "Precision", "Recall", "F1"],
                [[t, c.get("tp", 0), c.get("fp", 0), c.get("fn", 0), *map(pct, prf(Counter(c)))]
                 for t, c in s["by_type"].items()]), "",
          "### Mismatches", "",
          table(["File", "Expected", "Routed", "Doc status", "Reason"], mismatches) if mismatches else "None."]
    return {"passed": passed, "stats": stats, "mismatches": len(mismatches)}, md


# ── Phase 3 ─────────────────────────────────────────────────────────────────

def phase3(docs, manifest, meta):
    extractors = [d for d in meta["definitions"] if d.get("kind") == "extractor" and d.get("enabled")]

    def route(types):
        return sorted(e["key"] for e in extractors if set(e.get("triggers_on_types") or []) & set(types))

    rows, problems, no_extractor = [], [], Counter()
    for d in docs:
        exp_types, got_types = manifest[d["file"]]["expected_types"], routed(d)
        want, got = route(exp_types), route(got_types)
        facts = Counter(x["extractor_key"] for x in d.get("extractions") or [])
        for t in exp_types:
            if not route([t]):
                no_extractor[t] += 1
        notes = []
        if want != got:
            notes.append("routing differs")
        notes += [f"{k}: 0 facts" for k in got if not facts.get(k)]
        notes += [f"{k}: facts but not routed" for k in facts if k not in got]
        if exp_types and not want:
            notes.append("no extractor for " + ", ".join(exp_types))
        problems += [f"{d['file']}: {n}" for n in notes if not n.startswith("no extractor")]
        rows.append([d["file"], ", ".join(want) or "—", ", ".join(got) or "—",
                     ", ".join(f"{k} {n}" for k, n in sorted(facts.items())) or "—", "; ".join(notes) or "ok"])
    md = ["## Phase 3: routing", "",
          "Enabled extractors: " + "; ".join(f"`{e['key']}` ← {', '.join(e.get('triggers_on_types') or [])}"
                                              for e in extractors) + ".", "",
          "Expected types with no extractor (G2): "
          + (", ".join(f"{t} ({n})" for t, n in sorted(no_extractor.items())) or "none") + ".", "",
          table(["File", "Expected extractors", "Routed extractors", "Facts", "Check"], rows)]
    return {"problems": problems, "no_extractor": dict(no_extractor)}, md


def main():
    run = Path(sys.argv[1]) if len(sys.argv) > 1 else max(
        p for p in (HERE / "runs").iterdir() if (p / "results.json").exists())
    results = json.loads((run / "results.json").read_text())
    meta, docs = results["meta"], results["documents"]
    manifest = {Path(e["file"]).name: e for e in json.loads((HERE / "manifest.json").read_text())}

    models = Counter(x.get("model") for d in docs for x in d.get("extractions") or [])
    versions = Counter(f"{x['extractor_key']}@{x['extractor_version_id']}" for d in docs
                       for x in d.get("extractions") or [])
    clf = [d for d in meta["definitions"] if d.get("kind") == "classifier"]
    p1, md1 = phase1(docs, manifest, meta)
    p2, md2 = phase2(docs, manifest)
    p3, md3 = phase3(docs, manifest, meta)

    head = ["# Corpus scorecard", "",
            f"- Run: `{run.name}` against {meta['base']} (tag `{meta.get('tag') or '—'}`), "
            f"{meta['started'][:19]} → {meta.get('finished', '')[:19]} UTC",
            f"- Documents: {len(docs)}",
            "- Classifier: " + ", ".join(f"`{c['key']}` active version {c.get('active_version')}" for c in clf),
            "- Extractor versions seen: " + (", ".join(f"`{v}` ({n})" for v, n in versions.items()) or "none"),
            "- Models seen: " + (", ".join(f"`{m}`" for m in models if m) or "none"), "",
            "## Summary", "",
            f"- Phase 1: {len(p1['problems'])} problem(s).",
            f"- Phase 2: exact match {pct(p2['stats']['all']['exact'])}, label accuracy "
            f"{pct(p2['stats']['all']['labels'])} → **{'pass' if p2['passed'] else 'fail'}**; "
            f"{p2['mismatches']} mismatch(es).",
            f"- Phase 3: {len(p3['problems'])} routing problem(s); types with no extractor: "
            + (", ".join(sorted(p3["no_extractor"])) or "none") + ".", ""]
    if p1["problems"] or p3["problems"]:
        head += ["### Problems", ""] + [f"- {p}" for p in p1["problems"] + p3["problems"]] + [""]
    (run / "scorecard.md").write_text("\n".join(head + md1 + [""] + md2 + [""] + md3) + "\n")
    (run / "scorecard.json").write_text(json.dumps({"run": run.name, "phase1": p1, "phase2": p2, "phase3": p3},
                                                   indent=1))
    print(f"wrote {run / 'scorecard.md'}")


if __name__ == "__main__":
    main()
