import { Maximize2, MoveHorizontal, ZoomIn, ZoomOut } from "lucide-react";
import type { RefObject } from "react";

import { Button } from "@/components/ui/button";

import { clampZoom, keepPoint, MAX_ZOOM, MIN_ZOOM, ZOOM_STEP } from "./zoom";

/** The Document view's zoom buttons (#164): out, the level, in, fit width, and fit
 * page where a page has a height to fit (scan/photo pages). − / + and fit width
 * keep the viewport's centre where it is. ``fitWidth`` is the zoom at which the
 * content is as wide as the panel — 1 for pages laid out at its width, less for
 * a sheet wider than the panel (it may go below MIN_ZOOM). ``onFitPage`` does its
 * own placing (the page in view, at the top). */
export function ZoomControls({
  zoom,
  setZoom,
  scroller,
  fitWidth = 1,
  onFitPage,
}: {
  zoom: number;
  setZoom: (z: number, floor?: number) => void;
  scroller: RefObject<HTMLElement | null>;
  fitWidth?: number;
  onFitPage?: () => void;
}) {
  const centred = (to: number, floor?: number) => {
    const el = scroller.current;
    const from = zoom;
    setZoom(to, floor);
    const next = floor !== undefined && to < MIN_ZOOM ? Math.max(floor, to) : clampZoom(to);
    // Once React has laid out the new size, keep the centre where it was.
    if (el) requestAnimationFrame(() => keepPoint(el, from, next, el.clientWidth / 2, el.clientHeight / 2));
  };
  return (
    <div className="flex items-center gap-0.5" role="group" aria-label="Zoom">
      <Button variant="ghost" size="icon" className="size-7" aria-label="Zoom out" title="Zoom out (Ctrl/⌘ + scroll)"
        disabled={zoom <= Math.min(MIN_ZOOM, fitWidth)}
        onClick={() => centred(zoom / ZOOM_STEP, Math.min(MIN_ZOOM, fitWidth))}>
        <ZoomOut className="size-4" />
      </Button>
      <span className="w-11 text-center text-xs tabular-nums text-muted-foreground" aria-live="polite">
        {Math.round(zoom * 100)}%
      </span>
      <Button variant="ghost" size="icon" className="size-7" aria-label="Zoom in" title="Zoom in (Ctrl/⌘ + scroll)"
        disabled={zoom >= MAX_ZOOM} onClick={() => centred(zoom * ZOOM_STEP)}>
        <ZoomIn className="size-4" />
      </Button>
      <Button variant="ghost" size="icon" className="size-7" aria-label="Fit width" title="Fit width"
        onClick={() => centred(fitWidth, fitWidth)}>
        <MoveHorizontal className="size-4" />
      </Button>
      {onFitPage && (
        <Button variant="ghost" size="icon" className="size-7" aria-label="Fit page" title="Fit page"
          onClick={onFitPage}>
          <Maximize2 className="size-4" />
        </Button>
      )}
    </div>
  );
}
