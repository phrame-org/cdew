/** A fact's boxes on a page image, drawn as one band per line of text (the review
 * overlay, ReviewPanel.tsx). The backend sends a box per word plus pieces that
 * fill the gaps it means to bridge (documents/geometry/mapping.py `_rects`): a
 * row's gaps, but never a gap holding another word — a table cell's label and
 * value come apart, so the row's other cells between them stay unmarked. Boxes
 * further apart than GAP stay separate here too. On a scan or a phone photo the
 * line is tilted, so its band is a parallelogram whose top and bottom follow the
 * line's slope — not a level box that reaches into the next line.
 *
 * Coordinates are page-normalized (0..1), as the overlay's `0 0 1 1` viewBox. */

import polygonClipping, { type MultiPolygon, type Polygon } from "polygon-clipping";

/** [x0, y0, x1, y1], normalized. */
export type Rect = number[];
/** A band's corners, clockwise from top-left: [[x, y] × 4]. */
export type Band = [number, number][];

/** Boxes join a line when they reach its right edge so far (gaps up to this) and
 * overlap its last box vertically by half the smaller one's height. */
const GAP = 0.012;
/** A slope steeper than this (dy/dx) is not a tilt; the band is drawn level. */
const MAX_SLOPE = 0.1;
/** A slope is fitted only to a line of at least this many boxes spanning at least
 * this much of the page: over two short words, OCR's height jitter would read as
 * a tilt on a level page. */
const MIN_FIT_BOXES = 3;
const MIN_FIT_SPAN = 0.15;
/** A band taller than this many times its tallest box would cover other rows (a
 * tilt steeper than MAX_SLOPE, drawn level): its boxes are drawn on their own. */
const MAX_BAND_HEIGHT = 2;

const height = (r: Rect) => r[3] - r[1];
const overlapY = (a: Rect, b: Rect) => Math.min(a[3], b[3]) - Math.max(a[1], b[1]);

/** The boxes chained into lines. A box joins the line it reaches along x (up to
 * GAP past the line's right edge so far) and whose last box it overlaps
 * vertically — of several, the one it overlaps most — so a tilted line stays one
 * chain while the lines of a wrapped quote stay apart. */
export function lines(rects: Rect[]): Rect[][] {
  const out: { boxes: Rect[]; right: number }[] = [];
  for (const r of [...rects].sort((a, b) => a[0] - b[0])) {
    let best: { boxes: Rect[]; right: number } | undefined;
    let bestOverlap = -Infinity;
    for (const l of out) {
      const last = l.boxes[l.boxes.length - 1];
      const o = overlapY(last, r);
      if (r[0] <= l.right + GAP && o >= Math.min(height(last), height(r)) / 2 && o > bestOverlap) {
        best = l;
        bestOverlap = o;
      }
    }
    if (best) {
      best.boxes.push(r);
      best.right = Math.max(best.right, r[2]);
    } else {
      out.push({ boxes: [r], right: r[2] });
    }
  }
  return out.map((l) => l.boxes);
}

/** The line's slope: least squares through its boxes' centres, weighted by width
 * so a long word counts more than a sliver. 0 for a line too short to tell
 * (MIN_FIT_BOXES, MIN_FIT_SPAN) or a steep fit. */
export function slope(line: Rect[]): number {
  if (line.length < MIN_FIT_BOXES) return 0;
  const span = Math.max(...line.map((r) => r[2])) - Math.min(...line.map((r) => r[0]));
  if (span < MIN_FIT_SPAN) return 0;
  let w = 0, mx = 0, my = 0;
  for (const r of line) {
    const wi = Math.max(r[2] - r[0], 1e-6);
    w += wi;
    mx += wi * (r[0] + r[2]) / 2;
    my += wi * (r[1] + r[3]) / 2;
  }
  mx /= w;
  my /= w;
  let sxx = 0, sxy = 0;
  for (const r of line) {
    const wi = Math.max(r[2] - r[0], 1e-6);
    const dx = (r[0] + r[2]) / 2 - mx;
    sxx += wi * dx * dx;
    sxy += wi * dx * ((r[1] + r[3]) / 2 - my);
  }
  const s = sxx > 0 ? sxy / sxx : 0;
  return Math.abs(s) <= MAX_SLOPE ? s : 0;
}

/** One band per line: from the line's leftmost to its rightmost box, its top and
 * bottom following the slope, just tall enough to hold every box in it. A band
 * that would be more than MAX_BAND_HEIGHT times its tallest box is drawn as its
 * boxes instead. ``pad`` grows each band on every side (the selected fact's, so it
 * doesn't clip the text). */
