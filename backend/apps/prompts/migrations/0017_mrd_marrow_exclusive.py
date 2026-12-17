"""An MRD report and a bone-marrow report route to their own type only.

An MRD report names its method (NGS, flow), so the classifier also scored ``ngs``
and the NGS extractor ran beside the genetics one. A marrow report carries its
IHC panel, so ``immunohistochemistry`` was routed too and the markers were
extracted twice. Both types become exclusive at rank 1; ``full_medical_records``
moves to rank 2, so a bundle that holds a marrow or MRD report still routes to
the records extractor alone (classify.apply_taxonomy keeps only the routed types
of the highest rank).

Published versions are immutable, so this publishes a new version of the seeded
classifier with the ranks and makes it active. An author's own choice is kept:
``mrd`` / ``bone_marrow`` change only when they carry no ``exclusive`` key, and
``full_medical_records`` only when it is still rank 1 (0016's ``true``). Nothing
is published when nothing changes.
"""
from django.db import migrations
from django.db.models import Max
from django.utils import timezone

CLASSIFIER_KEY = "document_classifier"  # prompts.resolve.CLASSIFIER_KEY, frozen here
NEW_EXCLUSIVE = ("mrd", "bone_marrow")
RECORDS = "full_medical_records"


def _ranked(row):
    if not isinstance(row, dict):
        return row
    if row.get("type") in NEW_EXCLUSIVE and "exclusive" not in row:
        return {**row, "exclusive": 1}
    if row.get("type") == RECORDS and row.get("exclusive") in (True, 1):  # True == 1
        return {**row, "exclusive": 2}
    return row


def forward(apps, schema_editor):
    PromptDefinition = apps.get_model("prompts", "PromptDefinition")
    PromptVersion = apps.get_model("prompts", "PromptVersion")

    for classifier in PromptDefinition.objects.filter(kind="classifier", key=CLASSIFIER_KEY):
        active = classifier.active_version
        if active is None:
            continue
        taxonomy = [_ranked(t) for t in active.taxonomy]
        if taxonomy == active.taxonomy:
            continue
        version = PromptVersion.objects.create(
            definition=classifier,
            version=(classifier.versions.aggregate(m=Max("version"))["m"] or 0) + 1,
            status="published",
            prompt_text=active.prompt_text,
            taxonomy=taxonomy,
            model=active.model,
            params=active.params,
            notes="mrd and bone_marrow are exclusive (rank 1); full_medical_records outranks them (rank 2).",
            published_at=timezone.now(),
        )
        classifier.active_version = version
        classifier.save(update_fields=["active_version"])


class Migration(migrations.Migration):
    dependencies = [("prompts", "0016_records_type_exclusive")]
    # One-way: documents may have been classified under the new version by then.
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
