/** Locate facts in a rendered preview page (DOCX, XLSX, Markdown, text — backend
 * documents/preview.py), so the review panel can box them as it does a PDF's.
 *
 * A fact's char span points into the parsed text (markitdown), whose markup differs
 * from the page's (`|` table pipes, `**`, escapes, line breaks), so both sides
 * compare as lower-cased letters and digits only. A quote found more than once
 * resolves to the occurrence at the most similar relative position in the document. */

const WORD = /[\p{L}\p{N}]/u;

/** Each kept character's position in the page: text node + UTF-16 offsets. */
interface PageIndex {
  norm: string;
  node: Text[];
  start: number[];
  end: number[];
}

/** One box in page (document) pixels: x, y, width, height. */
export type Box = [number, number, number, number];

export function indexPage(doc: Document): PageIndex {
  const out: PageIndex = { norm: "", node: [], start: [], end: [] };
  const parts: string[] = [];
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) =>
      n.parentElement?.closest("style, script, head") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
  });
  for (let n = walker.nextNode() as Text | null; n; n = walker.nextNode() as Text | null) {
    let offset = 0;
    for (const ch of n.data) {
      if (WORD.test(ch)) {
        for (const unit of ch.toLowerCase()) {
          parts.push(unit);
          out.node.push(n);
          out.start.push(offset);
          out.end.push(offset + ch.length);
        }
      }
      offset += ch.length;
    }
  }
  out.norm = parts.join("");
  return out;
}

function normalize(s: string): string {
  let out = "";
  for (const ch of s) if (WORD.test(ch)) out += ch.toLowerCase();
  return out;
}

/** The parsed text's kept-character count before each offset, for a fact's
 * relative position. */
export function textPrefix(content: string): Int32Array {
  const prefix = new Int32Array(content.length + 1);
  let count = 0;
  let i = 0;
  for (const ch of content) {
    if (WORD.test(ch)) count += ch.toLowerCase().length;
    for (let k = 0; k < ch.length; k++) prefix[++i] = count;
  }
  return prefix;
}

const MAX_HITS = 2000;

/** Where `quote` sits in the page — the occurrence nearest `relPos` (0..1) — as
 * [first, last+1) indexes into the page index, or null when it isn't there. */
function find(page: PageIndex, quote: string, relPos: number): [number, number] | null {
  if (!quote) return null;
  let best = -1;
  let bestDist = Infinity;
  const total = Math.max(1, page.norm.length - quote.length);
  for (let i = page.norm.indexOf(quote), hits = 0; i !== -1 && hits < MAX_HITS; i = page.norm.indexOf(quote, i + 1), hits++) {
    const dist = Math.abs(i / total - relPos);
    if (dist < bestDist) {
      best = i;
      bestDist = dist;
    }
  }
  return best === -1 ? null : [best, best + quote.length];
}

/** The quote less up to three words at its ends — words the page doesn't have,
 * such as the `NaN` markitdown writes for an empty spreadsheet cell. Keeps at
 * least half the words (and two), so a short fragment can't land just anywhere. */
function findTrimmed(page: PageIndex, quote: string, relPos: number): [number, number] | null {
  const words = quote.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const keepMin = Math.max(2, Math.ceil(words.length / 2), words.length - 3);
  for (let keep = words.length - 1; keep >= keepMin; keep--) {
    for (let from = 0; from + keep <= words.length; from++) {
      const hit = find(page, normalize(words.slice(from, from + keep).join("")), relPos);
      if (hit) return hit;
    }
  }
  return null;
}

/** The fact's boxes on the page, in document pixels (merged per line), or null
 * when its text can't be found there. */
export function locateFact(
  doc: Document,
  page: PageIndex,
  content: string,
  prefix: Int32Array,
  provenance: { char_start: number; char_end: number; snippet: string },
): Box[] | null {
  const { char_start: s, char_end: e, snippet } = provenance;
  const spanOk = s >= 0 && e > s && e <= content.length;
  const relPos = spanOk && prefix[content.length] ? prefix[s] / prefix[content.length] : 0.5;
  const quotes = [spanOk ? content.slice(s, e) : "", snippet ?? ""];
  let hit: [number, number] | null = null;
  for (const q of quotes) hit ??= find(page, normalize(q), relPos);
  for (const q of quotes) hit ??= findTrimmed(page, q, relPos);
  if (!hit) return null;

  // One range per text node, so only text is boxed — a range over several nodes
  // would also return the border box of every element it fully covers (a cell).
  const win = doc.defaultView;
  const dx = win?.scrollX ?? 0;
  const dy = win?.scrollY ?? 0;
  const boxes: Box[] = [];
  for (let i = hit[0]; i < hit[1]; ) {
    let j = i;
    while (j + 1 < hit[1] && page.node[j + 1] === page.node[i]) j++;
    const range = doc.createRange();
    range.setStart(page.node[i], page.start[i]);
    range.setEnd(page.node[i], page.end[j]);
    for (const r of Array.from(range.getClientRects())) {
      if (r.width >= 1 && r.height >= 1) boxes.push([r.left + dx, r.top + dy, r.width, r.height]);
    }
    i = j + 1;
  }
  return boxes.length ? mergeLines(boxes) : null;
}

/** Merge a fact's boxes that share a line into one — its text is contiguous, so
 * whatever lies between them on that line (spaces, a table's cell borders) is
 * part of it — so a fact reads as one box per line. */
function mergeLines(boxes: Box[]): Box[] {
  const sorted = [...boxes].sort((a, b) => a[1] - b[1] || a[0] - b[0]);
  const out: Box[] = [];
  for (const b of sorted) {
    const cur = out[out.length - 1];
    const sameLine = cur && Math.abs(cur[1] + cur[3] / 2 - (b[1] + b[3] / 2)) < Math.min(cur[3], b[3]) / 2;
    if (cur && sameLine) {
      const x1 = Math.min(cur[0], b[0]);
      const y1 = Math.min(cur[1], b[1]);
      const x2 = Math.max(cur[0] + cur[2], b[0] + b[2]);
      const y2 = Math.max(cur[1] + cur[3], b[1] + b[3]);
      out[out.length - 1] = [x1, y1, x2 - x1, y2 - y1];
    } else {
      out.push([...b]);
    }
  }
  return out;
}
