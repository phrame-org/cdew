"""The extractors seeded for every classifier type (migration 0015, #32)."""
import importlib

from django.apps import apps as django_apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from apps.documents.ingest import ingest_upload
from apps.documents.parsing import parse_document
from apps.pipeline.extract import ExtractionContext, extract_document
from apps.prompts.lint.linter import lint_version
from apps.prompts.models import ObjectType, PromptDefinition
from apps.prompts.resolve import get_active_classifier, resolve_extractors

SEEDED = ["office_visit", "medical_records", "imaging_report", "marker_report", "consent_directive"]
migration = importlib.import_module("apps.prompts.migrations.0015_seed_document_extractors")


class SeededExtractorTests(TestCase):
    def test_every_taxonomy_type_routes_to_an_extractor(self):
        taxonomy = [t["type"] for t in get_active_classifier().taxonomy]  # the active classifier version
        assert taxonomy
        unrouted = [t for t in taxonomy if not resolve_extractors([t])]
        assert unrouted == []

    def test_seeded_versions_are_published_object_typed_and_pass_lint(self):
        catalog = {o.key: {**o.definition(), "commit_enabled": o.commit_enabled} for o in ObjectType.objects.all()}
        for key in SEEDED:
            d = PromptDefinition.objects.get(key=key)
            v = d.active_version
            assert d.enabled and d.kind == "extractor" and v.status == "published", key
            assert v.object_types and set(v.object_type_snapshot) == set(v.object_types), key
            assert set(v.guidance) <= set(v.object_types), key
            result = lint_version("extractor", prompt_text=v.prompt_text, object_types=v.object_types,
                                  guidance=v.guidance, field_guidance=v.field_guidance, catalog=catalog)
            assert result.ok, (key, [f for f in result.findings if f.level == "error"])

    def test_an_existing_key_is_left_untouched(self):
        # A deployment that authored its own "office_visit" keeps it on migrate.
        PromptDefinition.objects.filter(key="office_visit").delete()
        own = PromptDefinition.objects.create(kind="extractor", key="office_visit", name="Ours",
                                              enabled=False, triggers_on_types=["office_visit"])
        migration.forward(django_apps, None)
        own.refresh_from_db()
        assert (own.name, own.enabled, own.active_version_id) == ("Ours", False, None)
        assert PromptDefinition.objects.filter(key__in=SEEDED).count() == len(SEEDED)

    def test_a_type_already_covered_under_another_key_is_not_seeded_twice(self):
        # An extractor authored as "visit_notes", triggering on office_visit: seeding
        # "office_visit" too would extract every visit twice.
        PromptDefinition.objects.filter(key="office_visit").delete()
        lab = PromptDefinition.objects.get(key="lab_report")
        PromptDefinition.objects.create(kind="extractor", key="visit_notes", name="Visit notes", enabled=True,
                                        triggers_on_types=["office_visit"], active_version=lab.active_version)
        migration.forward(django_apps, None)
        assert not PromptDefinition.objects.filter(key="office_visit").exists()
        assert [e.key for e in resolve_extractors(["office_visit"])] == ["visit_notes"]

    def test_an_imaging_report_is_extracted(self):
        doc, _ = ingest_upload(SimpleUploadedFile(
            "ct.txt", b"PET/CT. Left axillary node 2.1 cm, SUVmax 6.4 g/mL.", content_type="text/plain"), "P1")
        parse_document(doc)
        doc.refresh_from_db()
        assert extract_document(ExtractionContext(document=doc, routed_types=("imaging",))) >= 1
        assert set(doc.extractions.values_list("extractor_key", flat=True)) == {"imaging_report"}
