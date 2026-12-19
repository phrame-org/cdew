import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Check, FileText, Image as ImageIcon, Loader2, Plus, Sparkles, Wand2, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  type ExtractionRecord,
  type Geometry,
  isNative,
  useClassifyDocument,
  useDocument,
  useDocumentExtractions,
  useDocumentText,
  useGeometry,
  useTriggerGeometry,
} from "@/features/documents/api";
import { OriginalDocument } from "@/features/documents/OriginalDocument";
import { FIELD_LABELS, type ObjectType, useObjectTypes } from "@/features/prompts/api";
import { isJobActive, useJobs } from "@/features/workflow/api";
import { api } from "@/lib/api";
import { codePointToUtf16 } from "@/lib/offsets";
import { cn } from "@/lib/utils";
import { AdHocExtractDialog } from "./AdHocExtractDialog";
import { useReviewActions } from "./api";
import { outlinePath } from "./bands";
import { type Located, PreviewOverlay } from "./PreviewOverlay";
import { useClientWidth, useNaturalSize, useScroller, useWheelZoom, useZoom } from "./zoom";
import { ZoomControls } from "./ZoomControls";

const NO_FACTS: ExtractionRecord[] = []; // stable, so the preview overlay doesn't re-measure each render

/** Fetch a page image as an authed blob → object URL (an <img src> can't send the
 * Bearer token). Revokes on unmount. */
function usePageImageUrl(docId: number, page: number): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let obj: string | null = null;
    let cancelled = false;
    api
      .get(`/documents/${docId}/pages/${page}/image/`, { responseType: "blob" })
      .then((r) => {
        if (!cancelled) {
          obj = URL.createObjectURL(r.data as Blob);
          setUrl(obj);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      if (obj) URL.revokeObjectURL(obj);
    };
  }, [docId, page]);
  return url;
}

/** Centre [x, y] (0..1) of a fact's dominant bbox cluster on a page. A fact's
 * boxes usually share one row; if a stray box lands elsewhere, cluster by y and
 * take the largest group so we scroll to where the boxes actually cluster. */
function clusterCenter(rects: number[][]): [number, number] {
  const sorted = [...rects].sort((a, b) => a[1] + a[3] - (b[1] + b[3]));
  if (sorted.length === 0) return [0, 0];
  const yc = (r: number[]) => (r[1] + r[3]) / 2;
  const GAP = 0.05; // > one row-height apart → a separate cluster
  let bestStart = 0;
  let bestLen = 1;
  let curStart = 0;
  for (let i = 1; i <= sorted.length; i++) {
    if (i === sorted.length || yc(sorted[i]) - yc(sorted[i - 1]) > GAP) {
      if (i - curStart > bestLen) {
        bestLen = i - curStart;
        bestStart = curStart;
      }
      curStart = i;
    }
  }
  // The centre of that cluster, across as well as down (zoomed in, the page is
  // wider than the panel) — a stray box elsewhere pulls neither.
  const cluster = sorted.slice(bestStart, bestStart + bestLen);
  const x = (Math.min(...cluster.map((r) => r[0])) + Math.max(...cluster.map((r) => r[2]))) / 2;
  return [x, cluster.reduce((a, r) => a + yc(r), 0) / cluster.length];
}

/** One page image with SVG bbox overlays. Normalized boxes (0..1) map to the
 * image via a 0 0 1 1 viewBox. Click a box → select the fact. */
