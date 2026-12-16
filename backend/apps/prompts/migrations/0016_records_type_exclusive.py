"""Route a medical-records bundle to the records extractor only.

A bundle holds labs, imaging, pathology and visit notes, so the classifier also
scores those types above threshold and the document fanned out to five
extractors with heavily overlapping facts. The taxonomy gains a per-type
``exclusive`` flag (classify.apply_taxonomy): a routed exclusive type drops every
non-exclusive routed type.

Published versions are immutable, so this publishes a new classifier version —
the active one with ``exclusive: true`` on ``full_medical_records`` — and makes
it active. Skipped when there is no such type or it already carries the flag.
"""
from django.db import migrations
from django.db.models import Max
from django.utils import timezone

EXCLUSIVE = "full_medical_records"


def forward(apps, schema_editor):
    PromptDefinition = apps.get_model("prompts", "PromptDefinition")
    PromptVersion = apps.get_model("prompts", "PromptVersion")

    for classifier in PromptDefinition.objects.filter(kind="classifier"):
        active = classifier.active_version
        if active is None:
            continue
        rows = [t for t in active.taxonomy if isinstance(t, dict)]
        target = next((t for t in rows if t.get("type") == EXCLUSIVE), None)
        if target is None or target.get("exclusive") is True:
            continue
        taxonomy = [{**t, "exclusive": True} if t is target else t for t in active.taxonomy]
        version = PromptVersion.objects.create(
            definition=classifier,
            version=(classifier.versions.aggregate(m=Max("version"))["m"] or 0) + 1,
            status="published",
            prompt_text=active.prompt_text,
            taxonomy=taxonomy,
            model=active.model,
            params=active.params,
            notes=f"{EXCLUSIVE} is exclusive: a records bundle routes to the records extractor only.",
            published_at=timezone.now(),
        )
        classifier.active_version = version
        classifier.save(update_fields=["active_version"])


class Migration(migrations.Migration):
    dependencies = [("prompts", "0015_seed_document_extractors")]
    # One-way: documents may have been classified under the new version by then.
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
