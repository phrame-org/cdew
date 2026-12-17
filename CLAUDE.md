# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

CDEW (Clinical Data Extraction Workflow) — admin tooling + AI flows that **clean, extract, and
validate** clinical data. A document enters (uploaded or FHIR-derived), is parsed to text,
classified (multi-label), and has structured attributes extracted by an LLM; every attribute carries
**provenance** back to the exact char-span it came from. A human reviewer verifies/corrects/approves
in an admin UI. `FHIR → documents → CDEW → promop`.

`docs/design.md` is the authoritative spec — read it before non-trivial work; sections are
cross-referenced throughout the code as "design §N". `docs/implementation-plan.md` tracks phased
build-out; `docs/schema-lint.md` specifies the schema shape-lint error/warning codes.

**Status:** v1 is complete end-to-end (Phases 0–6: ingest → parse → classify → extract → stage →
review). The commit-to-promop step (Phase 7) and FHIR-sync source (Phase 8) are deferred. The
README's "Status" section understates this. Deferred work + promotion triggers live in `TODO.md`.

## Commands

Backend (`cd backend`, venv active):
- `./ci.sh` — the full local gate: `ruff check` + `makemigrations --check --dry-run` + `manage.py check` + `pytest`. **Run this before considering backend work done.**
- `pytest` — tests. Runs **offline** (SQLite in-memory, LLM mocked) via `DJANGO_SETTINGS_MODULE=config.settings.test` (set in `pytest.ini`). No DB/network needed.
- `pytest apps/pipeline/tests.py::ClassName::test_name` — single test. Test files match `tests.py`, `test_*.py`, `*_tests.py` under `apps/`.
- `make lint` / `make fmt` — `ruff check .` / `ruff format .`
- `python manage.py bootstrap_dev --email you@x.org --roles admin,prompt_author,reviewer` — creates an Identity + role grants, prints a JWT for local API calls.
- `python manage.py sync_object_types [--fixture | --file F | --dry-run | --save-fixture]` — refresh the object catalog from promop's OpenAPI (`PROMOP_BASE_URL`); migrations seed it from the captured fixture.
- Real (non-test) runs need Postgres. With no `DATABASE_URL`, Django uses `postgres:///cdew` (local socket, OS user) — `createdb cdew` once. See README for the Docker option.

Full stack in Docker (repo root): `docker compose up -d --build` — frontend :5173, api :8000,
Prefect UI :4200, worker, Postgres on **:5544** (`cdew` + `prefect` DBs). Backend services read
`backend/.env`; run Django commands inside via `docker compose exec api python manage.py <cmd>`.

