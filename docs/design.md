# CDEW (Clinical Data Extraction Workflow) — Design

**Status:** v1 built (Phases 0–6, end-to-end) · **Repo:** `healthkey-ai/cdew` (private, standalone service)

Admin tooling and AI flows for **cleaning, extracting, and validating** clinical data — one
pipeline for all types of genomic and phenotype testing. A document enters (uploaded, or produced
upstream from a FHIR clinical note), is parsed to text, classified, and has structured attributes
extracted by an LLM; every attribute carries **provenance** back to the exact span it came from. A
human reviewer verifies and corrects the extraction in an admin UI. Validated records are staged;
in a later iteration they are committed to **promop** (the OMOP store).

```
FHIR ─► documents (clinical notes, PDFs, images, …) ─► VALIDATION WORKFLOW ─► promop
                                                        (this project)      (later iteration)
```

This project is the productization of the pre-implementation blueprint in
[`hk-labs/docs/document-extraction-pipeline.md`](../../hk-labs/docs/document-extraction-pipeline.md),
which was mined from the same HealthTree myeloma
[FHIR Validation SOP](../../hk-labs/docs/fhir-validation-process.md). It reuses hk-labs' proven
patterns (LOINC matcher, async dispatch, extraction hardening) but is a **separate
service** with its own stack choices: **markitdown** parsing, **gemini via Pydantic AI**, **Prefect**
orchestration.

---

## 1. Scope

### In scope for v1 — parse + extract → staging

1. **Ingest** documents (manual upload; PDF · image · DOCX · XLSX · Markdown/txt; FHIR-derived
   clinical notes arrive as documents from an upstream step).
2. **Parse** to text with `markitdown`, preserving character offsets.
3. **Classify** each document (multi-label) into a predefined taxonomy with an LLM.
4. **Extract** type-specific structured attributes with an LLM, each carrying provenance
   (document · page · char range · verbatim snippet).
5. **Manage prompts + schemas** — classification and extraction prompts, their output schemas, and
   the classifier taxonomy are DB-backed, versioned, and edited in an admin UI, with dry-run testing
   against a curated sample set before publishing (§8).
6. **Stage** extractions in a review store behind a confidence gate.
7. **Review UI** — admin tooling for the CDM team to verify/correct/approve extractions, with
   click-a-fact → highlight-its-source in the parsed text, mirroring the SOP's traceability
   labeling but pre-filled by the LLM.

### Out of scope for v1 (next iterations)

- **Commit to promop.** Vocabulary coding (LOINC/SNOMED/RxNorm/UCUM) and writing to promop via its
  `/api/fhir/sync/` connector (promop rejects direct patient writes). See §12.
- **Pixel-level provenance** (bounding boxes on the original image). v1 highlights char-spans in
  the parsed text; a geometry OCR engine is added only if reviewers need it (§9).
- **FHIR sync as a source inside this service.** v1 receives documents that already exist;
  scheduled `DocumentReference` enumeration is a later phase.

### Supported testing types (target)

NGS · FISH · Cytometry · Immunohistochemistry · and general phenotype testing. Cytometry / IHC are
**classified** but routed to a human (Doctor-in-the-Loop) rather than auto-extracted, per the SOP.

---

## 2. Architecture

Standalone service, three processes plus the OMOP store it eventually writes to:

```
┌──────────────┐   REST/JWT   ┌────────────────────────┐   run_deployment   ┌──────────────────┐
│ React admin  │ ───────────► │ Django / DRF API       │ ─────────────────► │ Prefect          │
│ (Vite,shadcn)│ ◄─────────── │ • upload, review,      │                    │ • work pool +    │
│ react-query  │   JSON       │   approve endpoints    │ ◄───── ORM ──────► │   workers        │
│ • review     │              │ • prompts management   │   (worker has      │ • per-doc flow:  │
│ • prompts UI │              │ • ExtractionJob status │    Django settings)│   ingest→parse→  │
└──────────────┘              │ • serves parsed text   │                    │   classify→extract│
                              └───────────┬────────────┘                    │ • retries, conc. │
                                          │                                 │   limits, UI     │
                                    ┌─────▼─────┐                           │ gemini calls run │
                                    │ Postgres  │ ◄─────────────────────────┤ on the worker;   │
                                    │ (models)  │                           │ resolves ACTIVE  │
                                    └─────┬─────┘                           │ prompt versions  │
                                          │ object storage (immutable originals + parsed text)
                                    ┌─────▼─────┐                           └──────────────────┘
                                    │ GCS / S3  │
                                    └───────────┘
                     (later)  approved facts ──► promop /api/fhir/sync/ connector
```

**Stack**

