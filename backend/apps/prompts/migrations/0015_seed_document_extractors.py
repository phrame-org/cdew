"""Seed an extractor for every classifier type that had none (#32).

Before this, documents routed to imaging, cytometry, immunohistochemistry, full
medical records, consent or advance directive were classified but produced no
facts, and office visits only had an extractor where one was authored in the UI.
Each extractor below is object-typed over the existing catalog types, published
and enabled. A seed is skipped when its key already exists (e.g. an
`office_visit` authored on a deployment, left untouched) or when enabled,
published extractors already cover all of its trigger types under other keys.
"""
from django.db import migrations
from django.utils import timezone

CLINICAL_TYPES = ["condition", "drug", "procedure", "observation", "measurement"]

EXTRACTORS = [
    {
        "key": "office_visit",
        "name": "Office visit extractor",
        "description": "Diagnoses, therapies, procedures, assessments and vitals from a clinic or progress note.",
        "triggers": ["office_visit"],
        "object_types": CLINICAL_TYPES,
        "guidance": {
            "condition": "Diagnoses in the assessment and history, with their status (active, in remission, "
                         "relapsed) as written.",
            "drug": "Current and past therapies, including regimens and supportive medications, with start and "
                    "stop dates where stated. Plans for future therapy were not received — skip them.",
            "observation": "Performance status (ECOG, Karnofsky), staging, response assessments, allergies and "
                           "tobacco use.",
            "measurement": "Vital signs and single values stated in the note (weight, blood pressure). A "
                           "tabulated lab panel belongs to the lab extractor — skip it.",
        },
    },
    {
        "key": "medical_records",
        "name": "Medical records extractor",
        "description": "Diagnoses, therapies, procedures, assessments and results across a multi-encounter "
                       "records bundle.",
        "triggers": ["full_medical_records"],
        "object_types": CLINICAL_TYPES,
        "guidance": {
            "condition": "Each distinct diagnosis once, with its earliest stated date and its latest status.",
            "drug": "Each therapy line with its start and stop dates; a regimen written as one name is one fact.",
            "procedure": "Procedures performed, each with its own date (biopsies, surgeries, transplants, "
                         "radiation).",
            "observation": "Staging, performance status and response assessments, each with the date of the "
                           "encounter it comes from.",
            "measurement": "Results reported in the bundle, each dated by its own collection or encounter date — "
                           "never the bundle's print date.",
        },
    },
    {
        "key": "imaging_report",
        "name": "Imaging report extractor",
        "description": "The study, its findings and measured lesions from radiology and nuclear-medicine reports.",
        "triggers": ["imaging"],
        "object_types": ["procedure", "observation", "measurement"],
        "guidance": {
            "procedure": "Only the imaging study this report is about (e.g. 'PET/CT skull base to mid-thigh', "
                         "'bilateral screening mammogram') with its date. Treatments or studies mentioned in the "
                         "history or comparison are not this report's procedures — skip them.",
            "observation": "Each impression or finding as written (e.g. 'BI-RADS 2', 'Deauville 4', 'no lytic "
                           "lesions'), dated by the study date.",
            "measurement": "Each measured lesion or uptake as its own fact: what was measured and where in "
                           "measurement_source_value (e.g. 'Left axillary node short axis', 'Left axillary node "
                           "SUVmax'), the number and unit as written. Skip technique details (tracer dose, "
                           "blood glucose, uptake time, contrast volume).",
        },
    },
    {
        "key": "marker_report",
        "name": "Marker panel extractor (flow cytometry, IHC)",
        "description": "Marker results and the stated diagnosis from flow cytometry and immunohistochemistry "
                       "reports.",
        "triggers": ["cytometry", "immunohistochemistry"],
        "object_types": ["measurement", "condition"],
        "guidance": {
            "measurement": "One fact per marker (e.g. 'CD5', 'ER', 'HER2', 'Ki-67'): the result as written in "
                           "value_as_string ('positive', 'negative', '2+', 'dim'), a stated percentage in "
                           "value_as_number with its unit, and the specimen.",
            "condition": "Only the diagnosis the report concludes (e.g. 'chronic lymphocytic leukemia', "
                         "'invasive ductal carcinoma'), not differentials.",
        },
    },
    {
        "key": "consent_directive",
        "name": "Consent and advance directive extractor",
        "description": "What was consented to or directed, by whom and when, from consent forms and advance "
                       "directives.",
        "triggers": ["consent", "advance_directive"],
        "object_types": ["observation"],
        "guidance": {
            "observation": "Record ONLY decisions, one fact each, dated by the signature date: the treatment or "
                           "procedure consented to (observation_source_value 'Consent', value_as_string the "
                           "treatment as written); a health care agent or proxy (observation_source_value "
                           "'Health care proxy', value_as_string the relationship as written, e.g. 'daughter'); "
                           "each resuscitation or life-sustaining treatment choice as written. Nothing else in "
                           "the document is a fact here: not the risks, benefits, alternatives or instructions "
                           "discussed. Never record another person's name in any field — the relationship only.",
        },
        "field_guidance": {
            "observation": {
                "value_source_value": "The value as written, except a person: their relationship only (e.g. "
                                      "'spouse'), never their name.",
            },
        },
    },
]


def forward(apps, schema_editor):
    from apps.prompts.catalog import SNAPSHOT_FIELDS

    ObjectType = apps.get_model("prompts", "ObjectType")
    PromptDefinition = apps.get_model("prompts", "PromptDefinition")
    PromptVersion = apps.get_model("prompts", "PromptVersion")
    fields = [f for f in SNAPSHOT_FIELDS if f in {x.name for x in ObjectType._meta.get_fields()}]
    catalog = {o.key: {f: getattr(o, f) for f in fields} for o in ObjectType.objects.all()}
    now = timezone.now()

    for spec in EXTRACTORS:
        if PromptDefinition.objects.filter(key=spec["key"]).exists():
            continue
        if any(t not in catalog for t in spec["object_types"]):
            continue
        # Types an enabled, published extractor already covers (whatever its key):
        # seeding another would extract the same documents twice.
        covered = {t for d in PromptDefinition.objects.filter(kind="extractor", enabled=True,
                                                              active_version__isnull=False)
                   for t in d.triggers_on_types or []}
        if set(spec["triggers"]) <= covered:
            continue
        definition = PromptDefinition.objects.create(
            kind="extractor",
            key=spec["key"],
            name=spec["name"],
            description=spec["description"],
            enabled=True,
            triggers_on_types=spec["triggers"],
        )
        version = PromptVersion.objects.create(
            definition=definition,
            version=1,
            status="published",
            object_types=spec["object_types"],
            guidance=spec["guidance"],
            field_guidance=spec.get("field_guidance", {}),
            object_type_snapshot={k: catalog[k] for k in spec["object_types"]},
            notes="Seeded: an extractor for every classifier type (#32).",
            published_at=now,
        )
        definition.active_version = version
        definition.save(update_fields=["active_version"])


class Migration(migrations.Migration):
    dependencies = [("prompts", "0014_promptversion_field_guidance")]
    # One-way: the seeded extractors may have produced facts by the time anyone rolls back.
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
