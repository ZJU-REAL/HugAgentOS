/** One unit of text that differs (or not) between two versions, in reading order. */
export interface Segment { kind: 'same' | 'change'; before: string[]; after: string[] }

/** Above this many unit pairs an exact comparison is not worth the wait. */
const MAX_PAIRS = 4_000_000;

/** Paragraphs for prose, lines for code; joining the units gives the text back. */
export function splitUnits(text: string, prose: boolean): string[] {
  return text.match(prose ? /[^]*?(?:\n\s*\n|$)/g : /[^\n]*(?:\n|$)/g)?.filter(Boolean) ?? [];
}

/** Longest-common-subsequence comparison with the equal ends trimmed first. */
export function compareUnits(before: string[], after: string[], prose: boolean): Segment[] {
  // The Markdown editor re-aligns tables and spacing when it writes; that is not a change to the text.
  const key = (unit: string) => (prose ? unit.replace(/\s+/g, '').replace(/-{3,}/g, '---') : unit.trimEnd());
  const same = (a: string | undefined, b: string | undefined) => a !== undefined && b !== undefined && (a === b || key(a) === key(b));
  let start = 0;
  while (start < before.length && start < after.length && same(before[start], after[start])) start += 1;
  let tail = 0;
  while (tail < before.length - start && tail < after.length - start
    && same(before[before.length - 1 - tail], after[after.length - 1 - tail])) tail += 1;
  const a = before.slice(start, before.length - tail);
  const b = after.slice(start, after.length - tail);

  const segments: Segment[] = [];
  const push = (kind: Segment['kind'], removed: string[], added: string[]) => {
    if (!removed.length && !added.length) return;
    const last = segments.at(-1);
    if (last?.kind === kind) { last.before.push(...removed); last.after.push(...added); } else segments.push({ kind, before: removed, after: added });
  };
  push('same', before.slice(0, start), after.slice(0, start));
  if (a.length * b.length > MAX_PAIRS) push('change', a, b);
  else {
    const width = b.length + 1;
    const lengths = new Uint32Array((a.length + 1) * width);
    for (let i = a.length - 1; i >= 0; i -= 1) for (let j = b.length - 1; j >= 0; j -= 1) {
      lengths[i * width + j] = same(a[i], b[j]) ? lengths[(i + 1) * width + j + 1] + 1
        : Math.max(lengths[(i + 1) * width + j], lengths[i * width + j + 1]);
    }
    let i = 0;
    let j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && same(a[i], b[j])) push('same', [a[i++]], [b[j++]]);
      else if (j >= b.length || (i < a.length && lengths[(i + 1) * width + j] >= lengths[i * width + j + 1])) push('change', [a[i++]], []);
      else push('change', [], [b[j++]]);
    }
  }
  push('same', before.slice(before.length - tail), after.slice(after.length - tail));
  return segments;
}

/** The new text with one change put back to what it was. */
export function revertSegment(segments: Segment[], index: number): string {
  return segments.flatMap((segment, i) => (i === index ? segment.before : segment.after)).join('');
}
