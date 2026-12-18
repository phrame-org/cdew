/** A fact's boxes on a page image, drawn as one band per line of text (the review
 * overlay, ReviewPanel.tsx). The backend sends a box per word plus pieces that
 * fill the gaps between them (documents/geometry/mapping.py); on a scan or a phone
 * photo the line is tilted, so its band is a parallelogram whose top and bottom
 * follow the line's slope — not a level box that reaches into the next line.
 *
 * Coordinates are page-normalized (0..1), as the overlay's `0 0 1 1` viewBox. */

/** [x0, y0, x1, y1], normalized. */
export type Rect = number[];
/** A band's corners, clockwise from top-left: [[x, y] × 4]. */
export type Band = [number, number][];

/** Boxes join a line when they touch along it (gaps up to this) and overlap the
 * line's last box vertically by half the smaller one's height. */
const GAP = 0.012;
/** A slope steeper than this (dy/dx) is not a tilt; the band is drawn level. */
const MAX_SLOPE = 0.1;

const height = (r: Rect) => r[3] - r[1];
const overlapY = (a: Rect, b: Rect) => Math.min(a[3], b[3]) - Math.max(a[1], b[1]);

/** The boxes chained into lines. A box joins the line whose last box (not the
 * whole line) it touches and overlaps, so a tilted line stays one chain while the
 * lines of a wrapped quote stay apart. */
export function lines(rects: Rect[]): Rect[][] {
  const out: Rect[][] = [];
  for (const r of [...rects].sort((a, b) => a[0] - b[0])) {
    const line = out.find((l) => {
      const last = l[l.length - 1];
      return r[0] <= last[2] + GAP && overlapY(last, r) >= Math.min(height(last), height(r)) / 2;
    });
    if (line) line.push(r);
    else out.push([r]);
  }
  return out;
}

/** The line's slope: least squares through its boxes' centres, weighted by width
 * so a long word counts more than a sliver. 0 for a single box or a steep fit. */
export function slope(line: Rect[]): number {
  if (line.length < 2) return 0;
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
 * bottom following the slope, just tall enough to hold every box in it. ``pad``
 * grows it on every side (the selected fact's band, so it doesn't clip the text). */
export function bands(rects: Rect[], pad = 0): Band[] {
  return lines(rects).map((line) => {
    const s = slope(line);
    const x0 = Math.min(...line.map((r) => r[0])) - pad;
    const x1 = Math.max(...line.map((r) => r[2])) + pad;
    // The band's top and bottom as lines y = c + s·x: the lowest top and the
    // highest bottom over every box corner.
    const top = Math.min(...line.flatMap((r) => [r[1] - s * r[0], r[1] - s * r[2]])) - pad;
    const bottom = Math.max(...line.flatMap((r) => [r[3] - s * r[0], r[3] - s * r[2]])) + pad;
    return [
      [x0, top + s * x0],
      [x1, top + s * x1],
      [x1, bottom + s * x1],
      [x0, bottom + s * x0],
    ];
  });
}