Deploy (Render staging, #31 Part C): `render.yaml` + the **root** `Dockerfile` (API + built SPA in
one container; `backend/Dockerfile` is the compose/dev image). Pushes to `dev` deploy only after CI
passes (`autoDeployTrigger: checksPass`). Setup steps: README → *Deploy*. Staging is synthetic data
only until the BAAs (#102).

Frontend (`cd frontend`):
- `npm run dev` — Vite on :5173, proxies `/api` → `:8000` (the proxy resolves IPv4-first because Django's dev server binds IPv4 only).
- `npm run build` — `tsc -b && vite build`. `npm run lint` — eslint.

## Architecture

Standalone Django/DRF service + React admin, with a Prefect worker for orchestration and gemini (via
Pydantic AI) for LLM calls. Reuses hk-labs patterns but is a separate service with its own stack.

### Backend — `backend/apps/`

- **`core`** — health probe.
- **`accounts`** — hybrid auth (design §11). `Identity` is `AUTH_USER_MODEL` (currently vendored; slated to come from the shared `hk-identity` package). **Role grants are local**: `RoleAssignment` + `Role` enum (`reviewer` / `prompt_author` / `admin`). Gate views with `permissions.py` (`IsReviewer` / `IsPromptAuthor` / `IsAdmin`; admins pass every gate). Bearer auth flows through `PartnerAuthentication` (pluggable providers, empty by default) then SimpleJWT.
- **`documents`** — `SourceDocument` (immutable original, sha256 dedup per patient) + `DocumentText` (parsed text, versioned by parser). `ingest.py`, `parsing.py` (markitdown). Also owns the **review** surface (`review.py`, `review_urls.py`, mounted at `/api/v1/extractions/`, reviewer-gated).
- **`pipeline`** — the orchestrator. `ExtractionJob` is the UI's source of truth for progress (status/stage/progress/errors). `ExtractionRecord` holds staged/approved facts + provenance.
- **`prompts`** — DB-backed, versioned prompt/schema registry (design §8). `PromptDefinition` (a `classifier` or an `extractor`, with `active_version`) + `PromptVersion` (immutable once published: `prompt_text`, `taxonomy`, `model`, `params`; extractors: `object_types` + `guidance` + publish-time `object_type_snapshot`, or a legacy `json_schema`). `PromptTestSample` for dry-runs. **`ObjectType`** is the object catalog (promop alignment P0) — synced from promop's OpenAPI by `manage.py sync_object_types` (`catalog.py`; captured fixture for tests/seed), never author-edited. Genomics types (`genomic_variant`, CDEW-only `genomic_report`) come instead from the reviewed, pinned `fixtures/promop_genomics_contract.json` — change it only by review — and stay uncommittable via `ObjectType.commit_hold` until promop#1245.

### The pipeline (the spine)

Per-document flow: **ingest → parse → classify → route → extract → stage**. Two important seams:

1. **`service.execute_pipeline(job_id)` is the single source of truth for job-state transitions.**
   `flows.py` (the Prefect `@flow`) is a thin wrapper around it. Keep stage transitions and job
   status changes in `service.py`, not in the flow or dispatch.
2. **`dispatch.py` chooses how the flow runs** via `settings.PREFECT_DISPATCH`: `local` (synchronous
   in-process, no Prefect runtime imported — this is what tests use, keeping CI hermetic) · `thread`
   (background thread, ephemeral Prefect) · `deployment` (trigger a registered self-hosted
   deployment, store `flow_run_id`). This mirrors hk-labs' `TASK_BACKEND` pattern.

Classification is **multi-label**: each taxonomy type is scored independently (zero/one/many types
per doc). A routed type marked `exclusive` in the taxonomy drops the other routed types; `exclusive`
is `true` or an integer rank, and only the routed types of the highest rank stay (`mrd`, `bone_marrow`
rank 1; `full_medical_records` rank 2 — `classify.apply_taxonomy`). No type above its threshold → the doc routes to the
**human-classification queue**, never dropped (`NEEDS_CLASSIFICATION` status). Routing (`prompts/resolve.py`) maps routed types → the
union of enabled extractors whose `triggers_on_types` intersect.

### LLM layer — `prompts/agents.py` (design §10)

The classifier and every extractor is a **Pydantic AI `Agent`** materialized from a `PromptVersion`.
Key invariants when touching this:

- **Never call the LLM directly in tests.** `classify_scores` / `extract_facts` are the boundary
  functions; `settings.CLASSIFIER_SCORES_FN` / `EXTRACT_FACTS_FN` let tests point at deterministic
  doubles (the test settings do this so CI never hits gemini). Prefer Pydantic AI `TestModel` /
  `FunctionModel` over monkeypatching an SDK client.
- **Authored schemas compile to Pydantic models at runtime** (`schema.compile_model`) and become the
  agent's `output_type`. `build_extraction_output_model` wraps the authored `data` schema in the
  **fixed, system-owned `facts[]` + `provenance` envelope** — authors never write provenance, so it
  can't be authored wrong. Because provenance fields are *required*, a fact the model can't ground
  **fails validation and is never staged-as-clean** (the design §3 hard rule, enforced by the type).
- **Object-typed extractors** (promop alignment P2):
  - **Output.** `build_extraction_output_model` builds a **discriminated union** on `object_type`
    over the version's catalog types, each type's `data` compiled from its `source_schema`.
  - **Prompt.** The system prompt comes from `compose.compose_extraction_prompt`. It is pure and
    golden-tested; keep it that way. Its `relevance` argument stays `None` until P2b.
  - **Wording.** Never normalize extracted `*_source_value` wording beyond whitespace; promop's
    curators own synonyms.
  - **Context.** The extract stage takes one `ExtractionContext`; add new run inputs there, not as
    new positional arguments.
- Model selection is per-environment: `GEMINI_BACKEND=vertex` → `google-vertex:` (staging/prod, BAA)
  vs `gla` → `google-gla:` (dev, API key). Global default `LLM_MODEL`, overridable per
  `PromptVersion.model`.

### Schema shape-lint — `prompts/lint/`

The gate that decides whether an authored prompt version may be **published**. Advisory on
`validate`, hard gate on `publish` (any `error` blocks). What it checks:
- **Object-typed extractors:** known catalog types (§5a), plus promop's **commit contract**
  (P4, §5). The contract is each `ObjectType.promop_required`, synced from promop. A required field
  nothing fills is `W101`, and becomes `E110` once that type's `commit_enabled` is flipped in the
  Django admin. There is no hand-kept per-domain registry.
- **Legacy `json_schema` extractors:** JSON-Schema subset/compilability and reserved fields, plus
  `W171`.
- **Classifier taxonomies:** slugs and thresholds, and each type's `promop_doc_type` against the
  synced `DocumentType`s (P3).

Full code table in `docs/schema-lint.md` — keep it in sync with `lint/linter.py`.

### Frontend — `frontend/src/`

Vite + React 19 + TS + Tailwind v4 + shadcn + @tanstack/react-query v5. House conventions:
- **Feature-scoped `api.ts`** per feature under `features/*/`; `App.tsx` composes the panels.
- **`lib/api.ts`** — the axios instance: attaches the JWT, refreshes once on 401 (single in-flight refresh promise). Import this, don't create new axios instances.
- **`lib/keys.ts`** — the `KEYS` query-key factory; reference it for consistent cache invalidation rather than inlining key arrays.
- `@` aliases `./src`.

## Workflow

- `dev` is the default working branch — open PRs into `dev`. **`dev` → staging, `main` →
  production** (later). Repo: `phrame-org/cdew` (private; moved from `healthkey-ai/cdew`, whose
  URLs still redirect).
- **NEVER push directly to `dev` (or `main`) — every change lands via a PR**, no matter how
  small (hotfixes, docs, one-liners included). Branch → push → PR → CI green → merge. `dev` and
  `main` are branch-protected (PR-only); **GitHub Actions CI** (backend `ci.sh` + frontend
  build/lint, `.github/workflows/ci.yml`) is a required status check. Merging to `dev` is meant to
  deploy staging — **staging isn't provisioned yet** (planned on Render, independent like PRISM:
  #31, `TODO.md`), so no auto-deploy fires today; still treat a `dev` merge as a staging release.
- For simple commit/push/PR, use plain `git`/`gh` directly (not the `/ship` skill).
- **Working directory is the repo root (`cdew/`)**, which contains `backend/`,
  `frontend/`, and `docs/`. Reference every file by plain **relative path from the root**:
  `backend/apps/...`, `frontend/src/...`, `docs/...`. **Never `cd`, never use absolute
  paths, shell variables, or `--pythonpath`.**
  - **Django:** `backend/.venv/bin/python backend/manage.py <cmd>` (Python adds `backend/`
    to `sys.path` automatically — no `--pythonpath`/`--settings` needed).
  - **pytest:** `backend/.venv/bin/python -m pytest -c backend/pytest.ini backend/apps/...`.
  - **frontend:** `pnpm -C frontend <script>` (pnpm's own dir flag — not a `cd`).
- **Modify source files with the Edit/Write tools only.** Never edit code via Bash —
  not `cat >>`, `echo >>`, `tee`, heredocs, and **not in-place stream editors either
  (`sed -i`, `perl -pi`, `awk`)**. Use Edit for changes to existing files and Write for
  new files. (Bash heredocs remain fine for non-source uses like git commit messages.)
  - **This includes `python3 << 'EOF' … open(p,'w').write(s) … EOF` script-edits.** They
    fail SILENTLY and PARTIALLY: a syntax error (e.g. a `'''`-quote clash) or a failed
    `assert old in s` aborts the script mid-run, so files edited before the failure are
    written while the rest are not — and the exit is easy to miss when other commands in
    the same block still print "ok". You then reason about a file state that doesn't
    exist. Lesson (2026-07-06): use Edit/Write, which error loudly and atomically per
    file. If a scripted batch ever slips through, **re-read every target file to confirm
    the change actually landed** before moving on — don't trust the script's own output.

## Conventions & guardrails

- **PHI is everywhere sensitive** (design §13): parsed text, provenance snippets, test-set docs.
  **Never log PHI** — not exception text, not model output. The pipeline catches exceptions and logs
  **safe category codes only** (e.g. `{"code": "parse_failed"}`), never `str(exc)`. Follow this when
  adding error handling. Originals + PHI live in the private object store (GCS → S3 → local FS
  precedence in `settings/base.py`); the DB holds parsed text + structured JSON (single PHI boundary).
- **Reproducibility:** classify/extract pin the **immutable `*_version_id`** they ran under onto their
  output rows. A later publish only affects future runs; old extractions stay re-derivable. Preserve
  this when changing prompt resolution.
- **Idempotency:** sha256 dedup at ingest + versioned parse + `(document, *_version_id)` keys — a
  re-run replaces prior rows for that version, never duplicates.
- Settings are split `config/settings/{base,development,production,test}.py`. Tests use `test`
  (SQLite, LLM doubles); it's wired via `pytest.ini` — don't override `DJANGO_SETTINGS_MODULE` in
  tests.
- Upload caps/accepted MIME types are defined once in `settings/base.py`
  (`DOCUMENT_UPLOAD_*`) and are the source of truth for serializers, tests, and the frontend.
