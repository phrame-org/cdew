"""Pydantic AI agents (design §10): the classifier and the extractors.

Materializes a classifier `PromptVersion` into a Pydantic AI agent that scores
each taxonomy type independently, and an extractor version into one whose
output is the facts/provenance envelope. Model is per-version-overridable and
configurable per environment (Vertex staging/prod, GLA dev). Tests pass a
`TestModel`/`FunctionModel` as `model` to run hermetically.
"""
import logging
from types import SimpleNamespace

from django.conf import settings
from pydantic import BaseModel, Field

logger = logging.getLogger("apps.prompts")


class TypeScore(BaseModel):
    type: str
    confidence: float = Field(ge=0.0, le=1.0)


class ClassificationOutput(BaseModel):
    """Per-type confidence scores; a document may match zero, one, or many."""

    scores: list[TypeScore] = Field(default_factory=list)


def _uses_anthropic() -> bool:
    return (settings.LLM_PROVIDER or "").strip().lower() == "anthropic"


def resolve_model_name(version) -> str:
    """The model a run uses: the version's pinned ``model`` when it belongs to the
    deployment's provider family (``claude-*`` on Anthropic, anything else on
    Gemini), otherwise ``settings.LLM_MODEL``. Seeded versions pin a Gemini model,
    so a Claude-only deployment must not try to call Gemini for them."""
    pinned = (getattr(version, "model", "") or "").strip()
    if pinned and pinned.startswith("claude") == _uses_anthropic():
        return pinned
    return settings.LLM_MODEL


def default_model(version):
    """Build the Pydantic AI model for this version (design §10).

    ``LLM_PROVIDER=anthropic``: Claude through the Anthropic API (the hk-labs
    setup on Render). Otherwise Gemini: Vertex / Google Cloud (BAA) via ADC in
    staging/prod, or the Gemini API (GLA, API key) in dev. Provider names per
    pydantic-ai: ``google-cloud`` (Vertex) / ``google`` (GLA).
    """
    name = resolve_model_name(version)
    if _uses_anthropic():
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(name, provider=AnthropicProvider(api_key=settings.ANTHROPIC_API_KEY or None))

    from pydantic_ai.models.google import GoogleModel

    if settings.GEMINI_BACKEND == "vertex":
        from pydantic_ai.providers.google_cloud import GoogleCloudProvider

        provider = GoogleCloudProvider(
            project=settings.GOOGLE_CLOUD_PROJECT or None,
            location=settings.VERTEX_LOCATION or None,
        )
    else:
        from pydantic_ai.providers.google import GoogleProvider

        provider = GoogleProvider(api_key=settings.GEMINI_API_KEY or None)
    return GoogleModel(name, provider=provider)


def _model_settings(version):
    """Sampling settings for a run (design §10, #50). Greedy decoding (temperature
    0) with a fixed seed by default so re-running the same version over the same
    document yields stable facts; overridable per version via ``params``
    (``temperature``, ``seed``, ``top_p``, ``top_k``, ``max_tokens``).

    On Claude these sampling knobs don't exist (current models reject
    temperature/top_p/top_k with a 400, and there is no seed): runs use adaptive
    thinking with an optional effort level (``params.effort`` or LLM_EFFORT) and a
    generous ``max_tokens``. Adaptive thinking is set explicitly so the request
    doesn't depend on pydantic-ai's per-model defaults. It is compatible with the
    forced tool choice pydantic-ai uses for structured output (budget-based extended
    thinking is not); models that reject forcing outright are handled by
    pydantic-ai's profiles.
    """
    params = version.params or {}
    if _uses_anthropic():
        from pydantic_ai.models.anthropic import AnthropicModelSettings

        kwargs = {
            "max_tokens": params.get("max_tokens", settings.LLM_MAX_TOKENS),
            "anthropic_thinking": {"type": "adaptive"},
        }
        effort = params.get("effort") or settings.LLM_EFFORT
        if effort:
            kwargs["anthropic_effort"] = effort
        return AnthropicModelSettings(**kwargs)

    from pydantic_ai.models.google import GoogleModelSettings

    kwargs = {
        "temperature": params.get("temperature", settings.LLM_TEMPERATURE),
        "seed": params.get("seed", settings.LLM_SEED),
    }
    for key in ("top_p", "top_k", "max_tokens"):
        if key in params:
            kwargs[key] = params[key]
    return GoogleModelSettings(**kwargs)


def _type_prompt(t: dict) -> str:
    """The per-type classification prompt (``prompt``; legacy rows use ``description``)."""
    return (t.get("prompt") or t.get("description") or "").strip()


