/** Zoom for the review page's Document view (#164): the scan/photo pages and the
 * HTML preview both scale with it, their fact outlines with them. Buttons
 * (ZoomControls), Ctrl/⌘ + wheel and trackpad pinch zoom — Chrome and Firefox
 * send a pinch as a Ctrl + wheel, Safari as gesture events; both are handled —
 * around the pointer. The level is remembered per document for the session, so
 * moving between facts or views doesn't reset it.
 *
 * Each view draws its content with one CSS `transform: scale(zoom)` from the
 * top-left inside a sizer of the zoomed size, so everything — gaps and borders
 * too — scales linearly and keeping a point still is exact (keepPoint). */
import { type RefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 4;
export const ZOOM_STEP = 1.25; // one button press
const WHEEL_STEP = 0.0025; // per wheel delta pixel
const LINE_PX = 16; // a wheel "line" (Firefox's mouse wheel reports lines)

const remembered = new Map<number, number>(); // docId → zoom, for the session

export const clampZoom = (z: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z));

/** The document's zoom (1 = the content's natural width) and its setter. Mount
 * the view with `key={docId}` so a new document starts at its own zoom. A fit
 * action passes its own level as ``floor``: a sheet three times the panel's
 * width fits at 33%, below MIN_ZOOM. */
export function useZoom(docId: number) {
  const [zoom, setZoomState] = useState(() => remembered.get(docId) ?? 1);
  const setZoom = useCallback(
    (z: number, floor = MIN_ZOOM) => {
      const next = Math.min(MAX_ZOOM, Math.max(Math.min(MIN_ZOOM, floor), z));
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

/** A wheel delta in pixels, whatever unit the browser reports it in. */
function wheelPixels(e: WheelEvent, scroller: HTMLElement): number {
  if (e.deltaMode === WheelEvent.DOM_DELTA_LINE) return e.deltaY * LINE_PX;
  if (e.deltaMode === WheelEvent.DOM_DELTA_PAGE) return e.deltaY * scroller.clientHeight;
  return e.deltaY;
}

/** Safari's pinch: a gesture event with a cumulative scale. */
type GestureEvent = Event & { scale: number; clientX: number; clientY: number };

/** Ctrl/⌘ + wheel and pinch on ``target`` zoom around the pointer. ``toViewport``
 * maps an event's client position to the scroller's viewport: by default
 * relative to the scroller; the preview passes its own, since an event over its
 * frame reaches the frame's document. The listeners aren't passive, so they can
 * stop the browser zooming the whole page. */
export function useWheelZoom(
  target: EventTarget | null | undefined,
  scroller: RefObject<HTMLElement | null>,
  zoom: number,
  setZoom: (z: number) => void,
  toViewport?: (x: number, y: number) => [number, number],
) {
  const state = useRef({ zoom, setZoom, toViewport });
  state.current = { zoom, setZoom, toViewport };
  // The step(s) not yet laid out: the first `from` and the latest point, so a
  // burst of events (a pinch) between renders still keeps the point still.
  const pending = useRef<{ from: number; to: number; px: number; py: number } | null>(null);
  const gestureFrom = useRef(1);

  useEffect(() => {
    const el = target;
    if (!el) return;
    const zoomTo = (to: number, clientX: number, clientY: number) => {
      const sc = scroller.current;
      const { zoom: from, setZoom: set, toViewport: map } = state.current;
      const next = clampZoom(to);
      if (!sc || next === from) return;
      const r = sc.getBoundingClientRect();
      const [px, py] = map ? map(clientX, clientY) : [clientX - r.left, clientY - r.top];
      pending.current = { from: pending.current?.from ?? from, to: next, px, py };
      state.current.zoom = next; // the next event in the same frame builds on this one
      set(next);
    };
    const onWheel = (event: Event) => {
      const e = event as WheelEvent;
      if (!(e.ctrlKey || e.metaKey) || !scroller.current) return;
      e.preventDefault();
      zoomTo(state.current.zoom * Math.exp(-wheelPixels(e, scroller.current) * WHEEL_STEP), e.clientX, e.clientY);
    };
    const onGestureStart = (event: Event) => {
      event.preventDefault();
      gestureFrom.current = state.current.zoom;
    };
    const onGestureChange = (event: Event) => {
      const e = event as GestureEvent;
      e.preventDefault();
      zoomTo(gestureFrom.current * e.scale, e.clientX, e.clientY);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    el.addEventListener("gesturestart", onGestureStart, { passive: false });
    el.addEventListener("gesturechange", onGestureChange, { passive: false });
    return () => {
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("gesturestart", onGestureStart);
      el.removeEventListener("gesturechange", onGestureChange);
    };
  }, [target, scroller]);

  // Once the zoomed size is laid out — before it's painted — keep the point under
  // the pointer in place.
  useLayoutEffect(() => {
    const p = pending.current;
    if (!p || !scroller.current || p.to !== zoom) return;
    pending.current = null;
    keepPoint(scroller.current, p.from, p.to, p.px, p.py);
  }, [zoom, scroller]);
}

/** A scroller ref that is also state (for the wheel listener), set by a stable
 * callback ref — so it doesn't re-fire, and re-render, on every commit. */
export function useScroller() {
  const ref = useRef<HTMLDivElement | null>(null);
  const [el, setEl] = useState<HTMLDivElement | null>(null);
  const setRef = useCallback((node: HTMLDivElement | null) => {
    ref.current = node;
    setEl(node);
  }, []);
  return { ref, el, setRef };
}

/** An element's inner (client) width, kept up to date — the width a view's
 * content has at zoom 1 (fit width). */
export function useClientWidth(ref: RefObject<HTMLElement | null>, el: HTMLElement | null) {
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const update = () => setWidth(node.clientWidth);
    update();
    const ro = new ResizeObserver(update);
    ro.observe(node);
    return () => ro.disconnect();
  }, [ref, el]);
  return width;
}

/** The natural (unzoomed) size of an element, kept up to date — a view's sizer
 * is that size times the zoom. */
export function useNaturalSize(ref: RefObject<HTMLElement | null>) {
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => setSize({ width: el.offsetWidth, height: el.offsetHeight });
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);
  return size;
}
