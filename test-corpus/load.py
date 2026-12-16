# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27"]
# ///
"""Upload the test corpus to a CDEW deployment and record what every stage did.

    uv run test-corpus/load.py --base https://cdew.onrender.com [--only 01,02] [--tag r2]

Auth: a refresh token (the SPA keeps it in localStorage ``cdew_refresh``), read from
``$CDEW_REFRESH`` or from ``test-corpus/.refresh`` (git-ignored). It is exchanged
for short-lived access tokens and never printed.

Each file is uploaded under its fictional patient's MRN (``SYN-…``; vendor samples
under ``SYN-VENDOR``), plus ``-<tag>`` when ``--tag`` is given: a new tag gives
fresh documents instead of dedup hits on an earlier run. Jobs run a few at a time;
each is polled to the end. Writes ``test-corpus/runs/<stamp>/results.json`` for
``score.py``. The corpus is synthetic, but output stays to IDs and statuses anyway.
"""
import argparse
import json
import mimetypes
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
DONE = {"completed", "failed"}
MIME = {".md": "text/markdown", ".txt": "text/plain"}


class Api:
    def __init__(self, base: str, refresh: str):
        self.http = httpx.Client(base_url=base.rstrip("/") + "/api/v1", timeout=120)
        self.refresh, self.access, self.minted = refresh, "", 0.0

    def _auth(self) -> dict:
        if time.time() - self.minted > 600:  # access tokens live 15 min
            r = self.http.post("/auth/token/refresh/", json={"refresh": self.refresh})
            if r.status_code != 200:
                sys.exit(f"token refresh failed: HTTP {r.status_code} (is the refresh token current?)")
            self.access, self.minted = r.json()["access"], time.time()
        return {"Authorization": f"Bearer {self.access}"}

    def get(self, path: str, tries: int = 4):
        """GET with retries on network errors and 5xx (a Render restart mid-run
        shouldn't lose every result collected so far)."""
        for attempt in range(tries):
            try:
                r = self.http.get(path, headers=self._auth())
                if r.status_code < 500:
                    r.raise_for_status()
                    return r.json()
            except httpx.TransportError:
                pass
            time.sleep(2 ** attempt * 3)
        r = self.http.get(path, headers=self._auth())
        r.raise_for_status()
        return r.json()

    def upload(self, path: Path, patient_ref: str) -> dict:
        mime = MIME.get(path.suffix) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        try:
            with path.open("rb") as fh:
                r = self.http.post("/documents/", headers=self._auth(), data={"patient_ref": patient_ref},
                                   files={"file": (path.name, fh, mime)})
        except httpx.TransportError:
            return {"upload_error": "network"}
        if r.status_code not in (200, 201):
            return {"upload_error": r.status_code}
        return r.json()


def _items(payload):
    return payload.get("results", payload) if isinstance(payload, dict) else payload


def patient_ref(entry: dict, tag: str) -> str:
    p = entry.get("patient") or {}
    ref = p.get("mrn") if isinstance(p, dict) and p.get("mrn") else "SYN-VENDOR"
    return f"{ref}-{tag}" if tag else ref