def _system_prompt(version) -> str:
    """Combine the version's overall Classification prompt with each type's own
    per-type prompt (design §8) — both guide the multi-label scoring."""
    lines = [
        version.prompt_text.strip(),
        "",
        "Document types — each line is a type followed by its per-type prompt describing "
        "how to recognise it. Return a confidence 0.0–1.0 for every type that plausibly "
        "applies (a document may be several types at once; omit types that clearly don't):",
    ]
    for t in version.taxonomy:
        lines.append(f"- {t['type']}: {_type_prompt(t)}")
    return "\n".join(lines)


def classify_scores(version, text: str, *, model=None) -> list[TypeScore]:
    """Run the classifier agent; return raw per-type scores (thresholds applied later)."""
    from pydantic_ai import Agent

    agent = Agent(
        model or default_model(version),
        output_type=ClassificationOutput,
        system_prompt=_system_prompt(version),
        model_settings=_model_settings(version),
        retries=2,
    )
    max_chars = (version.params or {}).get("max_chars", 8000)
    result = agent.run_sync(text[:max_chars] or "(empty document)")
    return list(result.output.scores)


# ── Transcription: OCR at parse for scans and photos (design §5) ────────────

TRANSCRIBE_PROMPT = """You transcribe scanned clinical documents into plain text, exactly as printed.

Rules:
- Copy every character as printed: numbers, decimal points, units, signs (<, >, <=, >=, +, -),
  dates, IDs and spelling. Never correct, normalise, round, convert or complete anything.
- Read in natural order: top to bottom; a table row by row, one row per line, cells separated by " | ".
- Keep headings, labels, footnotes and small print. Skip pure decoration (logos, lines, shading).
- Text you can't read: write [illegible]. Never guess a value.
- Output only the transcription: no commentary, no Markdown fences.
- Start each page with a line of its own: <<<PAGE n>>> (n = 1, 2, …)."""

# Bump when TRANSCRIBE_PROMPT changes, so a re-parse is visibly a different transcription.
TRANSCRIBE_VERSION = "1"
_PAGE_MARK = r"^<<<PAGE\s+(\d+)>>>\s*$"
_FENCE = r"^\s*```[\w-]*\s*$"


class TranscriptTruncated(Exception):
    """The model stopped at its token limit: the transcript is incomplete."""


def split_pages(transcript: str) -> list[str]:
    """Split a transcript on its ``<<<PAGE n>>>`` lines; no marks → one page.
    Markdown fence lines (despite the prompt) are dropped."""
    import re

    transcript = re.sub(_FENCE, "", transcript or "", flags=re.MULTILINE)
    parts = re.split(_PAGE_MARK, transcript, flags=re.MULTILINE)
    if len(parts) == 1:
        return [transcript.strip()] if transcript.strip() else []
    pages = parts[2::2]  # [preamble, n, text, n, text, …]
    return [p.strip() for p in pages]


def transcription_model_name() -> str:
    return resolve_model_name(SimpleNamespace(model=settings.PARSE_TRANSCRIBE_MODEL))


def transcribe_pages(document: dict, *, model=None) -> list[str]:
    """Transcribe a scanned PDF or an image (``{"data": bytes, "media_type": str}``)
    with the deployment's multimodal model; one string per page. The prompt asks
    for a verbatim transcription: a model that "fixes" values would be worse than
    OCR that drops them."""
    from pydantic_ai import Agent, BinaryContent

    version = SimpleNamespace(model=settings.PARSE_TRANSCRIBE_MODEL,
                              params={"max_tokens": settings.PARSE_TRANSCRIBE_MAX_TOKENS})
    agent = Agent(
        model or default_model(version),
        output_type=str,
        system_prompt=TRANSCRIBE_PROMPT,
        model_settings={**_model_settings(version), "timeout": settings.PARSE_TRANSCRIBE_TIMEOUT},
        retries=1,
    )
    result = agent.run_sync([
        "Transcribe this document.",
        BinaryContent(data=document["data"], media_type=document["media_type"]),
    ])
    if getattr(result.response, "finish_reason", None) == "length":
        raise TranscriptTruncated()  # partial text would classify as if complete → let OCR run
    return split_pages(result.output)


# ── Extraction (design §8, §9) ──────────────────────────────────────────────