export function bands(rects: Rect[], pad = 0): Band[] {
  return lines(rects).flatMap((line) => {
    const s = slope(line);
    // The band's top and bottom as lines y = c + s·x: the lowest top and the
    // highest bottom over every box corner.
    const top = Math.min(...line.flatMap((r) => [r[1] - s * r[0], r[1] - s * r[2]]));
    const bottom = Math.max(...line.flatMap((r) => [r[3] - s * r[0], r[3] - s * r[2]]));
    if (bottom - top > MAX_BAND_HEIGHT * Math.max(...line.map(height))) {
      return line.map((r) => band(r[0], r[2], r[1], r[3], 0, pad));
    }
    const x0 = Math.min(...line.map((r) => r[0]));
    const x1 = Math.max(...line.map((r) => r[2]));
    return [band(x0, x1, top, bottom, s, pad)];
  });
}

/** A fact's outline as SVG path data (#163): its shapes merged where they overlap
 * or touch — one closed outline per connected region, no inner edges — while
 * shapes apart stay apart. ``tilt``: the shapes are bands() along each line's
 * slope (a page image, normalized); else the rects themselves (the HTML preview,
 * in pixels, where lines are level).
 *
 * Which shapes join is decided without ``pad``, so selecting a fact (a larger
 * pad) grows its outline but never joins lines that are apart; each group is then
 * drawn padded. A shape is at least ``minSize`` across (a flat box stays visible
 * and clickable). Invalid boxes are skipped, and if the union fails (its known
 * floating-point edge cases) the shapes are drawn as they are — a bad box must
 * never take the review page down. */
export function outlinePath(rects: Rect[], pad = 0, tilt = true, minSize = tilt ? 0.001 : 1): string {
  const valid = rects.filter((r) => r.length >= 4 && r.slice(0, 4).every(Number.isFinite));
  const sized = valid.map(([x0, y0, x1, y1]) => [
    Math.min(x0, x1), Math.min(y0, y1),
    Math.max(x1, x0, Math.min(x0, x1) + minSize), Math.max(y1, y0, Math.min(y0, y1) + minSize),
  ]);
  const shapes = (p: number): Band[] =>
    tilt ? bands(sized, p) : sized.map((r) => band(r[0], r[2], r[1], r[3], 0, p));
  const plain = shapes(0);
  if (plain.length === 0) return "";
  try {
    const groups = polygonClipping.union(ring(plain[0]), ...plain.slice(1).map(ring));
    if (pad === 0) return toPath(groups);
    // Each shape's group: the region its centre lies in (holes respected); a
    // shape no region claims is a group of its own.
    const groupOf = plain.map((b) => {
      const [cx, cy] = [(b[0][0] + b[2][0]) / 2, (b[0][1] + b[2][1]) / 2];
      return groups.findIndex((polygon) => insidePolygon(cx, cy, polygon));
    });
    let extra = groups.length;
    const ids = groupOf.map((g) => (g >= 0 ? g : extra++));
    // Grow each group by pad — or less, where groups would otherwise reach each
    // other: their padded outlines must neither cross nor join.
    for (const p of [pad, pad / 2, pad / 4]) {
      const padded = shapes(p);
      const members = new Map<number, Polygon[]>();
      ids.forEach((g, i) => members.set(g, [...(members.get(g) ?? []), ring(padded[i])]));
      const grown = [...members.values()].map((m) => polygonClipping.union(m[0], ...m.slice(1)));
      const all = grown.flat();
      if (polygonClipping.union(all[0], ...all.slice(1)).length === all.length) return grown.map(toPath).join("");
    }
    return toPath(groups);
  } catch {
    return toPath(shapes(pad).map((b) => ring(b)));
  }
}

const ring = (b: Band): Polygon => [[...b, b[0]]];

function toPath(polygons: MultiPolygon): string {
  return polygons
    .flatMap((polygon) => polygon.map((r) => `M${r.map(([x, y]) => `${x},${y}`).join("L")}Z`))
    .join("");
}

/** Is (x, y) inside the polygon — its outer ring, and none of its holes? */
function insidePolygon(x: number, y: number, polygon: Polygon): boolean {
  return inside(x, y, polygon[0]) && !polygon.slice(1).some((hole) => inside(x, y, hole));
}

/** Is (x, y) inside the ring? (Even-odd ray casting.) */
function inside(x: number, y: number, r: [number, number][]): boolean {
  let hit = false;
  for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const [xi, yi] = r[i];
    const [xj, yj] = r[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) hit = !hit;
  }
  return hit;
}

function band(x0: number, x1: number, top: number, bottom: number, s: number, pad: number): Band {
  const [l, r, t, b] = [x0 - pad, x1 + pad, top - pad, bottom + pad];
  return [
    [l, t + s * l],
    [r, t + s * r],
    [r, b + s * r],
    [l, b + s * l],
  ];
}