| Layer | Choice | Notes |
|-------|--------|-------|
| Backend | Django 5 + DRF + Postgres | House layout: `backend/` with `config/settings/{base,dev,prod,test}.py`, apps under `backend/apps/`. |
| Frontend | Vite + React 19 + TS, Tailwind v4, shadcn/ui, @tanstack/react-query v5 | Mirrors hk-labs frontend conventions (feature-scoped `api.ts`, `KEYS` query-key factory, axios JWT interceptor). |
| Orchestration | **Prefect** | Per-document flow; retries, concurrency limits, observability, future scheduling (§6). |
| Doc parsing | **markitdown** | PDF/DOCX/XLSX/PPTX/image/HTML → Markdown text (§5). Geometry engine deferred (§9). |
| LLM | **gemini via Pydantic AI** | Agents with typed, validated structured output; model-agnostic; `gemini-2.5-flash` default (Vertex AI for PHI). §10. |
| Auth | Partner auth (hk-labs pattern) | A standalone admin app (like PRISM). Staff sign in with a **promop**, **phr** or org-owned **Firebase** account; the token is exchanged for a CDEW JWT; roles are local (§11). |
| Storage | GCS → S3 → local, private ACLs, signed URLs | PHI: immutable originals + parsed text in the protected store. |

---

## 3. Pipeline stages

Each document flows top to bottom; stages run as Prefect tasks (§6).

