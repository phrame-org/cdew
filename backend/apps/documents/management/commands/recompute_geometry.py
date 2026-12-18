"""Recompute cached geometry and fact boxes with the current engines and mapping
(docs/scan-boxes-plan.md). Geometry is computed once, when a reviewer first opens
the Document view, then reused, so a better engine or mapping reaches existing
documents only through this.

    python manage.py recompute_geometry --doc 128 [129 …]   # these documents
    python manage.py recompute_geometry --all                # every document with geometry
    python manage.py recompute_geometry --all --remap-only   # re-box facts from stored words, no OCR

Runs inline (no Prefect): OCR takes seconds a page. Prints ids and counts only —
never document text.
"""
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Recompute documents' geometry (OCR) and re-map their facts' boxes."

    def add_arguments(self, parser):
        which = parser.add_mutually_exclusive_group(required=True)
        which.add_argument("--doc", type=int, nargs="+", metavar="ID", help="document ids")
        which.add_argument("--all", action="store_true", help="every document that already has geometry")
        parser.add_argument("--remap-only", action="store_true",
                            help="re-map facts' boxes from the stored words; don't run OCR again")

    def handle(self, *args, **options):
        from apps.documents.geometry.mapping import populate_bboxes
        from apps.documents.geometry.service import execute_geometry
        from apps.documents.models import DocumentGeometry, GeometryStatus, SourceDocument

        remap_only = options["remap_only"]
        if options["all"]:
            ids = list(DocumentGeometry.objects.order_by("document_id").values_list("document_id", flat=True))
        else:
            ids = sorted(set(options["doc"]))
            missing = set(ids) - set(SourceDocument.objects.filter(id__in=ids).values_list("id", flat=True))
            if missing:
                raise CommandError(f"no such document: {', '.join(map(str, sorted(missing)))}")

        failed = 0
        for doc_id in ids:
            if remap_only:
                geom = DocumentGeometry.objects.filter(document_id=doc_id).first()
                if geom is None or geom.status != GeometryStatus.READY:
                    self.stdout.write(f"doc {doc_id}: skipped (no ready geometry to re-map)")
                    continue
                populate_bboxes(geom.document)
            else:
                geom = execute_geometry(doc_id)  # OCR again, then re-map (service.py)
                if geom.status == GeometryStatus.FAILED:
                    failed += 1
            self.stdout.write(f"doc {doc_id}: {geom.status} engine={geom.engine or '-'} {self._located(doc_id)}")

        summary = f"{len(ids)} document(s) {'re-mapped' if remap_only else 'recomputed'}"
        if failed:
            raise CommandError(f"{summary}; {failed} failed")
        self.stdout.write(self.style.SUCCESS(summary))

    @staticmethod
    def _located(doc_id: int) -> str:
        from apps.documents.models import ExtractionRecord

        records = list(ExtractionRecord.objects.filter(document_id=doc_id).only("provenance"))
        boxed = sum(1 for r in records if (r.provenance or {}).get("bbox"))
        return f"boxed={boxed}/{len(records)}"
