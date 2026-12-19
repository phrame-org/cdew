/** Zoom for the review page's Document view (#164): the scan/photo pages and the
 * HTML preview both scale with it, their fact boxes with them. Buttons
 * (ZoomControls), Ctrl/⌘ + wheel and trackpad pinch (which browsers send as a
 * Ctrl + wheel) zoom; the wheel zooms around the pointer. The level is
 * remembered per document for the session, so moving between facts or views
 * doesn't reset it. */
import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 4;
export const ZOOM_STEP = 1.25; // one button press
const WHEEL_STEP = 0.0025; // per wheel delta pixel

const remembered = new Map<number, number>(); // docId → zoom, for the session

export const clampZoom = (z: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z));

/** The document's zoom (1 = fit width) and its setter. */
export function useZoom(docId: number) {
  const [zoom, setZoomState] = useState(() => remembered.get(docId) ?? 1);
  useEffect(() => setZoomState(remembered.get(docId) ?? 1), [docId]);
  const setZoom = useCallback(
    (z: number) => {
      const next = clampZoom(z);
      remembered.set(docId, next);
      setZoomState(next);
    },
    [docId],
  );
  return { zoom, setZoom };
}

/** Keep the content point under ``(px, py)`` (relative to the scroller's
 * viewport) in place when the zoom goes from ``from`` to ``to``. Call once the
 * new size is laid out. */
export function keepPoint(scroller: HTMLElement, from: number, to: number, px: number, py: number) {
  const ratio = to / from;
  scroller.scrollLeft = (scroller.scrollLeft + px) * ratio - px;
  scroller.scrollTop = (scroller.scrollTop + py) * ratio - py;
}

/** Ctrl/⌘ + wheel (and pinch) on ``target`` zooms around the pointer. ``toViewport``
 * maps the event to the scroller's viewport: by default its client position
 * relative to the scroller; the preview passes its own, since a wheel over its
 * frame reaches the frame's document. The listener isn't passive, so it can stop
 * the browser zooming the whole page. */
export function useWheelZoom(
  target: EventTarget | null | undefined,
  scroller: RefObject<HTMLElement | null>,
  zoom: number,
  setZoom: (z: number) => void,
  toViewport?: (e: WheelEvent) => [number, number],
) {
  const state = useRef({ zoom, setZoom, toViewport });
  state.current = { zoom, setZoom, toViewport };
  const pending = useRef<{ from: number; to: number; px: number; py: number } | null>(null);

  useEffect(() => {
    if (!target) return;
    const onWheel = (event: Event) => {
      const e = event as WheelEvent;
      const el = scroller.current;
      if (!(e.ctrlKey || e.metaKey) || !el) return;
      e.preventDefault();
      const { zoom: from, setZoom: set, toViewport: map } = state.current;
      const to = clampZoom(from * Math.exp(-e.deltaY * WHEEL_STEP));
      if (to === from) return;
      const r = el.getBoundingClientRect();
      const [px, py] = map ? map(e) : [e.clientX - r.left, e.clientY - r.top];
      pending.current = { from, to, px, py };
      set(to);
    };
    target.addEventListener("wheel", onWheel, { passive: false });
    return () => target.removeEventListener("wheel", onWheel);
  }, [target, scroller]);

  // Once the zoomed size is laid out, keep the point under the pointer in place.
  useEffect(() => {
    const p = pending.current;
    if (!p || !scroller.current || p.to !== zoom) return;
    pending.current = null;
    keepPoint(scroller.current, p.from, p.to, p.px, p.py);
  }, [zoom, scroller]);
}