# Fixed, system-owned provenance block — the model-supplied subset (schema-lint §4).
# Required fields mean a fact the model can't ground fails Pydantic validation and
# is retried, never staged-as-clean (the §3 hard rule enforced by the type).
class ExtractProvenance(BaseModel):
    page: int = 0
    char_start: int
    char_end: int
    snippet: str
    confidence: float = Field(ge=0.0, le=1.0)


_PROVENANCE_INSTRUCTIONS = (
    "For EVERY fact you output, populate `provenance`: set `snippet` to the exact "
    "verbatim substring of the document the fact came from, and `char_start`/`char_end` "
    "to that substring's character offsets in the document text. If the document is "
    "attached as a PDF/image and you cannot determine character offsets, set both to 0 — "
    "the verbatim `snippet` is what matters. Set `confidence` in [0,1]. Never output a "
    "fact that isn't supported by a verbatim snippet."
)


def _is_multimodal_mime(mime: str | None) -> bool:
    """gemini reads PDFs and images natively. For these we feed the ORIGINAL
    document, not markitdown text — markitdown flattens tables/gauge layouts and
    detaches values from their rows (#84)."""
    return bool(mime) and (mime == "application/pdf" or mime.startswith("image/"))


def _extraction_input(version, text: str, document: dict | None):
    """The agent's user input. When the original document is a PDF/image, send it
    as BinaryContent so the model reads the true layout; otherwise send the text."""
    if document and document.get("data") and _is_multimodal_mime(document.get("media_type")):
        from pydantic_ai import BinaryContent

        return [
            "Extract the structured facts from this document.",
            BinaryContent(data=document["data"], media_type=document["media_type"]),
        ]
    max_chars = (version.params or {}).get("max_chars", 12000)
    return text[:max_chars] or "(empty document)"


def build_extraction_output_model(version):
    """The extractor's output type, inside the fixed facts/provenance envelope
    (design §8).

    Object-typed (alignment §4.3, #96): ``facts`` is a discriminated union keyed by
    ``object_type`` over the version's object types, each fact's ``data`` compiled
    from that type's ``source_schema``. A fact failing its own type's schema, or
    lacking provenance, fails validation and is retried — the §3 hard rule, per
    object type. Legacy: one authored ``json_schema`` for every fact.
    """
    from typing import Annotated, Literal, Union

    from pydantic import create_model

    from .schema import compile_model

    key = version.definition.key
    if not version.is_object_typed:
        data_model = compile_model(version.json_schema, name=f"{key}_data")
        fact = create_model(f"{key}_fact", data=(data_model, ...), provenance=(ExtractProvenance, ...))
        return create_model(f"{key}_output", facts=(list[fact], Field(default_factory=list)))

    definitions = version.object_type_definitions()
    if not definitions:
        raise ValueError("no object type definitions for this version")
    facts = [
        create_model(
            f"{key}_{d['key']}_fact",
            object_type=(Literal[d["key"]], ...),
            data=(compile_model(d["source_schema"], name=f"{key}_{d['key']}_data"), ...),
            provenance=(ExtractProvenance, ...),
        )
        for d in definitions
    ]
    item = facts[0] if len(facts) == 1 else Annotated[Union[tuple(facts)], Field(discriminator="object_type")]
    return create_model(f"{key}_output", facts=(list[item], Field(default_factory=list)))


def _extraction_system_prompt(version) -> str:
    if version.is_object_typed:
        from .compose import compose_extraction_prompt

        composed = compose_extraction_prompt(version.object_type_definitions(), version.guidance,
                                             field_guidance=getattr(version, "field_guidance", None))
        return f"{composed}\n\n{_PROVENANCE_INSTRUCTIONS}"
    return f"{version.prompt_text.strip()}\n\n{_PROVENANCE_INSTRUCTIONS}"


def extract_facts(version, text: str, *, model=None, document: dict | None = None) -> list[dict]:
    """Run the extractor agent; return facts as plain dicts ({object_type, data,
    provenance} for object-typed versions, {data, provenance} for legacy ones).

    When ``document`` (``{"data": bytes, "media_type": str}``) is a PDF/image, the
    ORIGINAL document is sent to the (multimodal) model instead of the flattened
    markitdown text (#84). Provenance validation/stamping happens in the pipeline;
    here we just get validated, snippet-bearing facts.
    """
    from pydantic_ai import Agent

    output_model = build_extraction_output_model(version)
    agent = Agent(
        model or default_model(version),
        output_type=output_model,
        system_prompt=_extraction_system_prompt(version),
        model_settings=_model_settings(version),
        retries=2,
    )
    result = agent.run_sync(_extraction_input(version, text, document))
    return [f.model_dump() for f in result.output.facts]