1. **Ingest & normalize.** Resolve bytes + mime (sniff, don't trust extension), patient, origin
   (`manual` | `fhir`). Dedup by `sha256(content)` per patient — same document re-uploaded or
   re-derived must not produce duplicate extractions. Store the **immutable original** in object
   storage; everything downstream references it by id.
2. **Parse → text (markitdown).** Convert to Markdown text. Record character offsets per page/section
   so provenance can point into it. Cache as `DocumentText`, versioned by parser + version so
   re-parse is explicit and reproducible.
3. **Classify (LLM, multi-label).** Load the **active classifier version** (§8); a short prompt over
   the first N pages scores **each taxonomy type independently**, so a document belongs to **zero, one,
   or many** types (each with its own confidence + per-type threshold). Fan out to the extractors of
   **every** type at/above its threshold — except that a routed type marked **`exclusive`** in the
   taxonomy drops the other routed types. `exclusive` is `true` (rank 1) or an integer rank; only the
   routed types of the highest rank stay. `mrd` and `bone_marrow` are rank 1: an MRD report does not
   also route to the `ngs` type of its method, nor a marrow report to the `immunohistochemistry` type of
   its panel. `full_medical_records` is rank 2: a bundle routes to the records extractor only, not also
   to the labs, imaging, visit or marrow types of the reports inside it. Scores are
   still recorded for every type. If **no type clears threshold** the document is
   **unclassified** → **human-classification queue** (never dropped), tagged with a **reason** so the
   queue can be triaged: **`ambiguous`** (a type scored but under its threshold — a likely match to
   confirm) vs **`out_of_taxonomy`** (nothing scored above a low floor — probably not a known type).
   The reason is derived from the best score vs a configured floor. This fallback is guaranteed by the
   pipeline, not by a synthetic catch-all type.
4. **Extract (LLM, per extractor).** Routing resolves the document's types → the **union of enabled
   extractors** whose triggers match; each loads its **active version** (prompt + JSON schema +
   model/params, §8) and runs concurrently, validated via structured output. **Hard rule: every
   extracted attribute includes its supporting span** (verbatim snippet + char range). Facts without
   a resolvable span are flagged, never staged-as-clean.
5. **Stage.** Extractions land in `ExtractionRecord` (status `staged`), behind a confidence gate.
   Low-confidence or unmapped items are flagged for human attention.
6. **Review.** The CDM reviewer verifies/corrects/approves in the admin UI (§ Review UI). Approved
   records become `approved` (v1 terminal state).
7. **Commit (later).** Approved facts are coded to OMOP standard concepts and written to promop. §12.

Design spine: one normalized document model regardless of source; classification gates extraction;
every attribute is provenance-bearing; async, parallel, idempotent processing.

> **As built:** an upload runs **automatically up to review**: ingest → parse → classify → route →
> extract (`settings.PIPELINE_AUTO_CLASSIFY`, on by default).
>
> A document waits in the human-classification queue (`needs_classification`) only when:
> - no type clears its threshold;
> - it is a scan with no text; or
> - the flag is switched off, which stops every upload after parsing.
>
> From the queue, a reviewer uses **Classify** on the inbox row or review panel
> (`POST /documents/{id}/classify/`). It classifies the parsed text (no re-parse) and runs the routed
> extractors. A reviewer can also extract chosen object types without classifying (**Extract…**,
> ad-hoc, #114).

---

## 4. Data model

```
SourceDocument         id · patient · origin(manual|fhir) · mime · sha256 · storage_ref
                       · upload_file_id? · fhir_document_reference_id? · doc_datetime · author · status
DocumentText           document_id · parser(markitdown) · version · pages[]{ text, char_len } · created_at
DocumentClassification document_id · scores[]{ type, confidence } · routed_types[] · outcome(routed|unclassified)
                       · reason(ambiguous|out_of_taxonomy|null) · classifier_version_id · created_at   (multi-label)
ExtractionRecord       document_id · extractor_key · domain · payload(JSON, typed) · provenance(JSON)
                       · extractor_version_id · confidence · status(staged|approved|rejected)
                       · reviewed_by? · reviewed_at?
ExtractionJob          document_id · prefect_flow_run_id · status · progress · stage · errors[]

── Prompt & schema management (§8) ──
PromptDefinition       id · kind(classifier|extractor) · key(unique) · name · domain · description
                       · enabled · triggers_on_types[](extractors) · active_version_id(FK PromptVersion)
PromptVersion          id · definition_id · version(int, monotonic) · status(draft|published|archived)
                       · prompt_text · json_schema(JSON, extractors) · taxonomy(JSON, classifier)
                       · model · params(JSON: temperature, page_window, threshold…)
                       · notes · created_by · created_at · published_at        (IMMUTABLE once published)
PromptTestSample       id · scope(kind/domain) · document_text_id(FK) · label · expected_payload(JSON?)
                       · created_by                                            (curated dry-run set, PHI)
```

Relationships: a `SourceDocument` has one current `DocumentText`, 0..1 `DocumentClassification`, and
0..N `ExtractionRecord`. Re-parse / re-classify / re-extract supersede prior rows **by version**
(idempotent). `ExtractionJob` is the UI's source of truth for progress; it links to the Prefect flow
run. `DocumentClassification`/`ExtractionRecord` record the **immutable `*_version_id`** they were
produced by, so history stays reproducible when a newer version is later published (§8).
(In the commit phase, `ExtractionRecord` gains `status=committed` + a `committed_ref` to the promop
resource.)

Storage: `SourceDocument` **originals** and `PromptTestSample` documents (PHI) live in the protected
object store. **`DocumentText` (parsed text) is stored in the PHI-protected database** (a `TextField`)
so provenance char-offsets resolve directly and the review UI can render it without a storage
round-trip; the DB already holds PHI (provenance snippets), so this keeps a single PHI boundary. DB
otherwise holds metadata + structured JSON.

---

## 5. Document parsing (markitdown)

`markitdown` converts PDF · DOCX · XLSX · PPTX · images · HTML → Markdown text through one interface,
which is why it fits a multi-format pipeline. v1 relies on its **text + character offsets**; it does
**not** emit bounding boxes.

- **PDF / DOCX / XLSX / MD / txt:** direct markitdown conversion.
- **Scanned PDF / image with no text layer:** markitdown yields little/no text, so parse falls back to
  OCR for every image and for a PDF whose text layer is under `GEOMETRY_MIN_TEXT_CHARS` a page (a scan
  with only a stamp still counts as a scan). The engines in `PARSE_OCR_ENGINES` are tried in order; the
  first that reads text wins:
  1. **`model`** — the deployment's multimodal LLM (`LLM_PROVIDER`/`LLM_MODEL`, or
     `PARSE_TRANSCRIBE_MODEL`) transcribes the original verbatim, one `<<<PAGE n>>>` section per page
     (`prompts/agents.py: transcribe_pages`). `parser = "llm:<model>"`. The same model already reads the
     original at extraction, so this adds no PHI egress. One call per scan; skipped for a PDF over
     `PARSE_OCR_MAX_PAGES`; any failure falls through.
  2. **`tesseract`** — local OCR (the in-container engine §9 also uses), page by page
     (`PARSE_OCR_PAGE_TIMEOUT` per page). `parser = "tesseract"`. The fallback, and the engine in dev and
     CI without a model.

  Each page gets its own char span in `DocumentText.pages`. The OCR text is what the classifier reads and
  what provenance snippets resolve against; extraction still reads the original PDF/image. Only a document
  still text-less after OCR goes to the human-classification queue.

  On the corpus's scanned twins, counting value-like numbers (a decimal point or three or more digits)
  from the text-layer original: the model keeps 88.8% and Tesseract 67.2%. On the generated scans the
  model is exact (100%, nothing invented); most of its extra numbers on the vendor reports are chart
  labels the text layer lacks.
- Output is cached and versioned (`DocumentText.parser`, `.version`); a parser bump re-parses
  explicitly.

**PHI:** parsed text is PHI — stored in the protected store, never in logs.

---

## 6. Orchestration (Prefect)

The per-document pipeline is a Prefect **flow**; stages are **tasks**. This gives us retries,
concurrency control against the LLM rate limit, run-level observability, and a path to scheduled
FHIR sync later.

**Integration with Django.** The Prefect worker process runs with `DJANGO_SETTINGS_MODULE` set and
`django.setup()` called, so flow tasks use the Django **ORM directly** (single source of models).
The DRF API triggers a run with `run_deployment("extract-document/prod", parameters={...})`, which
returns a `flow_run_id` stored on `ExtractionJob`.

**Flow shape**

```python
@flow(name="extract-document")
def extract_document(document_id: int):
    doc   = ingest(document_id)           # sha256 dedup, store original
    text  = parse(doc)                    # markitdown → DocumentText
    types = classify(text)               # active classifier version → DocumentClassification
    extractors = route(types)            # types → union of enabled extractors (active versions)
    submit_all(extract.map(extractors))  # concurrent LLM extract → ExtractionRecord[]
    stage(document_id)                   # gate + mark job complete
```

- **Retries:** task-level `retries=` + backoff on transient LLM errors (429/5xx). **Never retry a
  refusal** — detect refusal before JSON parse (ported from hk-labs).
- **Concurrency / rate limit:** a Prefect **global concurrency limit** (tag `gemini`) caps in-flight
  LLM calls so `workers × per-task concurrency` stays under the gemini quota; the queue absorbs
  bursts and drains — nothing dropped.
- **Progress:** each task updates `ExtractionJob.stage` / `.progress`; the UI polls the DRF job
  endpoint (react-query polling), not the Prefect API.
- **Prompt-version pinning:** `classify`/`extract` resolve the **active** `PromptVersion` at run start
  and record its `version_id` on the output — a mid-flight publish never changes a run's basis.
- **Idempotency:** sha256 dedup at ingest + versioned parse and `(document, *_version_id)` keys → a
  redelivered/rerun flow replaces prior rows for that version, never duplicates.
- **Observability & PHI:** Prefect UI shows flow/task state; **no PHI in Prefect logs** — safe
  category codes only.
- **Deployment:** **self-hosted** Prefect, with a **local process work pool** for dev. No Prefect
  Cloud — orchestration metadata (which references document ids) stays in-perimeter.
  - **Staging on Render** (#31 Part C): start with `PREFECT_DISPATCH=thread`; add a Prefect server
    (private service) and a background worker when load needs them, mirroring
    `docker-compose.yml`.
  - *Previously planned on GCP (Cloud Run vs GKE); production's host is still open.*
- **Scheduling (later):** a scheduled deployment enumerates new/changed `DocumentReference`s and
  enqueues one flow per document (deduped) — the future FHIR-sync source.

---

## 7. Document types & extractors

The taxonomy (classifier) and the extractors are a **registry** — but a DB-backed, admin-managed one
(§8), not code files. A document type maps to one or more extractors, and an extractor may serve
several types; schemas are FHIR/OMOP-shaped so the later commit step is a thin mapping.
Seeded extractors, one or more for every classifier type (migrations; authors can add, re-route or
disable them in the UI):

| Classifier type(s) | Extractor | Object types |
|---|---|---|
| `lab_results` | `lab_report` | measurement |
| `fish`, `cytogenetics`, `gep`, `mrd`, `bone_marrow` | `genetics_report` | measurement |
| `ngs` | `ngs_report` | genomic_variant, genomic_report, measurement |
| `office_visit` | `office_visit` | condition, drug, procedure, observation, measurement (vitals) |
| `full_medical_records` | `medical_records` | condition, drug, procedure, observation, measurement |
| `imaging` | `imaging_report` | procedure (the study), observation (findings), measurement (lesions) |
| `cytometry`, `immunohistochemistry` | `marker_report` | measurement (markers), condition (the stated diagnosis) |
| `consent`, `advance_directive` | `consent_directive` | observation (decisions; a person by relationship, never by name) |

A document no type scores above threshold for goes to the human-classification queue. Every extracted
attribute carries the `provenance` block (§9).

---

## 8. Prompt & schema management (DB + UI)

Classification and extraction quality lives in the prompts, their output schemas, and the classifier
taxonomy. These are **DB-backed, versioned, and edited by authorized authors in an admin UI** — not
code files — so the CDM team can iterate without a deploy, while every historical extraction stays
reproducible.

### 8.1 Model & lifecycle

- **`PromptDefinition`** is a stable registry entry: a `classifier` (one, the taxonomy owner) or an
  `extractor` (one per `key`, e.g. `lab_report`). It carries the routing config (`triggers_on_types`),
  an `enabled` flag (does the pipeline run it), and a pointer to its **`active_version`**.
- **`PromptVersion`** is one revision: `prompt_text`, `json_schema` (extractors), `taxonomy`
  (classifier: `[{type, prompt, threshold}]` — the per-type classification prompt), `model`, and `params`. Lifecycle:

  ```
  draft ──edit freely──► validate ──dry-run──► publish ──► (active)
    │                                             │
    └── clone-from any version to start a new draft
                                                  └── rollback = re-activate an older published version
  ```

  **A published version is immutable.** New changes always create a new draft. Publishing sets
  `status=published` and repoints `active_version`; the prior version stays `published` (kept for the
  history/provenance it backs) but no longer active. `archived` retires a version.

- **Full authoring.** Authors edit prompt text, model/params, the **output JSON Schema** (extractors),
  and the **taxonomy + thresholds** (classifier), all in the UI. Authors own the per-fact **domain
  payload** schema and optional document metadata; **the system supplies the fixed `facts[…]` +
  `provenance` envelope** (§9), so provenance can't be authored wrong. Guardrails: the authored schema
  must be well-formed JSON Schema, **compile to a valid Pydantic output model** (§10), and pass the
  **shape-lint** — supported-subset + reserved-field checks, and (object-typed) promop's synced
  commit contract — before it can be
  published. The full rule set and error/warning codes are in
  [`schema-lint.md`](./schema-lint.md); a bad schema can't silently break the agent or the future
  commit mapping.
- **Object-typed extractors** *(promop alignment P0–P2, 2026-11-10)* replace authored schemas.
  - **The catalog.** Fields come from the **object catalog** (`ObjectType`: measurement, condition,
    drug, procedure, observation), synced from promop's OpenAPI by `manage.py sync_object_types`.
  - **What the author does.** Selects 1..n object types on the version, optionally adding
    per-object *extraction-technique* guidance.
  - **What the system does.** It composes the prompt (`prompts/compose.py`) and builds a tagged-union
    output: `facts[] = {object_type, data, provenance}`.
  - **Publish** snapshots the selected types' definitions onto the version.
  - **Legacy versions.** A version that still carries a `json_schema` keeps working.
  - Full design: [`promop-alignment.md`](./promop-alignment.md) §3–§7; as built:
    [`implementation-plan.md`](./implementation-plan.md) → *P0–P2 as built*.

### 8.2 Runtime resolution & reproducibility

At run start the flow resolves the **active** classifier version and, per routed extractor, its
active version, **materializes it into a Pydantic AI agent** (system prompt ← `prompt_text`,
`output_type` ← the model compiled from `json_schema`, model/settings ← `model`/`params`; §10), pins
the `version_id`, and records it on `DocumentClassification.classifier_version_id` /
`ExtractionRecord.extractor_version_id` and inside `provenance.extractor.version_id`. Because the
immutable version id is recorded, a later publish changes only *future* runs; old extractions remain
exactly re-derivable (§9). Re-extraction idempotency keys on `(document, extractor_version_id)`.

### 8.3 Dry-run against a curated test set

`PromptTestSample` is a small, curated set of **real, already-parsed** documents (PHI, protected
store), optionally with an `expected_payload` gold value. A draft version can be **dry-run across the
whole set** without staging anything:

- Runs server-side on the worker (LLM keys server-side, PHI-safe), reusing the same classify/extract
  engine as the pipeline.
- Returns per-sample results **side by side** — extracted facts + provenance highlights — and, where a
  gold `expected_payload` exists, a pass/fail diff (lightweight regression).
- Authors iterate the draft until results look right, then publish. This is the guardrail that makes
  prompt/schema edits safe to do frequently.

### 8.4 API & UI

**API** (`/api/v1/prompts/…`, author-role gated): list/create definitions; list versions; create a
draft (optionally cloning a version); `PATCH` a draft (blocked once published); `validate`;
`dry-run` (against the test set); `publish`; `activate` (rollback to a prior version); toggle
`enabled` / edit routing. Test-set CRUD under `/api/v1/prompt-test-set/`.

**UI** — a "Prompts" admin area:
- **List** grouped into *Classifier* and *Extractors*: name, key, domain, `enabled` toggle, active
  version #, status.
- **Editor** (tabbed): **Prompt** (monospace, documented variable placeholders) · **Schema**
  (JSON-Schema editor with live validation + shape lint; extractors) · **Taxonomy** (editable
  `type / prompt / threshold` rows; classifier) · **Model & params** · **Routing**
  (`triggers_on_types`, extractors).
- **Version history**: versions with status/author/published-at/notes, a **diff** between two
  versions (prompt + schema), and **rollback** (activate an older one).
- **Dry-run panel**: run the draft against the test set → side-by-side result grid with provenance
  highlights and (where gold exists) pass/fail. The fact-display + highlight component is shared with
  the Review UI (§ Review UI).
- **Test-set management**: add/remove sample documents (from existing `SourceDocument`s), set optional
  expected output.

> **As built (v1):** the admin app is a routed SPA and the "Prompts" area ships as two role-gated
> pages rather than one tabbed screen — **Taxonomies** (the classifier: prompt + editable
> `type / prompt / threshold` rows) and **Extractors**. An extractor version picks catalog
> **object types** and adds optional per-object guidance; the fields shown read-only come from the
> catalog. Legacy versions keep the old editor: a prompt plus the `data` schema as
> `name / type / description / required / nullable` **attribute rows**. Either way the system owns
> the `facts` / `provenance` envelope.
>
> **Per-field hints.** An extractor version can override a field's "how it is extracted" hint. On a
> draft the hint is editable; the catalog's hint is the placeholder and can be reset. Overrides are
> stored as `field_guidance` and composed into the prompt in place of the catalog's (schema-lint §5a).
>
> **Creating and routing extractors.**
> - **+ Extractor** creates an extractor: key, name, description and the document types it runs on.
>   It starts with an empty object-typed draft, and runs once a version is published.
> - `kind` and `key` are fixed after creation, and `ad_hoc` is reserved.
> - Each extractor's **Runs on** list (`triggers_on_types`) and its enabled flag are editable. They
>   aren't versioned: a change applies to the next classified document.
> - A type missing from the active classifier taxonomy is flagged (`unknown_triggers`, schema-lint
>   §8 W120), because it would never fire.
> - A definition that has produced results can't be deleted; disable it instead. Both share one version-lifecycle
> toolbar (draft → validate → dry-run → publish → activate). The full tabbed editor + version-diff
> polish is tracked in [`TODO.md`](../TODO.md).

**Permissions:** authoring is a privileged **prompt-author** role (lead validators/admins), separate
from ordinary reviewers.

---

## 9. Provenance (char-offset, v1)

Every staged attribute carries:

```jsonc
{
  "value": { /* typed attribute, e.g. observation/condition/genetic finding */ },
  "provenance": {
    "document_id": 123,
    "origin": "manual",                     // or "fhir"
    "page": 2,                              // section index for non-paginated formats
    "char_start": 1840, "char_end": 1872,   // offsets into DocumentText page 2
    "snippet": "Hemoglobin 9.1 g/dL (L)",   // verbatim support (PHI)
    "grounding": "exact",                   // see below
    "bbox": null,                           // reserved; populated only if a geometry engine is added
    "extractor": { "key": "lab_report", "version_id": 42, "version": 3, "model": "gemini-2.5-flash" },
    "confidence": 0.93,
    "extracted_at": "2026-07-03T…"
  }
}
```

`grounding` records how the snippet was tied to the document (`pipeline/extract.py: resolve_span`):

| Value | Meaning |
|---|---|
| `exact` | The snippet is in the parsed text, verbatim; its offsets replace the model's. |
| `normalized` | The snippet is in the parsed text once whitespace and case are ignored. |
| `offsets` | No snippet match; the model's offsets select a non-empty span of the text it was given (text input only). |
| `image` | The model read the original PDF/image and its snippet isn't in the parsed text; offsets are `0, 0`. |
| `none` | Nothing grounds the fact; it is staged as `flagged`. |

The first three are **located in the text**; only those count as grounded in the test-set metrics.

In the review UI, clicking a fact highlights `[char_start, char_end)` in the rendered parsed text.
Each fact is **auditable** (who/what/where), **reviewable** (click → highlight), and **re-derivable**
— `version_id` resolves to the exact immutable `PromptVersion` (prompt + schema + model) that produced
it (§8). `bbox` stays `null` in v1; if text-span highlighting proves insufficient (e.g. many scanned
docs), §15 revisits adding a layout-aware OCR engine to populate it.

> **As built (geometry engines, `documents/geometry/engines.py`):** the review's Document view computes
> geometry on demand. It uses the **first engine that applies**, and each fact's snippet is then mapped
> to `bbox`.
> 1. **The PDF's own text layer** (pypdfium2): exact word boxes and page images, computed locally. It
>    is skipped for a near-textless PDF (a scan).
> 2. **Tesseract OCR**, in-container (`tesseract-ocr` in the image), for scans and images.
> 3. **Google Document AI**, only when `DOCAI_ENABLED`.
>
> `GEOMETRY_ENGINES` sets the order, and `DocumentGeometry.engine` records which engine ran. When no
> engine applies (e.g. plain text), geometry is `unavailable`. A DOCX, XLSX, Markdown or text file
> then shows its HTML preview (`documents/preview.py`) with each fact boxed where its text is found
> on the page, matched on letters and digits only (`review/locate.ts`), since markitdown's markup
> differs from the preview's. A fact that can't be found there is marked *not located*. Any other
> type shows the original file without boxes. The Text view always highlights the span.

---

## 10. LLM integration (Pydantic AI)

LLM calls go through **Pydantic AI**: the classifier and every extractor is a Pydantic AI `Agent`.
This is the model-agnostic layer (replacing a hand-rolled provider router), gives typed + validated
structured output natively, supports tools/retries, and is async-native for the Prefect worker.

- **Model config (fully configurable):** default `gemini-2.5-flash`, set globally by
  `settings.LLM_PROVIDER` + `settings.LLM_MODEL` and **overridable per prompt version** via
  `PromptVersion.model` (classify and extract can differ, per domain). claude/openai are reachable
  through the same agent API. **Access is per-environment:** **Vertex AI** (`google-vertex`, in-GCP, service account,
  BAA) in **staging/prod**; **Generative Language API** (`google-gla`, API key) in **local dev** —
  selected by settings.
- **Agent = materialized active version** (§8.2). An extractor agent is built from its active
  `PromptVersion`: `system_prompt` ← `prompt_text`, `output_type` ← the compiled model, model +
  `model_settings` (temperature, …) ← `model`/`params`. The classifier agent's `output_type` is the
  multi-label taxonomy result.
- **Dynamic output models — the bridge to UI-authored schemas.** Schemas are DB-authored JSON Schema
  (§8), so each is compiled to a Pydantic model at run time (`pydantic.create_model` / `TypeAdapter`)
  and handed to the agent as `output_type`. Pydantic AI then enforces structured output + validation;
  the provenance fields (snippet, char range, confidence) are part of the model, so **a fact missing
  its span fails validation** — the §3 hard rule is enforced by the type, not by ad-hoc checks.
- **Retries:** agent `retries=` + `ModelRetry` re-prompt on validation failure; a **refusal guard**
  short-circuits so we never spend retries on a refusal. Long-document **paging** (page window +
  overlap + dedup) stays in the extract task, not the agent.
- **Prompts/schemas are DB-backed & versioned** (§8) — the LLM layer receives a resolved
  `PromptVersion`; it does not read prompt files.
- **Testing:** Pydantic AI's `TestModel` / `FunctionModel` replace the model in unit tests, so CI runs
  offline and deterministic — no monkeypatched SDK client.
- **Keys server-side only** — agents run on the Prefect worker, never client-side.
- **Observability (optional):** Pydantic AI emits OpenTelemetry. If wired to Logfire, **self-host or
  disable content capture** — prompts/outputs are PHI. Off by default (§13).

---

## 11. Auth & users

Users are the **internal CDM validation team** (admin tooling), not patients. **CDEW is a standalone
admin app, like PRISM** (`healthkey-ai/prism`). It integrates with promop but runs independently:
- **Who acts.** Staff sign in and **process documents on behalf of patients** (§11.1). Patients never
  use CDEW, and CDEW is not embedded in phr.
- **What CDEW keeps to itself.** Unlike PRISM, which shares promop's database, `SECRET_KEY` and
  session cookie, CDEW keeps **its own database and secrets**. It integrates with promop **only
  through promop's API**, because it holds uncommitted PHI and writes to promop
  (`promop-alignment.md` §2.6–§2.7).

Auth is **hybrid**: identity comes from the staff member's **identity host**, while **role grants
are managed locally**. CDEW follows **hk-labs' partner-auth pattern** (`hk-labs`
`backend/apps/accounts/`), extended to trust **several issuers at once** through a trusted-issuer
map `{issuer: jwks_url}` (#31 Part A):

| Identity host | Token | Provider |
|---|---|---|
| **promop-hosted** (the family default) | promop's family-auth RS256 access token (`iss` = promop's origin), verified against `…/api/v1/family/auth/jwks/` | JWKS provider (hk-labs' `PhrTokenProvider`), one entry in the issuer map |
| **phr self-hosted** | a phr installation's RS256 access token (`iss` = its origin, or legacy `healthkey-phr`), verified against `…/api/v1/auth/jwks/` | the same JWKS provider, another entry in the issuer map |
| **Org-owned Firebase** | a Firebase ID token (`iss` = `https://securetoken.google.com/<project>`), verified by `firebase-admin` | `FirebaseTokenProvider` |
| **Local** (dev, break-glass, admin-provisioned accounts) | CDEW's own SimpleJWT | — |

- **Routing.** `PartnerAuthentication` routes each bearer token to the provider whose `can_handle`
  matches its unverified `iss`, verifies it, and maps the claims to the house OIDC `Identity`
  (`AUTH_USER_MODEL`, unique on `(issuer, sub)` only; the global `sub` uniqueness hk-labs fixed in
  its #59 must go).
- **No introspection URLs.** Every token verifies offline against JWKS.
- **Exchange.** The first sign-in auto-provisions the Identity. The login page offers each configured
  host and exchanges its token for a CDEW JWT pair at `POST /api/v1/auth/partner-token/`.
- **Firebase.** "No Firebase anywhere in the HealthKey family" means HealthKey runs none of its own;
  an **org-owned** Firebase is a supported mode.
- *Revised 2026-11-09. This originally planned Firebase via `hk-identity`. An interim edit wrongly
  dropped Firebase, and a later one embedded CDEW in phr; both were superseded.*

A local role table assigns **reviewer** (verify/approve), **prompt-author** (manage
prompts/schemas/taxonomy, §8), and **admin** (roles + config), edited via an admin UI. DRF
`IsAuthenticated` (identity) + per-role permission gates (local roles). This keeps sign-in central
while letting validation own its own role assignments.

**Accounts are admin-provisioned — there is no self-service sign-up.** An admin creates a local
identity and grants/edits its roles through the **Users** admin screen (`/api/v1/auth/users/`,
admin-gated: list · create with email+password+roles · `PATCH …/{id}/roles/`). The login screen is
the only unauthenticated surface. Sign-in with a promop, phr or Firebase account works through
`PartnerAuthentication` once wired (#31). An auto-provisioned identity gets **no** CDEW roles until
an admin grants them; a provider's own role claims are never auto-granted.

### 11.1 Acting on behalf of patients
Staff upload and review documents **for** a patient, chosen per document (design: #112, D1;
`promop-alignment.md` §2.7).
- **Existing patients** come from a promop patient picker, using the staff member's own promop
  sign-in so promop's access rules apply. Staff signed in via phr or Firebase need the fallback D1
  chooses.
  - **Built (admins):** at a promop password sign-in, CDEW keeps the admin's promop token pair
    sealed server-side (`accounts.PartnerCredential`, refreshed under a row lock because promop
    rotates refresh tokens; dropped at sign-out). `GET /api/v1/patients/?search=` searches promop
    `patient-records` as that admin and returns person id, name, email and organization.
  - **Assigning.** On the inbox, an admin picks the patient at upload (`person_id`) or assigns an
    existing unverified document (`POST /documents/{id}/patient/`). The server re-checks the patient
    with promop as that admin, then sets `patient_ref = promop:<person_id>`, `person_id`,
    `patient_name`, and the linking admin and time. The email is shown, never stored.
  - An issuer gets the picker by setting `patients_url` in `PARTNER_AUTH_ISSUERS`.
- **New patients** are provisioned with email + organization.
- **Organization scope.** Staff act only for organizations they are allowed: promop's grants when
  signed in via promop, CDEW-local grants otherwise.
- **Audit.** The **acting staff identity** is recorded on every staged, reviewed and committed record,
  and uploading captures the staff member's attestation that they are authorised for that patient.
  Commits to promop use CDEW's service token (`DOCUMENT_EXTRACTION`).

---

## 12. Commit to promop (next iteration — noted, not built in v1)

When v1's staging is trusted, add the commit phase:

- **Coding.** Code approved facts to OMOP standard concepts — labs via the ported hk-labs LOINC
  three-tier matcher (code-first → alias → name, with unit/value-type gates); conditions → SNOMED,
  meds → RxNorm, units → UCUM, via the OMOP vocab tables (pin the Athena release). Keep source +
  standard both. Unmapped → human review.
- **Write path — via the connector, not direct.** promop **rejects direct patient writes**; commits
  go through its `/api/fhir/sync/` connector as FHIR resources. The FHIR/OMOP-shaped extractor
  schemas make this a thin mapping. (Confirm whether labs use a dedicated sync endpoint like
  hk-labs' `/api/lab-results/sync/` or the general `/api/fhir/sync/`.)
- `ExtractionRecord` gains `status=committed` + `committed_ref`, closing the provenance loop.

---

## 13. Safety (HIPAA)

- **Provenance snippets, parsed text, and test-set documents are PHI** — protected store only; never
  in logs, Prefect run logs, error payloads, or client errors. Errors use safe category codes.
- **Immutable originals** kept so any fact traces back; deletion cascades document → text →
  classifications → extractions.
- **LLM keys server-side only**; model calls (including dry-runs) on the worker.
- **Human-in-the-loop before commit** — nothing reaches promop without review; in v1 nothing commits.
- **Auditability** — every extraction records its immutable prompt/schema `version_id` + model;
  reviewer + timestamp on every approval; prompt versions record author + published-at.

---

## 14. Relationship to existing systems

- **hk-labs** — source of reusable patterns (LOINC matcher, async/cancel machinery, extraction
  hardening, frontend conventions). Its lab path becomes one extractor here; we port, not import
  (separate repo). The LLM layer itself is **Pydantic AI** (§10), not hk-labs' hand-rolled provider
  router.
- **promop** — the eventual sink (OMOP CDM); writes go through its `/api/fhir/sync/` connector.
- **HealthTree FHIR Validation SOP** — the human review workflow this automates: "find the document →
  select text → label with traceability → categorize → verify" becomes "LLM pre-fills, reviewer
  verifies." Categories and traceability labels (⌘D/⌘L/⌘G/⌘P/⌘I) map onto our document types and
  extractor domains.
- **Upstream FHIR→documents** — clinical notes pulled from FHIR are turned into documents by an
  upstream step and enter this pipeline as `SourceDocument(origin=fhir)`.

---

## 15. Decisions

### Resolved

- **Gemini access** — Vertex AI (`google-vertex`, BAA) in staging/prod; Generative Language API
  (`google-gla`, API key) in local dev; per-environment via settings (§10).
- **Prefect deployment** — self-hosted; thread dispatch first on Render staging, then a server and
  worker; local process work pool for dev; no Prefect Cloud (§6).
- **Prefect ↔ Django coupling** — ORM-in-worker (§6).
- **Auth / roles** — a standalone admin app like PRISM. Staff sign in via promop, phr or Firebase
  (partner auth, a multi-issuer map); role grants live in a local table; staff act on behalf of
  patients (§11, §11.1).
- **Scanned/image documents in v1** — defer OCR; flag text-less scans to the human queue and measure
  volume (§5). Geometry OCR (Chandra/DeepSeek) is a tracked future option — [`TODO.md`](../TODO.md).
- **`unclassified` triage** — **split** into `ambiguous` vs `out_of_taxonomy` reasons (both queue to
  human classification; queue is triageable by reason) (§3, §4).
- **Environments & delivery** — `dev` → **staging**, `main` → **production** (later). Every change
  lands via a PR into `dev`; **GitHub Actions CI** (backend `ci.sh` gate + frontend build/lint) is a
  **required status check**, with branch protection on `dev`/`main` (PR-only, no direct pushes). Repo:
  `healthkey-ai/cdew` (private).
  - **Staging** is deployed **on Render, independently, like PRISM**: a `render.yaml` in this repo,
    its own Postgres, deployed after CI (#31 Part C). It is still unbuilt — tracked in
    [`TODO.md`](../TODO.md).
  - **Real PHI waits** for a BAA-covered Render workspace and the Google BAA (#102).
  - **Production's host is still open** (GCP was the earlier plan).

### Resolved as default (low-stakes; revisit any time)

- **Classifier / extractor model** — start **both on `gemini-2.5-flash`**, **configurable** globally
  (`settings.LLM_PROVIDER`/`LLM_MODEL`) and per prompt version (`PromptVersion.model`) (§10).
- **Pydantic AI observability** — **off in v1**; rely on Prefect run state + PHI-safe category-code
  logging. Self-hosted OTel is a later option (§10, §13, [`TODO.md`](../TODO.md)).
- **Test-set gold values** — **small, prompt-author-owned** sample set per extractor; `expected_payload`
  **optional** (side-by-side visual review is the baseline; gold adds pass/fail where authored) (§8.3).

See [`implementation-plan.md`](./implementation-plan.md) for the phased build-out and
[`TODO.md`](../TODO.md) for deferred options.
