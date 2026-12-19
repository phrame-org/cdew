import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTheme } from "next-themes";

import { Skeleton } from "@/components/ui/skeleton";
import { type ExtractionRecord, useDocumentPreview } from "@/features/documents/api";
import { OriginalDocument } from "@/features/documents/OriginalDocument";
import { cn } from "@/lib/utils";

import { outlinePath } from "./bands";
import { type Box, boxesFor, findFact, type Hit, indexPage, type PageIndex, textPrefix } from "./locate";
import { useScroller, useWheelZoom, useZoom } from "./zoom";
import { ZoomControls } from "./ZoomControls";

/** Which facts the overlay looked for, and which it found on the page. */
export type Located = { tried: Set<number>; found: Set<number> };

type Loaded = { doc: Document; index: PageIndex | null };
type Layout = { width: number; height: number; boxes: Map<number, Box[]> };

/** The document view for a type without page geometry (DOCX, XLSX, Markdown,
 * text): the backend's HTML preview with each fact boxed where its text is found
 * on the page (locate.ts). Click a box → select the fact.
 *
 * The frame is sized to its whole page so it never scrolls itself: this panel
 * scrolls, and the boxes drawn over the frame stay aligned with it. Reading the
 * page's layout needs `allow-same-origin`, which makes the page same-origin with
 * the app — so it must never also get `allow-scripts`: scripts stay off by the
 * sandbox and by the page's own CSP, and nothing in the uploaded file runs.
 * Mount with `key={docId}`. */
