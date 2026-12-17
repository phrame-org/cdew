/** The backend's char offsets (provenance `char_start`/`char_end`) count Unicode
 * code points — Python string indexes. A JS string indexes UTF-16 units, where a
 * character outside the Basic Multilingual Plane (most emoji, 𝐀, some CJK) takes
 * two. Convert before slicing, or every span after such a character lands short. */

const ASTRAL = /[\uD800-\uDBFF][\uDC00-\uDFFF]/;

/** `content`'s code-point offset → UTF-16 index converter; -1 for an offset
 * outside the text (so a span check still rejects it). The identity when the
 * text has no astral character, the usual case. */
export function codePointToUtf16(content: string): (offset: number) => number {
  if (!ASTRAL.test(content)) {
    return (offset) => (Number.isInteger(offset) && offset >= 0 && offset <= content.length ? offset : -1);
  }
  const index: number[] = [];
  let unit = 0;
  for (const ch of content) {
    index.push(unit);
    unit += ch.length;
  }
  index.push(unit); // the end of the text
  return (offset) => (Number.isInteger(offset) && offset >= 0 && offset < index.length ? index[offset] : -1);
}
