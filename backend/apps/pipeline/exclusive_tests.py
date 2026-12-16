"""Exclusive taxonomy types: a records bundle routes to the records extractor only
(classify.apply_taxonomy; migration prompts/0016)."""
from django.test import SimpleTestCase, TestCase

from apps.pipeline.classify import apply_taxonomy
from apps.prompts.lint.linter import lint_taxonomy
from apps.prompts.resolve import get_active_classifier, resolve_extractors

TAXONOMY = [
    {"type": "full_medical_records", "threshold": 0.5, "prompt": "A bundle.", "exclusive": True},
    {"type": "lab_results", "threshold": 0.5, "prompt": "Labs."},
    {"type": "imaging", "threshold": 0.5, "prompt": "Imaging."},
]


def _scores(**kw):
    return [{"type": t, "confidence": c} for t, c in kw.items()]


class ExclusiveRoutingTests(SimpleTestCase):
    def test_a_routed_exclusive_type_drops_the_others(self):
        scores, routed, _, _ = apply_taxonomy(TAXONOMY, _scores(full_medical_records=0.9, lab_results=0.8, imaging=0.7))
        assert routed == ["full_medical_records"]
        assert {s["type"]: s["confidence"] for s in scores}["lab_results"] == 0.8  # still scored

    def test_an_exclusive_type_under_threshold_changes_nothing(self):
        _, routed, _, _ = apply_taxonomy(TAXONOMY, _scores(full_medical_records=0.3, lab_results=0.8, imaging=0.7))
        assert routed == ["imaging", "lab_results"]

    def test_without_the_flag_routing_is_multi_label(self):
        plain = [{**t, "exclusive": False} for t in TAXONOMY]
        _, routed, _, _ = apply_taxonomy(plain, _scores(full_medical_records=0.9, lab_results=0.8))
        assert routed == ["full_medical_records", "lab_results"]

    def test_lint_rejects_a_non_boolean_flag(self):
        bad = [{**TAXONOMY[0], "exclusive": "yes"}]
        assert [f.code for f in lint_taxonomy(bad) if f.level == "error"] == ["E063"]
        assert not [f for f in lint_taxonomy(TAXONOMY) if f.level == "error"]


class RecordsClassifierVersionTests(TestCase):
    def test_the_active_classifier_marks_records_exclusive(self):
        version = get_active_classifier()
        flags = {t["type"]: t.get("exclusive", False) for t in version.taxonomy}
        assert flags["full_medical_records"] is True
        assert [t for t, f in flags.items() if f] == ["full_medical_records"]
        assert version.status == "published"

    def test_a_bundle_reaches_only_the_records_extractor(self):
        version = get_active_classifier()
        raw = _scores(full_medical_records=0.95, lab_results=0.9, imaging=0.9, office_visit=0.85,
                      immunohistochemistry=0.8)
        _, routed, _, _ = apply_taxonomy(version.taxonomy, raw)
        assert routed == ["full_medical_records"]
        assert [e.key for e in resolve_extractors(routed)] == ["medical_records"]