def collect(api: Api, row: dict) -> dict:
    """Everything the scorecard needs about one finished document."""
    doc = api.get(f"/documents/{row['id']}/")
    row.update(status=doc["status"], classification=doc.get("classification"))
    try:
        t = api.get(f"/documents/{row['id']}/text/")
        row["text"] = {"parser": t["parser"], "version": t["version"], "char_len": t["char_len"],
                       "pages": len(t.get("pages") or []), "content": t["content"]}
    except httpx.HTTPStatusError:
        row["text"] = None
    content = (row["text"] or {}).get("content") or ""
    row["extractions"] = []
    for e in _items(api.get(f"/documents/{row['id']}/extractions/")):
        prov = e.get("provenance") or {}
        snippet = (prov.get("snippet") or "").strip()
        row["extractions"].append(
            {k: e.get(k) for k in ("extractor_key", "extractor_version_id", "object_type", "payload", "status")}
            | {"model": (prov.get("extractor") or {}).get("model"), "page": prov.get("page"),
               "snippet": snippet, "snippet_in_text": bool(snippet) and snippet in content})
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="https://cdew.onrender.com")
    ap.add_argument("--only", default="", help="comma-separated file prefixes, e.g. 01,23")
    ap.add_argument("--tag", default="", help="suffix for patient refs (fresh documents per tag)")
    ap.add_argument("--parallel", type=int, default=3, help="jobs in flight at once")
    ap.add_argument("--timeout", type=int, default=600, help="seconds to wait for one job")
    args = ap.parse_args()

    refresh = os.environ.get("CDEW_REFRESH") or (
        (HERE / ".refresh").read_text().strip() if (HERE / ".refresh").exists() else "")
    if not refresh:
        sys.exit("no refresh token: set CDEW_REFRESH or write it to test-corpus/.refresh")
    api = Api(args.base, refresh)

    manifest = json.loads((HERE / "manifest.json").read_text())
    only = [p for p in args.only.split(",") if p]
    entries = [e for e in manifest if not only or Path(e["file"]).name.startswith(tuple(only))]

    defs = _items(api.get("/prompts/definitions/"))
    meta = {
        "base": args.base, "tag": args.tag, "started": datetime.now(timezone.utc).isoformat(),
        "definitions": [{k: d.get(k) for k in ("key", "kind", "enabled", "triggers_on_types", "active_version")}
                        for d in defs],
    }

    queue, inflight, rows = list(entries), [], []
    while queue or inflight:
        while queue and len(inflight) < args.parallel:
            e = queue.pop(0)
            path = HERE / e["file"]
            ref = patient_ref(e, args.tag)
            t0 = time.time()
            up = api.upload(path, ref)
            row = {"file": path.name, "patient_ref": ref, "id": up.get("id"), "job_id": up.get("job_id"),
                   "deduplicated": up.get("deduplicated"), "mime": up.get("mime"),
                   "upload_error": up.get("upload_error"), "t0": t0}
            print(f"  up  {path.name:50} doc={row['id']} job={row['job_id']}"
                  f"{' (dedup)' if row['deduplicated'] else ''}{' ERR ' + str(row['upload_error']) if row['upload_error'] else ''}")
            (inflight if row["job_id"] else rows).append(row)
        time.sleep(3)
        for row in list(inflight):
            job = api.get(f"/jobs/{row['job_id']}/")
            timed_out = time.time() - row["t0"] > args.timeout
            if job["status"] in DONE or timed_out:
                inflight.remove(row)
                row["job"] = {k: job.get(k) for k in ("status", "stage", "errors", "stage_history")}
                row["seconds"] = round(time.time() - row.pop("t0"), 1)
                if timed_out and job["status"] not in DONE:
                    row["job"]["status"] = "timeout"
                rows.append(collect(api, row))
                print(f"  done {row['file']:50} job={row['job']['status']:9} doc={row['status']:22}"
                      f" {row['seconds']:6}s facts={len(row['extractions'])}")

    # Phase 1: the same file again for the same patient must not start a new job.
    if entries:
        e = entries[0]
        again = api.upload(HERE / e["file"], patient_ref(e, args.tag))
        first = next(r for r in rows if r["file"] == Path(e["file"]).name)
        meta["dedup_check"] = {"file": first["file"], "deduplicated": again.get("deduplicated"),
                               "same_document": again.get("id") == first["id"],
                               "same_job": again.get("job_id") == first["job_id"]}

    meta["finished"] = datetime.now(timezone.utc).isoformat()
    order = {Path(e["file"]).name: i for i, e in enumerate(entries)}
    rows.sort(key=lambda r: order[r["file"]])
    out = HERE / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps({"meta": meta, "documents": rows}, indent=1))
    print(f"\nwrote {out.relative_to(HERE.parent)}/results.json")


if __name__ == "__main__":
    main()
