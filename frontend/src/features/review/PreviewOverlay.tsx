import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTheme } from "next-themes";

import { Skeleton } from "@/components/ui/skeleton";
import { type ExtractionRecord, useDocumentPreview } from "@/features/documents/api";
import { OriginalDocument } from "@/features/documents/OriginalDocument";
import { cn } from "@/lib/utils";

import { type Box, indexPage, locateFact, textPrefix } from "./locate";

type Layout = { width: number; height: number; boxes: Map<number, Box[]> };

/** The document view for a type without page geometry (DOCX, XLSX, Markdown,
 * text): the backend's HTML preview with each fact boxed where its text is found
 * on the page (locate.ts). Click a box → select the fact.
 *
 * The frame is sized to its whole page so it never scrolls itself: this panel
 * scrolls, and the boxes drawn over the frame stay aligned with it. Reading the
 * page's layout needs `allow-same-origin`; scripts stay off (no `allow-scripts`,
 * and the page's own CSP), so nothing in the uploaded file ever runs. Mount with
 * `key={docId}`. */
export function PreviewOverlay({
  docId,
  mime,
  content,
  facts,
  active,
  onPick,
  onLocated,
}: {
  docId: number;
  mime: string;
  content: string; // the parsed text the facts' char spans point into
  facts: ExtractionRecord[];
  active: ExtractionRecord | null;
  onPick: (f: ExtractionRecord) => void;
  onLocated: (ids: Set<number>) => void;
}) {
  const preview = useDocumentPreview(docId);
  const { resolvedTheme } = useTheme();
  const scrollRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [loaded, setLoaded] = useState(false);
  const [layout, setLayout] = useState<Layout | null>(null);
  const prefix = useMemo(() => textPrefix(content), [content]);
  const onLocatedRef = useRef(onLocated);
  onLocatedRef.current = onLocated;

  const measure = useCallback(() => {
    const frame = frameRef.current;
    const panel = scrollRef.current;
    const doc = frame?.contentDocument;
    if (!frame || !panel || !doc?.body) return;
    doc.documentElement.style.overflow = "hidden"; // no scrollbars of its own while sized
    frame.style.width = `${panel.clientWidth}px`;
    frame.style.height = "1px";
    const width = Math.max(panel.clientWidth, doc.documentElement.scrollWidth); // a wide sheet
    frame.style.width = `${width}px`;
    const height = doc.documentElement.scrollHeight;
    frame.style.height = `${height}px`;
    const page = indexPage(doc);
    const boxes = new Map<number, Box[]>();
    for (const f of facts) {
      const b = locateFact(doc, page, content, prefix, f.provenance);
      if (b) boxes.set(f.id, b);
    }
    setLayout({ width, height, boxes });
    onLocatedRef.current(new Set(boxes.keys()));
  }, [facts, content, prefix]);

  useEffect(() => {
    if (loaded) measure();
  }, [loaded, measure]);

  // Re-measure when the panel's width changes (the page reflows).
  const measureRef = useRef(measure);
  measureRef.current = measure;
  useEffect(() => {
    const panel = scrollRef.current;
    if (!panel || !loaded) return;
    let width = panel.clientWidth;
    const ro = new ResizeObserver(() => {
      if (panel.clientWidth !== width) {
        width = panel.clientWidth;
        measureRef.current();
      }
    });
    ro.observe(panel);
    return () => ro.disconnect();
  }, [loaded]);

  // Scroll the selected fact's boxes into view.
  const activeBoxes = active ? layout?.boxes.get(active.id) : undefined;
  useEffect(() => {
    const panel = scrollRef.current;
    if (!panel || !activeBoxes?.length) return;
    const top = Math.min(...activeBoxes.map((b) => b[1]));
    const bottom = Math.max(...activeBoxes.map((b) => b[1] + b[3]));
    const left = Math.min(...activeBoxes.map((b) => b[0]));
    const right = Math.max(...activeBoxes.map((b) => b[0] + b[2]));
    const inViewX = left >= panel.scrollLeft && right <= panel.scrollLeft + panel.clientWidth;
    panel.scrollTo({
      top: bottom - top > panel.clientHeight ? top - 24 : (top + bottom) / 2 - panel.clientHeight / 2,
      left: inViewX ? panel.scrollLeft : left - 24,
      behavior: "smooth",
    });
  }, [active?.id, activeBoxes]);

  if (preview.isError) return <OriginalDocument docId={docId} mime={mime} className="min-h-[60vh] flex-1" />;
  if (!preview.data) return <Skeleton className="min-h-[60vh] w-full flex-1" />;
  return (
    <div ref={scrollRef} className="min-h-[60vh] flex-1 overflow-auto rounded-md border bg-background">
      <div className="relative" style={layout ? { width: layout.width, height: layout.height } : undefined}>
        <iframe
          ref={frameRef}
          sandbox="allow-same-origin"
          referrerPolicy="no-referrer"
          srcDoc={preview.data.html}
          title="Original document"
          onLoad={() => setLoaded(true)}
          // The page's `color-scheme: light dark` follows the frame's scheme.
          style={{
            colorScheme: resolvedTheme === "dark" ? "dark" : "light",
            width: layout?.width ?? "100%",
            height: layout?.height ?? "60vh",
          }}
          className="block border-0"
        />
        {layout &&
          facts.flatMap((f) => {
            const isActive = active?.id === f.id;
            const pad = isActive ? 3 : 1; // the selected box grows a little so it doesn't clip the text
            return (layout.boxes.get(f.id) ?? []).map((b, i) => (
              <div
                key={`${f.id}-${i}`}
                onClick={() => onPick(f)}
                style={{ left: b[0] - pad, top: b[1] - pad, width: b[2] + pad * 2, height: b[3] + pad * 2 }}
                className={cn(
                  "absolute cursor-pointer rounded-sm transition-colors",
                  isActive
                    ? "border-2 border-warning"
                    : "border border-transparent hover:border-primary/50 hover:bg-primary/10",
                )}
              />
            ));
          })}
      </div>
    </div>
  );
}
