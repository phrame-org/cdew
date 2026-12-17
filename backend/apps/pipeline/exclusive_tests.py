"""Exclusive taxonomy types: a routed exclusive type drops the other routed types,
and the highest rank wins (classify.apply_taxonomy; migrations prompts/0016, 0017)."""
from django.test import SimpleTestCase, TestCase

from apps.pipeline.classify import apply_taxonomy, exclusive_rank
from apps.prompts.lint.linter import lint_taxonomy
from apps.prompts.resolve import get_active_classifier, resolve_extractors

TAXONOMY = [
    {"type": "full_medical_records", "threshold": 0.5, "prompt": "A bundle.", "exclusive": 2},
    {"type": "bone_marrow", "threshold": 0.5, "prompt": "A marrow report.", "exclusive": True},
    {"type": "mrd", "threshold": 0.5, "prompt": "An MRD report.", "exclusive": 1},
    {"type": "immunohistochemistry", "threshold": 0.5, "prompt": "IHC."},
    {"type": "lab_results", "threshold": 0.5, "prompt": "Labs."},
    {"type": "imaging", "threshold": 0.5, "prompt": "Imaging."},
]


def _scores(**kw):
    return [{"type": t, "confidence": c} for t, c in kw.items()]


def _routed(taxonomy=TAXONOMY, **kw):
    return apply_taxonomy(taxonomy, _scores(**kw))[1]


class ExclusiveRoutingTests(SimpleTestCase):
    def test_rank(self):
        assert [exclusive_rank(v) for v in (True, 1, 2, False, None, 0, -1, "yes", 1.5)] == [1, 1, 2, 0, 0, 0, 0, 0, 0]

    def test_a_routed_exclusive_type_drops_the_others(self):
        scores, routed, _, _ = apply_taxonomy(TAXONOMY, _scores(full_medical_records=0.9, lab_results=0.8, imaging=0.7))
        assert routed == ["full_medical_records"]
        assert {s["type"]: s["confidence"] for s in scores}["lab_results"] == 0.8  # still scored

    def test_a_marrow_report_drops_its_ihc_panel(self):
        assert _routed(bone_marrow=0.9, immunohistochemistry=0.8) == ["bone_marrow"]

    def test_the_highest_rank_wins(self):
        assert _routed(full_medical_records=0.9, bone_marrow=0.9, mrd=0.8, lab_results=0.8) == ["full_medical_records"]

    def test_equal_ranks_stay_together(self):
        assert _routed(bone_marrow=0.9, mrd=0.8, immunohistochemistry=0.8) == ["bone_marrow", "mrd"]

    def test_an_exclusive_type_under_threshold_changes_nothing(self):
        assert _routed(full_medical_records=0.3, lab_results=0.8, imaging=0.7) == ["imaging", "lab_results"]

    def test_without_the_flag_routing_is_multi_label(self):
        plain = [{**t, "exclusive": False} for t in TAXONOMY]
        assert _routed(plain, full_medical_records=0.9, lab_results=0.8) == ["full_medical_records", "lab_results"]

    def test_lint_accepts_a_boolean_or_a_positive_rank(self):
        assert not [f for f in lint_taxonomy(TAXONOMY) if f.level == "error"]
        for bad in ("yes", 0, -1, 1.5, None):
            taxonomy = [{**TAXONOMY[0], "exclusive": bad}]
            assert [f.code for f in lint_taxonomy(taxonomy) if f.level == "error"] == ["E063"], bad


class MigrationRowTests(SimpleTestCase):
    def test_an_authors_choice_is_kept(self):
        import importlib

        ranked = importlib.import_module("apps.prompts.migrations.0017_mrd_marrow_exclusive")._ranked
        assert ranked({"type": "mrd"})["exclusive"] == 1
        assert ranked({"type": "mrd", "exclusive": False}) == {"type": "mrd", "exclusive": False}
        assert ranked({"type": "bone_marrow", "exclusive": 3})["exclusive"] == 3
        assert ranked({"type": "full_medical_records", "exclusive": True})["exclusive"] == 2
        assert ranked({"type": "full_medical_records"}) == {"type": "full_medical_records"}
        assert ranked({"type": "full_medical_records", "exclusive": False})["exclusive"] is False
        assert ranked({"type": "ngs"}) == {"type": "ngs"}


class ActiveClassifierTests(TestCase):
    def test_the_active_classifier_ranks_records_over_mrd_and_marrow(self):
        version = get_active_classifier()
        ranks = {t["type"]: exclusive_rank(t.get("exclusive")) for t in version.taxonomy}
        assert {t: r for t, r in ranks.items() if r} == {"full_medical_records": 2, "mrd": 1, "bone_marrow": 1}
        assert version.status == "published"

    def test_a_bundle_reaches_only_the_records_extractor(self):
        version = get_active_classifier()
        raw = _scores(full_medical_records=0.95, lab_results=0.9, imaging=0.9, office_visit=0.85,
                      immunohistochemistry=0.8, bone_marrow=0.8, mrd=0.7)
        _, routed, _, _ = apply_taxonomy(version.taxonomy, raw)
        assert routed == ["full_medical_records"]
        assert [e.key for e in resolve_extractors(routed)] == ["medical_records"]

    def test_an_mrd_report_reaches_only_the_genetics_extractor(self):
        version = get_active_classifier()
        _, routed, _, _ = apply_taxonomy(version.taxonomy, _scores(mrd=0.95, ngs=0.9))
        assert routed == ["mrd"]
        assert [e.key for e in resolve_extractors(routed)] == ["genetics_report"]

    def test_a_marrow_report_reaches_only_the_genetics_extractor(self):
        version = get_active_classifier()
        _, routed, _, _ = apply_taxonomy(version.taxonomy, _scores(bone_marrow=0.95, immunohistochemistry=0.9))
        assert routed == ["bone_marrow"]
        assert [e.key for e in resolve_extractors(routed)] == ["genetics_report"]