function PageOverlay({
  docId,
  page,
  facts,
  active,
  onPick,
  zoom = 1,
}: {
  docId: number;
  page: number;
  facts: ExtractionRecord[];
  active: ExtractionRecord | null;
  onPick: (f: ExtractionRecord) => void;
  zoom?: number; // the page is drawn scaled by this (a CSS transform on its wrapper)
}) {
  const url = usePageImageUrl(docId, page);
  const anchorRef = useRef<HTMLDivElement>(null);
  const activeBox = active?.provenance.bbox?.page === page ? active?.provenance.bbox : null;
  const [anchorX, anchorY] = activeBox ? clusterCenter(activeBox.rects) : [0, 0];
  // Scroll the active fact's cluster into view on every selection change — even
  // when the next fact is on the same page (a per-page flag wouldn't re-fire).
  useEffect(() => {
    // inline "nearest": scroll sideways only as much as needed, and not the page
    // around the panel.
    if (activeBox) anchorRef.current?.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
  }, [active?.id, activeBox, anchorY]);
  const pageFacts = useMemo(() => facts.filter((f) => f.provenance.bbox?.page === page), [facts, page]);
  // One outline per connected region: the line bands (following each line's tilt)
  // merged where they overlap or touch (bands.ts) — worked out once per fact, not
  // on every selection; only the selected fact's padded outline is redrawn.
  const outlines = useMemo(
    () => new Map(pageFacts.map((f) => [f.id, outlinePath(f.provenance.bbox?.rects ?? [])])),
    [pageFacts],
  );
  const activeOutline = useMemo(
    () => (activeBox ? outlinePath(activeBox.rects, 0.005) : ""), // a few px larger, so it doesn't clip the text
    [activeBox],
  );
  return (
    <div className="relative overflow-hidden rounded border bg-white">
      {activeBox && (
        <div
          ref={anchorRef}
          className="pointer-events-none absolute"
          style={{ top: `${anchorY * 100}%`, left: `${anchorX * 100}%` }}
        />
      )}
      {url ? (
        <img src={url} alt={`page ${page}`} className="block w-full" />
      ) : (
        <div className="flex h-40 items-center justify-center text-xs text-muted-foreground">loading page {page}…</div>
      )}
      <svg viewBox="0 0 1 1" preserveAspectRatio="none" className="absolute inset-0 h-full w-full">
        {pageFacts.flatMap((f) => {
          const isActive = active?.id === f.id;
          const d = isActive ? activeOutline : outlines.get(f.id);
          return d
            ? [
                <path
                  key={f.id}
                  d={d}
                  fillRule="nonzero" // overlapping fallback shapes stay filled; union holes wind the other way
                  strokeLinejoin="round"
                  vectorEffect="non-scaling-stroke"
                  // non-scaling-stroke undoes the viewBox, not the zoom's CSS transform
                  strokeWidth={(isActive ? 2.5 : 1.5) / zoom}
                  onClick={() => onPick(f)}
                  className={cn(
                    "cursor-pointer transition-colors",
                    isActive
                      ? "fill-transparent stroke-warning"
                      : "fill-transparent stroke-transparent hover:fill-primary/10 hover:stroke-primary/50",
                  )}
                />,
              ]
            : [];
        })}
      </svg>
    </div>
  );
}

/** The document-image view: pages with fact bbox overlays, or loading/failed state.
 * A type without page geometry (DOCX, XLSX, Markdown, text) shows its HTML
 * preview with the facts boxed where their text is found (PreviewOverlay). */
function DocumentImageView({
  docId,
  mime,
  content,
  toUnit,
  geometry,
  facts,
  active,
  onPick,
  onLocated,
}: {
  docId: number;
  mime: string;
  content: string;
  toUnit: (offset: number) => number;
  geometry: Geometry | undefined;
  facts: ExtractionRecord[];
  active: ExtractionRecord | null;
  onPick: (f: ExtractionRecord) => void;
  onLocated: (located: Located | null) => void;
}) {
  if (mime && !isNative(mime) && geometry?.status !== "ready") {
    return (
      <PreviewOverlay
        key={docId}
        docId={docId}
        mime={mime}
        content={content}
        toUnit={toUnit}
        facts={facts}
        active={active}
        onPick={onPick}
        onLocated={onLocated}
      />
    );
  }
  if (!geometry || geometry.status === "pending") {
    return (
      <div className="flex h-40 items-center justify-center gap-2 rounded-md border text-xs text-muted-foreground">
        <Loader2 className="size-4 animate-spin" />
        Extracting document geometry…
      </div>
    );
  }
  if (geometry.status !== "ready") {
    // No geometry (no engine for this file, or it failed): show the document as
    // it is, just without the highlight overlay. The Text view still highlights.
    return (
      <div className="flex min-h-0 flex-1 flex-col gap-1.5">
        <p className="text-[11px] text-muted-foreground">
          Highlights aren’t available for this document — use the Text view to see where a fact came from.
        </p>
        <OriginalDocument docId={docId} mime={mime} className="min-h-[60vh] flex-1" />
      </div>
    );
  }
  return (
    <ScanPages key={docId} docId={docId} pages={geometry.pages} facts={facts} active={active} onPick={onPick} />
  );
}