export function PreviewOverlay({
  docId,
  mime,
  content,
  toUnit,
  facts,
  active,
  onPick,
  onLocated,
}: {
  docId: number;
  mime: string;
  content: string; // the parsed text the facts' char spans point into
  toUnit: (offset: number) => number; // content's code-point offset → UTF-16 index (lib/offsets.ts)
  facts: ExtractionRecord[];
  active: ExtractionRecord | null;
  onPick: (f: ExtractionRecord) => void;
  onLocated: (located: Located | null) => void; // null: no answer (not shown, too large)
}) {
  const preview = useDocumentPreview(docId);
  const { resolvedTheme } = useTheme();
  const { ref: scrollRef, el: scroller, setRef: setScrollRef } = useScroller();
  const frameRef = useRef<HTMLIFrameElement>(null);
  // Zoom (#164): the frame and its boxes are scaled together; the page keeps the
  // layout it has at the panel's width, so zooming doesn't reflow it.
  const { zoom, setZoom } = useZoom(docId);
  // Set on every frame load (a new object each time), so a reloaded or remounted
  // frame is re-indexed and re-measured.
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [layout, setLayout] = useState<Layout | null>(null);
  const prefix = useMemo(() => textPrefix(content), [content]);
  const onLocatedRef = useRef(onLocated);
  onLocatedRef.current = onLocated;

  const onLoad = () => {
    const doc = frameRef.current?.contentDocument;
    if (!doc?.body) return;
    doc.documentElement.style.overflow = "hidden"; // no scrollbars of its own while sized
    setLoaded({ doc, index: indexPage(doc) });
  };

  // Where each fact's text is — layout-independent, so a resize doesn't redo it.
  const hits = useMemo(() => {
    const out = new Map<number, Hit>();
    if (!loaded?.index) return out;
    for (const f of facts) {
      const { char_start, char_end, snippet } = f.provenance;
      const span = { char_start: toUnit(char_start), char_end: toUnit(char_end), snippet };
      const hit = findFact(loaded.index, content, prefix, span);
      if (hit) out.set(f.id, hit);
    }
    return out;
  }, [loaded, facts, content, prefix, toUnit]);

  useEffect(() => {
    if (!loaded) return;
    onLocatedRef.current(
      loaded.index ? { tried: new Set(facts.map((f) => f.id)), found: new Set(hits.keys()) } : null,
    );
  }, [loaded, hits, facts]);
  useEffect(() => () => onLocatedRef.current(null), []); // unmounted: no answer
  useEffect(() => {
    if (preview.isError) onLocatedRef.current(null); // fell back to the plain original
  }, [preview.isError]);

  const measure = useCallback(() => {
    const frame = frameRef.current;
    const panel = scrollRef.current;
    if (!frame || !panel || !loaded || frame.contentDocument !== loaded.doc) return;
    const root = loaded.doc.documentElement;
    frame.style.width = `${panel.clientWidth}px`;
    frame.style.height = "1px";
    const width = Math.max(panel.clientWidth, root.scrollWidth); // a wide sheet
    frame.style.width = `${width}px`;
    const height = root.scrollHeight;
    frame.style.height = `${height}px`;
    const boxes = new Map<number, Box[]>();
    if (loaded.index) for (const [id, hit] of hits) boxes.set(id, boxesFor(loaded.doc, loaded.index, hit));
    setLayout({ width, height, boxes });
  }, [loaded, hits, scrollRef]);

  useEffect(() => measure(), [measure]);

  // Re-measure when the panel's width changes (the page reflows) — debounced, so
  // dragging a splitter doesn't re-measure on every frame.
  const measureRef = useRef(measure);
  measureRef.current = measure;
  useEffect(() => {
    const panel = scrollRef.current;
    if (!panel || !loaded) return;
    let width = panel.clientWidth;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ro = new ResizeObserver(() => {
      if (panel.clientWidth === width) return;
      width = panel.clientWidth;
      clearTimeout(timer);
      timer = setTimeout(() => measureRef.current(), 150);
    });
    ro.observe(panel);
    return () => {
      clearTimeout(timer);
      ro.disconnect();
    };
  }, [loaded, scrollRef]);

  // Ctrl/⌘ + wheel zooms over the panel and over the page itself — a wheel over the
  // frame reaches the frame's own document (same-origin), in page pixels.
  useWheelZoom(scroller, scrollRef, zoom, setZoom);
  useWheelZoom(loaded?.doc, scrollRef, zoom, setZoom, (x, y) => {
    const frame = frameRef.current!.getBoundingClientRect();
    const panel = scrollRef.current!.getBoundingClientRect();
    return [frame.left + x * zoom - panel.left, frame.top + y * zoom - panel.top];
  });

  const activeBoxes = active ? layout?.boxes.get(active.id) : undefined;

  // Each fact's outline (#163), worked out once per layout, not on every
  // selection; only the selected fact's (a larger pad) is redrawn.
  const outlines = useMemo(
    () =>
      new Map([...(layout?.boxes ?? new Map<number, Box[]>())].map(([id, b]) => [id, outlinePath(toRects(b), 1, false)])),
    [layout],
  );
  // The page is drawn at `zoom`, so the selected outline's 3px pad is 3 / zoom here.
  const activeOutline = useMemo(
    () => (activeBoxes ? outlinePath(toRects(activeBoxes), 3 / zoom, false) : ""),
    [activeBoxes, zoom],
  );

  // Scroll to a fact when it's selected (or once its boxes first appear) — not
  // on every re-measure, so a resize or a refetch never pulls the panel back.
  const scrolledFor = useRef<number | null>(null);
  useEffect(() => {
    const panel = scrollRef.current;
    if (!active || !panel || !activeBoxes?.length || scrolledFor.current === active.id) return;
    scrolledFor.current = active.id;
    // Boxes are in page pixels; the page is drawn at `zoom`.
    const top = Math.min(...activeBoxes.map((b) => b[1])) * zoom;
    const bottom = Math.max(...activeBoxes.map((b) => b[1] + b[3])) * zoom;
    const left = Math.min(...activeBoxes.map((b) => b[0])) * zoom;
    const right = Math.max(...activeBoxes.map((b) => b[0] + b[2])) * zoom;
    const inViewX = left >= panel.scrollLeft && right <= panel.scrollLeft + panel.clientWidth;
    panel.scrollTo({
      top: bottom - top > panel.clientHeight ? top - 24 : (top + bottom) / 2 - panel.clientHeight / 2,
      left: inViewX ? panel.scrollLeft : left - 24,
      behavior: "smooth",
    });
  }, [active, activeBoxes, zoom, scrollRef]);
  useEffect(() => {
    if (active?.id !== scrolledFor.current) scrolledFor.current = null;
  }, [active?.id]);

  if (preview.isError) return <OriginalDocument docId={docId} mime={mime} className="min-h-[60vh] flex-1" />;
  if (!preview.data) return <Skeleton className="min-h-[60vh] w-full flex-1" />;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-1.5">
      {loaded && !loaded.index && (
        <p className="text-[11px] text-muted-foreground">
          This document is too large to box facts on — use the Text view to see where a fact came from.
        </p>
      )}
      <div className="flex justify-end">
        <ZoomControls
          zoom={zoom}
          setZoom={setZoom}
          scroller={scrollRef}
          // A sheet wider than the panel fits at less than 100% — below the usual
          // minimum, if it must.
          fitWidth={layout && scroller ? Math.min(1, scroller.clientWidth / layout.width) : 1}
        />
      </div>
      {/* The panel's width never depends on what's inside, which the page's layout
          width is measured from:
          - contain: inline-size — the zoomed page is wider than the panel and must
            not widen it (or the layout around it): that fed back into the page's
            width and grew without end (#168);
          - a stable gutter — a scrollbar appearing as the zoom grows mustn't change
            it either (it would re-flow the page, and could toggle forever). */}
      <div
        ref={setScrollRef}
        className="min-h-[60vh] min-w-0 flex-1 overflow-auto rounded-md border bg-background [contain:inline-size] [scrollbar-gutter:stable]"
      >
        {/* The page's zoomed size, for the panel to scroll over… */}
        <div style={layout ? { width: layout.width * zoom, height: layout.height * zoom } : undefined}>
          {/* …and the page itself, drawn at `zoom`: the frame and its boxes together. */}
          <div
            className="relative"
            style={
              layout
                ? { width: layout.width, height: layout.height, transform: `scale(${zoom})`, transformOrigin: "0 0" }
                : undefined
            }
          >
            <iframe
              ref={frameRef}
              sandbox="allow-same-origin" // never with allow-scripts — see above
              referrerPolicy="no-referrer"
              srcDoc={preview.data.html}
              title="Original document"
              onLoad={onLoad}
              // The page's `color-scheme: light dark` follows the frame's scheme.
              style={{
                colorScheme: resolvedTheme === "dark" ? "dark" : "light",
                width: layout?.width ?? "100%",
                height: layout?.height ?? "60vh",
              }}
              className="block border-0"
            />
            {layout && (
              // One outline per connected region of a fact's boxes (#163): boxes that
              // overlap or touch merge, with no inner edges (bands.ts outlinePath).
              <svg
                width={layout.width}
                height={layout.height}
                className="pointer-events-none absolute inset-0 overflow-visible" // an outline may pass the page's edge
                aria-hidden="true"
              >
                {facts.map((f) => {
                  const isActive = active?.id === f.id;
                  const d = isActive ? activeOutline : outlines.get(f.id); // the selected one a little larger
                  return d ? (
                    <path
                      key={f.id}
                      d={d}
                      fillRule="nonzero" // overlapping fallback shapes stay filled; union holes wind the other way
                      strokeLinejoin="round"
                      // The page is scaled by a CSS transform, which non-scaling-stroke
                      // doesn't undo: divide, so the outline is 1–2px on screen.
                      strokeWidth={(isActive ? 2 : 1) / zoom}
                      onClick={() => onPick(f)}
                      className={cn(
                        "pointer-events-auto cursor-pointer transition-colors",
                        isActive
                          ? "fill-transparent stroke-warning"
                          : "fill-transparent stroke-transparent hover:fill-primary/10 hover:stroke-primary/50",
                      )}
                    />
                  ) : null;
                })}
              </svg>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

const toRects = (boxes: Box[]) => boxes.map(([x, y, w, h]) => [x, y, x + w, y + h]);
