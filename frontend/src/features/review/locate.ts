/** Locate facts in a rendered preview page (DOCX, XLSX, Markdown, text — backend
 * documents/preview.py), so the review panel can box them as it does a PDF's.
 *
 * A fact's char span points into the parsed text (markitdown), whose markup differs
 * from the page's (`|` table pipes, `**`, escapes, line breaks), so both sides
 * compare as lower-cased letters and digits only. A match must start and end on
 * word boundaries where the quote does, so "7" never lands inside "2017". A quote
 * found more than once resolves to the occurrence at the most similar relative
 * position in the document — unless it is too short to tell, then it isn't
 * located at all rather than boxed on a guess. */

const WORD = /[\p{L}\p{N}]/u;

/** Above this many letters and digits the page isn't indexed (no boxes): a
 * capped XLSX can reach millions, and the index holds several arrays of that. */
export const MAX_INDEXED_CHARS = 1_500_000;

/** A quote shorter than this (normalized) that occurs more than once is ambiguous. */
const MIN_AMBIGUOUS = 3;

/** Each kept UTF-16 unit's position in the page: text node + offsets of its
 * character, and whether a new word starts there. */
export interface PageIndex {
  norm: string;
  node: Text[];
  start: number[];
  end: number[];
  wordStart: Uint8Array;
}

/** A match: [first, last+1) indexes into the page index. */
export type Hit = [number, number];

/** One box in page (document) pixels: x, y, width, height. */
export type Box = [number, number, number, number];

/** The page's letters and digits, or null when it has more than MAX_INDEXED_CHARS.
 * Skips what the preview adds that isn't in the document (`[data-chrome]`:
 * column letters, row numbers, notes). */
export function indexPage(doc: Document): PageIndex | null {
  const parts: string[] = [];
  const node: Text[] = [];
  const start: number[] = [];
  const end: number[] = [];
  const starts: number[] = [];
  const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) =>
      n.parentElement?.closest("style, script, head, [data-chrome]")
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT,
  });
  for (let n = walker.nextNode() as Text | null; n; n = walker.nextNode() as Text | null) {
    let offset = 0;
    let inWord = false; // a new text node (a cell, a paragraph) starts a new word
    for (const ch of n.data) {
      if (WORD.test(ch)) {
        const lower = ch.toLowerCase();
        for (let k = 0; k < lower.length; k++) {
          if (!inWord && k === 0) starts.push(parts.length);
          parts.push(lower[k]);
          node.push(n);
          start.push(offset);
          end.push(offset + ch.length);
        }
        inWord = true;
        if (parts.length > MAX_INDEXED_CHARS) return null;
      } else {
        inWord = false;
      }
      offset += ch.length;
    }
  }
  const wordStart = new Uint8Array(parts.length + 1);
  for (const i of starts) wordStart[i] = 1;
  wordStart[parts.length] = 1; // the end of the page ends a word
  return { norm: parts.join(""), node, start, end, wordStart };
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

/** Where `quote` sits in the page — the boundary-aligned occurrence nearest
 * `relPos` (0..1) — or null when it isn't there or is too short to tell apart. */
function find(page: PageIndex, quote: string, relPos: number, alignStart: boolean, alignEnd: boolean): Hit | null {
  if (!quote) return null;
  let best = -1;
  let bestDist = Infinity;
  let hits = 0;
  const total = Math.max(1, page.norm.length - quote.length);
  for (let i = page.norm.indexOf(quote); i !== -1; i = page.norm.indexOf(quote, i + 1)) {
    if ((alignStart && !page.wordStart[i]) || (alignEnd && !page.wordStart[i + quote.length])) continue;
    hits++;
    const dist = Math.abs(i / total - relPos);
    if (dist < bestDist) {
      best = i;
      bestDist = dist;
    }
  }
  if (best === -1 || (hits > 1 && quote.length < MIN_AMBIGUOUS)) return null;
  return [best, best + quote.length];
}

/** The quote less up to three words at its ends — words the page doesn't have,
 * such as the `NaN` markitdown writes for an empty spreadsheet cell. Keeps at
 * least half the words (and two), so a short fragment can't land just anywhere. */
function findTrimmed(page: PageIndex, quote: string, relPos: number): Hit | null {
  const words = quote.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const keepMin = Math.max(2, Math.ceil(words.length / 2), words.length - 3);
  for (let keep = words.length - 1; keep >= keepMin; keep--) {
    for (let from = 0; from + keep <= words.length; from++) {
      const hit = find(page, normalize(words.slice(from, from + keep).join("")), relPos, true, true);
      if (hit) return hit;
    }
  }
  return null;
}

/** Whether the character at UTF-16 index `i` is a letter or digit — the whole
 * character, so an astral letter (𝐀, CJK Ext-B) counts when `i` is either half. */
function isWordAt(s: string, i: number): boolean {
  if (i < 0 || i >= s.length) return false;
  const low = s.charCodeAt(i) >= 0xdc00 && s.charCodeAt(i) <= 0xdfff;
  const j = low && i > 0 && s.charCodeAt(i - 1) >= 0xd800 && s.charCodeAt(i - 1) <= 0xdbff ? i - 1 : i;
  return WORD.test(String.fromCodePoint(s.codePointAt(j)!));
}

/** Where the fact's text is on the page, or null when it can't be found there.
 * The span is in UTF-16 units of `content` — convert the backend's code-point
 * offsets first (lib/offsets.ts). */
export function findFact(
  page: PageIndex,
  content: string,
  prefix: Int32Array,
  provenance: { char_start: number; char_end: number; snippet: string },
): Hit | null {
  const { char_start: s, char_end: e, snippet } = provenance;
  const spanOk = s >= 0 && e > s && e <= content.length;
  const relPos = spanOk && prefix[content.length] ? prefix[s] / prefix[content.length] : 0.5;
  let hit: Hit | null = null;
  if (spanOk) {
    // Align to word boundaries only where the span itself starts/ends on one.
    hit = find(page, normalize(content.slice(s, e)), relPos, !isWordAt(content, s - 1), !isWordAt(content, e));
  }
  hit ??= find(page, normalize(snippet ?? ""), relPos, true, true);
  if (spanOk) hit ??= findTrimmed(page, content.slice(s, e), relPos);
  hit ??= findTrimmed(page, snippet ?? "", relPos);
  return hit;
}

/** A match's boxes in document pixels, merged per line (empty when it has no
 * layout, e.g. hidden). One range per text node, so only text is boxed — a range
 * over several nodes would also return the border box of every element it fully
 * covers (a table cell). */
export function boxesFor(doc: Document, page: PageIndex, hit: Hit): Box[] {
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
  return mergeLines(boxes);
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