/** Fit page never zooms out further than this, whatever the panel measures. */
const FIT_FLOOR = 0.1;

/** The scan/photo pages with their fact overlays, zoomable (#164): laid out at
 * the panel's width and drawn scaled by one transform, each page's image and its
 * overlay together, so the boxes stay on their text. */
function ScanPages({
  docId,
  pages,
  facts,
  active,
  onPick,
}: {
  docId: number;
  pages: Geometry["pages"];
  facts: ExtractionRecord[];
  active: ExtractionRecord | null;
  onPick: (f: ExtractionRecord) => void;
}) {
  const { ref: scrollRef, el: scroller, setRef } = useScroller();
  const { zoom, setZoom } = useZoom(docId);
  useWheelZoom(scroller, scrollRef, zoom, setZoom);
  // The pages are laid out at the panel's width and drawn at `zoom` with one
  // transform, inside a sizer of the zoomed size — gaps and borders scale too,
  // so zooming around a point is exact (zoom.ts).
  const panelWidth = useClientWidth(scrollRef, scroller);
  const pagesRef = useRef<HTMLDivElement>(null);
  const natural = useNaturalSize(pagesRef);
  // Fit page: the tallest page (height over width) fits the panel's height, and
  // the page in view (at the panel's middle) lands at the top.
  const fitPage = () => {
    const el = scrollRef.current;
    const tallest = Math.max(...pages.map((p) => (p.width > 0 ? p.height / p.width : 1)));
    if (!el || panelWidth <= 0) return;
    const box = el.getBoundingClientRect();
    // The part of the panel visible in the window. Below the lg layout the panel
    // isn't height-bounded (its own height is the whole zoomed document's) and
    // the window scrolls instead; with little of it on screen, fit the window.
    const top = Math.max(0, box.top);
    const visible = Math.min(box.bottom, window.innerHeight) - top;
    const height = visible >= window.innerHeight / 4 ? visible : Math.min(el.clientHeight, window.innerHeight);
    const middle = top + Math.max(0, visible) / 2;
    const pageEls = Array.from(pagesRef.current?.children ?? []);
    const found = pageEls.findIndex((p) => p.getBoundingClientRect().bottom >= middle);
    const index = found >= 0 ? found : pageEls.length - 1;
    const fit = Math.max(FIT_FLOOR, height / (panelWidth * tallest));
    setZoom(fit, fit);
    requestAnimationFrame(() => {
      const target = pagesRef.current?.children[Math.max(0, index)];
      if (!target) return;
      // The page in view to the top — of the panel, or of the window where the
      // panel doesn't scroll itself.
      if (el.scrollHeight > el.clientHeight + 1) {
        el.scrollTop += target.getBoundingClientRect().top - el.getBoundingClientRect().top;
      } else {
        target.scrollIntoView({ block: "start" });
      }
    });
  };
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-1">
      <div className="flex justify-end">
        <ZoomControls zoom={zoom} setZoom={setZoom} scroller={scrollRef} onFitPage={fitPage} />
      </div>
      {/* Its width never depends on what's inside (contain: inline-size), so the
          zoomed pages — wider than the panel — can't widen it, nor the layout
          around it: that fed back into the width they're laid out at and grew
          without end. And a stable gutter: a scrollbar appearing as the zoom grows
          mustn't change that width either. */}
      <div ref={setRef} className="min-h-0 min-w-0 flex-1 overflow-auto [contain:inline-size] [scrollbar-gutter:stable]">
        <div style={{ width: panelWidth * zoom, height: natural.height * zoom }}>
          <div
            ref={pagesRef}
            className="space-y-3"
            style={{ width: panelWidth || "100%", transform: `scale(${zoom})`, transformOrigin: "0 0" }}
          >
            {pages.map((p) => (
              <PageOverlay key={p.page} docId={docId} page={p.page} facts={facts} active={active} onPick={onPick}
                zoom={zoom} />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** A catalog field's base JSON type ("number", "integer", "string", …). */
const fieldType = (ot: ObjectType, key: string) => {
  const t = ot.source_schema.properties[key]?.type;
  return Array.isArray(t) ? t.find((x) => x !== "null") ?? "string" : t ?? "string";
};

/** Raw form strings → an object-typed fact's data: typed by the catalog, blanks
 * left out (an unset field is absent, as the pipeline stores it). */
function coerceByCatalog(ot: ObjectType, raw: Record<string, string>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (v.trim() === "") continue;
    const t = fieldType(ot, k);
    if (t === "boolean" && (v === "true" || v === "false")) out[k] = v === "true";
    else out[k] = (t === "number" || t === "integer") && !Number.isNaN(Number(v)) ? Number(v) : v;
  }
  return out;
}

const sortedJson = (o: Record<string, unknown>) =>
  JSON.stringify(Object.fromEntries(Object.entries(o).sort(([a], [b]) => a.localeCompare(b))));

function statusBadge(status: string): { variant: "secondary" | "destructive" | "outline"; className?: string } {
  if (status === "approved") return { variant: "secondary", className: "text-success" };
  if (status === "rejected") return { variant: "destructive" };
  if (status === "flagged") return { variant: "outline", className: "text-warning" };
  return { variant: "secondary" };
}

/** One fact rendered as an editable form card (labeled fields, not raw JSON).
 * Selecting the card highlights its provenance on the document. */
function FactCard({
  fact,
  objectType,
  active,
  saving,
  showNotLocated,
  onSelect,
  onSave,
  onApprove,
  onReject,
}: {
  fact: ExtractionRecord;
  objectType?: ObjectType; // the fact's catalog object type (#96); absent for legacy facts
  active: boolean;
  saving: boolean;
  showNotLocated: boolean;
  onSelect: () => void;
  onSave: (payload: Record<string, unknown>) => void;
  onApprove: () => void;
  onReject: () => void;
}) {
  // Edit as raw strings so partial input (e.g. "1." while typing "1.5") is
  // preserved; coerce back to the field types only for the dirty check and save.
  // An object-typed fact shows every catalog field, so a reviewer can fill one in.
  const [draft, setDraft] = useState<Record<string, string>>(() => {
    const keys = objectType ? Object.keys(objectType.source_schema.properties) : Object.keys(fact.payload);
    return Object.fromEntries(keys.map((k) => [k, fact.payload[k] == null ? "" : String(fact.payload[k])]));
  });
  const coerced = useMemo<Record<string, unknown>>(() => {
    if (objectType) return coerceByCatalog(objectType, draft);
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(draft)) {
      const orig = fact.payload[k];
      if (typeof orig === "number") out[k] = v.trim() === "" ? null : Number.isNaN(Number(v)) ? v : Number(v);
      else if (typeof orig === "boolean") out[k] = v === "true" ? true : v === "false" ? false : v;
      else if (orig === null) out[k] = v.trim() === "" ? null : v;
      else out[k] = v;
    }
    return out;
  }, [draft, fact.payload, objectType]);
  const dirty = objectType
    ? sortedJson(coerced) !== sortedJson(fact.payload)
    : JSON.stringify(coerced) !== JSON.stringify(fact.payload);
  // promop needs these to commit; the extraction doesn't require them (alignment §3.3).
  const missingForCommit = objectType?.commit_required.filter((k) => coerced[k] == null) ?? [];
  const sb = statusBadge(fact.status);

  const setField = (key: string, raw: string) => setDraft((d) => ({ ...d, [key]: raw }));

  return (
    <li
      onClick={onSelect}
      className={cn(
        "cursor-pointer rounded-md border p-2.5 transition-colors hover:border-warning/60",
        active && "border-warning ring-1 ring-warning/40",
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <Badge variant="secondary" title={fact.object_type || undefined}>
            {objectType?.label ?? (fact.domain || fact.extractor_key)}
          </Badge>
          <Badge variant={sb.variant} className={sb.className}>
            {fact.status}
          </Badge>
          {showNotLocated && <span className="text-[10px] text-muted-foreground">not located</span>}
        </div>
        <div className="flex gap-1" onClick={(e) => e.stopPropagation()}>
          <Button
            variant="ghost"
            size="icon"
            className={cn("size-7 text-success", fact.status === "approved" && "bg-success/15 ring-1 ring-success/40")}
            aria-label={fact.status === "approved" ? "Undo approve" : "Approve"}
            aria-pressed={fact.status === "approved"}
            onClick={onApprove}
          >
            <Check />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className={cn(
              "size-7 text-destructive",
              fact.status === "rejected" && "bg-destructive/15 ring-1 ring-destructive/40",
            )}
            aria-label={fact.status === "rejected" ? "Undo reject" : "Reject"}
            aria-pressed={fact.status === "rejected"}
            onClick={onReject}
          >
            <X />
          </Button>
        </div>
      </div>

      {/* No stopPropagation: clicking a field also selects the fact (shows its bboxes). */}
      <div className="mt-2 space-y-1">
        {Object.keys(draft).length === 0 && <p className="text-xs text-muted-foreground">No fields.</p>}
        {Object.entries(draft).map(([key, value]) => (
          <div key={key} className="grid grid-cols-[7.5rem_1fr] items-center gap-2">
            <Label
              htmlFor={`f${fact.id}-${key}`}
              title={objectType?.field_guide[key] ? `${key} — ${objectType.field_guide[key]}` : key}
              className="truncate text-[11px] font-normal text-muted-foreground"
            >
              {(objectType && FIELD_LABELS[key]) || key}
            </Label>
            <Input
              id={`f${fact.id}-${key}`}
              className="h-7 text-xs"
              value={value}
              onChange={(e) => setField(key, e.target.value)}
            />
          </div>
        ))}
        {objectType?.commit_hold ? (
          <p className="text-[11px] text-muted-foreground" title={objectType.commit_hold}>
            Not committable yet — staged in CDEW. {objectType.commit_hold}
          </p>
        ) : missingForCommit.length > 0 && (
          <p className="text-[11px] text-warning">
            Needed to commit to promop: <span className="font-mono">{missingForCommit.join(", ")}</span>
          </p>
        )}
        {dirty && (
          <Button variant="outline" size="sm" className="mt-1 h-7" disabled={saving} onClick={() => onSave(coerced)}>
            Save changes
          </Button>
        )}
      </div>
    </li>
  );
}

/** Phase 6 Review UI (design §6): the document (image with bbox overlays by
 * default, or parsed text) beside per-fact editable form cards; verify. */
export function ReviewPanel({ docId }: { docId: number }) {
  const doc = useDocument(docId);
  const text = useDocumentText(docId);
  const facts = useDocumentExtractions(docId);
  const actions = useReviewActions(docId);
  const name = doc.data?.original_filename || `Document #${docId}`;
  const verified = doc.data?.verified ?? false;

  const [active, setActive] = useState<ExtractionRecord | null>(null);
  // Facts the preview overlay found on the page (types without geometry).
  const [located, setLocated] = useState<(Located & { docId: number }) | null>(null);
  const onLocated = useCallback((l: Located | null) => setLocated(l && { ...l, docId }), [docId]);

  // Document view: the image with bbox overlays (default, #70) or the parsed text.
  const [docView, setDocView] = useState<"image" | "text">("image");
  const geometry = useGeometry(docId, docView === "image");
  const triggerGeom = useTriggerGeometry(docId);
  // Compute geometry on demand when the Document (image) view is shown and it
  // isn't ready/pending yet — including on first mount, since image is default.
  useEffect(() => {
    if (
      docView === "image" &&
      triggerGeom.isIdle &&
      geometry.data?.status !== "ready" &&
      geometry.data?.status !== "pending" &&
      geometry.data?.status !== "unavailable" // no engine applies — asking again won't change that
    ) {
      triggerGeom.mutate();
    }
  }, [docView, geometry.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const notLocated = (f: ExtractionRecord) =>
    docView === "image" &&
    (geometry.data?.status === "ready"
      ? !f.provenance.bbox
      : // Only a fact the overlay looked for — a just-added one is unknown, not missing.
        located?.docId === docId && located.tried.has(f.id) && !located.found.has(f.id));

  // Geometry populates each fact's bbox server-side; refetch the extractions once
  // it's ready so the overlay picks up the boxes without needing a manual edit.
  const qc = useQueryClient();
  const geomStatus = geometry.data?.status;
  useEffect(() => {
    if (geomStatus === "ready") {
      qc.invalidateQueries({ queryKey: ["documents", docId, "extractions"] });
    }
  }, [geomStatus, docId, qc]);

  // Facts are written at the end of the extraction run. If the panel is opened
  // mid-run, refetch when this doc's job finishes so they appear without a reload.
  const jobs = useJobs();
  const job = jobs.data?.find((j) => j.document === docId);
  const extracting = job ? isJobActive(job.status) : false;
  useEffect(() => {
    if (job && !isJobActive(job.status)) {
      qc.invalidateQueries({ queryKey: ["documents", docId, "extractions"] });
      qc.invalidateQueries({ queryKey: ["documents", docId, "detail"] }); // status, e.g. after Classify
    }
  }, [job?.status, docId, qc]); // eslint-disable-line react-hooks/exhaustive-deps

  // The object catalog (#94): labels on fact cards, and the add-a-fact form's types + fields.
  const catalog = useObjectTypes();
  const byKey = useMemo(() => Object.fromEntries((catalog.data ?? []).map((o) => [o.key, o])), [catalog.data]);

  const [addOpen, setAddOpen] = useState(false);
  const [adHocOpen, setAdHocOpen] = useState(false);
  const classify = useClassifyDocument();
  const [newSnippet, setNewSnippet] = useState("");
  const [newType, setNewType] = useState("measurement");
  const [newFields, setNewFields] = useState<Record<string, string>>({});
  const newObjectType = byKey[newType] as ObjectType | undefined;

  // Reset the form to the chosen object type's catalog fields whenever the dialog
  // opens or the type changes.
  useEffect(() => {
    if (addOpen && newObjectType) {
      setNewFields(Object.fromEntries(Object.keys(newObjectType.source_schema.properties).map((k) => [k, ""])));
    }
  }, [addOpen, newObjectType]);

  const openAdd = () => {
    const sel = window.getSelection()?.toString().trim();
    if (sel) setNewSnippet(sel); // pre-fill from any current document selection
    setAddOpen(true);
  };

  const content = text.data?.content ?? "";
  const toUnit = useMemo(() => codePointToUtf16(content), [content]);
  const highlighted = useMemo(() => {
    if (!active) return content;
    const s = toUnit(active.provenance.char_start);
    const e = toUnit(active.provenance.char_end);
    if (s < 0 || e <= s) return content; // no span in this text
    return [content.slice(0, s), content.slice(s, e), content.slice(e)];
  }, [content, active, toUnit]);

  const useSelection = () => {
    const sel = window.getSelection()?.toString().trim();
    if (sel) setNewSnippet(sel);
    else toast.info("Select text in the document first");
  };

  const addFact = () => {
    if (!newObjectType) return;
    const payload = coerceByCatalog(newObjectType, newFields);
    actions.addFact.mutate(
      { document: docId, object_type: newType, snippet: newSnippet, payload },
      {
        onSuccess: () => {
          setAddOpen(false);
          setNewSnippet("");
          toast.success("Fact added");
        },
        onError: (err) =>
          toast.error(
            (err as { response?: { data?: { detail?: string } } }).response?.data?.detail ??
              "Could not add fact (snippet must match the text)",
          ),
      },
    );
  };

  const onVerifyToggle = () => {
    if (verified) {
      actions.unverify.mutate(undefined, { onSuccess: () => toast.success("Verification undone") });
      return;
    }
    actions.verify.mutate(undefined, {
      onSuccess: () => toast.success("Document verified"),
      onError: (err) => {
        const status = (err as { response?: { status?: number } }).response?.status;
        toast.error(status === 409 ? "Resolve all staged/flagged facts first" : "Verify failed");
      },
    });
  };

  return (
    <Card className="lg:flex lg:min-h-0 lg:flex-1 lg:flex-col">
      <CardContent className="lg:flex lg:min-h-0 lg:flex-1 lg:flex-col">
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="truncate text-base font-semibold tracking-tight">
            Reviewing · <span className="font-normal text-muted-foreground">{name}</span>
          </h2>
          <Button
            size="sm"
            variant={verified ? "outline" : "default"}
            className={cn("shrink-0", verified && "border-success/50 text-success")}
            aria-pressed={verified}
            disabled={actions.verify.isPending || actions.unverify.isPending}
            onClick={onVerifyToggle}
          >
            <Check className="size-4" />
            {verified ? "Verified" : "Verify"}
          </Button>
        </div>
        {/* lg: minmax(0, 1fr), not 1fr — the document column must not grow to fit
            its content: the zoomed document is wider than the panel by design, and
            a growing column fed back into the width it is laid out at (#164). The
            zoom scrollers' contain: inline-size stops that loop on its own too,
            which covers the single-column layout below lg. */}
        <div className="grid grid-cols-1 gap-4 lg:min-h-0 lg:flex-1 lg:grid-cols-[360px_minmax(0,1fr)]">
          {/* left: facts as editable form cards + verify */}
          <div className="flex min-h-0 flex-col gap-3">
            <div className="flex shrink-0 items-center justify-between">
              <h3 className="text-sm font-semibold">Facts{facts.data ? ` (${facts.data.length})` : ""}</h3>
              <div className="flex gap-1.5">
                {doc.data?.status === "needs_classification" && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-8"
                    disabled={extracting || classify.isPending}
                    title="Classify this document and run the extractors it routes to"
                    onClick={() =>
                      classify.mutate(docId, {
                        onSuccess: () => toast.info("Classifying…"),
                        onError: (err) =>
                          toast.error(
                            (err as { response?: { data?: { detail?: string } } }).response?.data?.detail ??
                              "Could not classify",
                          ),
                      })
                    }
                  >
                    <Wand2 className="size-4" /> Classify
                  </Button>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8"
                  disabled={extracting}
                  title="Pick object types and extract this document"
                  onClick={() => setAdHocOpen(true)}
                >
                  <Sparkles className="size-4" /> Extract…
                </Button>
                <Button variant="outline" size="sm" className="h-8" onClick={openAdd}>
                  <Plus className="size-4" /> Add fact
                </Button>
              </div>
            </div>
            <ul className="min-h-0 flex-1 space-y-2 overflow-auto pr-1">
              {facts.data?.map((f) => (
                <FactCard
                  key={`${f.id}:${f.object_type && byKey[f.object_type] ? "typed" : "raw"}`}
                  fact={f}
                  objectType={f.object_type ? byKey[f.object_type] : undefined}
                  active={active?.id === f.id}
                  saving={actions.editFact.isPending}
                  showNotLocated={notLocated(f)}
                  onSelect={() => setActive(f)}
                  onSave={(payload) =>
                    actions.editFact.mutate({ id: f.id, payload }, { onSuccess: () => toast.success("Fact updated") })
                  }
                  onApprove={() => {
                    const undo = f.status === "approved";
                    actions.editFact.mutate(
                      { id: f.id, status: undo ? "staged" : "approved" },
                      { onSuccess: () => toast.success(undo ? "Approval undone" : "Approved") },
                    );
                  }}
                  onReject={() => {
                    const undo = f.status === "rejected";
                    actions.editFact.mutate(
                      { id: f.id, status: undo ? "staged" : "rejected" },
                      { onSuccess: () => toast.success(undo ? "Rejection undone" : "Rejected") },
                    );
                  }}
                />
              ))}
              {facts.data && facts.data.length === 0 && (
                <li className="flex items-center gap-1.5 text-xs text-muted-foreground">
                  {extracting && <Loader2 className="size-3 animate-spin" />}
                  {extracting ? "Extracting facts…" : "No facts."}
                </li>
              )}
            </ul>
          </div>

          {/* right: document — image with bbox overlays (default) or parsed text */}
          <div className="flex min-h-0 min-w-0 flex-col gap-2">
            <div className="flex shrink-0 items-center gap-1">
              <Button
                variant={docView === "image" ? "secondary" : "ghost"}
                size="sm"
                className="h-7"
                onClick={() => setDocView("image")}
              >
                <ImageIcon className="size-3.5" />
                Document
              </Button>
              <Button
                variant={docView === "text" ? "secondary" : "ghost"}
                size="sm"
                className="h-7"
                onClick={() => setDocView("text")}
              >
                <FileText className="size-3.5" />
                Text
              </Button>
            </div>

            {docView === "image" ? (
              <DocumentImageView
                docId={docId}
                mime={doc.data?.mime ?? ""}
                content={content}
                toUnit={toUnit}
                geometry={geometry.data}
                facts={facts.data ?? NO_FACTS}
                active={active}
                onPick={setActive}
                onLocated={onLocated}
              />
            ) : (
              <pre className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap rounded-md bg-muted p-3 text-xs leading-relaxed">
                {Array.isArray(highlighted) ? (
                  <>
                    {highlighted[0]}
                    <mark className="rounded bg-warning/40 px-0.5">{highlighted[1]}</mark>
                    {highlighted[2]}
                  </>
                ) : (
                  highlighted || "(no text)"
                )}
              </pre>
            )}
          </div>
        </div>

        <AdHocExtractDialog
          open={adHocOpen}
          onOpenChange={setAdHocOpen}
          catalog={catalog.data}
          running={actions.extractAdHoc.isPending}
          onRun={(types) => actions.extractAdHoc.mutateAsync(types)}
        />

        <Dialog open={addOpen} onOpenChange={setAddOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>Add a fact</DialogTitle>
              <DialogDescription>
                Manually add a fact grounded in a verbatim snippet from the document.
              </DialogDescription>
            </DialogHeader>

            <div className="space-y-3">
              <div className="grid grid-cols-[6rem_1fr] items-center gap-2">
                <Label>Object type</Label>
                <Select value={newType} onValueChange={(v) => setNewType(v ?? "measurement")}>
                  <SelectTrigger>
                    <SelectValue>{newObjectType?.label ?? newType}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {(catalog.data ?? []).map((o) => (
                      <SelectItem key={o.key} value={o.key}>
                        {o.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="grid grid-cols-[6rem_1fr] items-start gap-2">
                <Label className="pt-2">Snippet</Label>
                <div className="space-y-1.5">
                  <Input
                    value={newSnippet}
                    onChange={(e) => setNewSnippet(e.target.value)}
                    placeholder="exact text from the document"
                  />
                  <Button variant="outline" size="sm" onClick={useSelection}>
                    Use selection
                  </Button>
                </div>
              </div>

              <div className="space-y-1.5 border-t pt-3">
                {Object.entries(newFields).map(([key, value]) => (
                  <div key={key} className="grid grid-cols-[6rem_1fr] items-center gap-2">
                    <Label
                      htmlFor={`new-${key}`}
                      title={newObjectType?.field_guide[key]}
                      className="truncate text-xs font-normal text-muted-foreground"
                    >
                      {key}
                      {newObjectType?.source_schema.required.includes(key) && " *"}
                    </Label>
                    <Input
                      id={`new-${key}`}
                      className="h-8"
                      value={value}
                      onChange={(e) => setNewFields((s) => ({ ...s, [key]: e.target.value }))}
                    />
                  </div>
                ))}
              </div>
            </div>

            <DialogFooter>
              <Button variant="outline" onClick={() => setAddOpen(false)}>
                Cancel
              </Button>
              <Button onClick={addFact} disabled={actions.addFact.isPending || !newSnippet.trim()}>
                Add fact
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </CardContent>
    </Card>
  );
}
