import type { WorkBook } from 'xlsx';

type XlsxModule = typeof import('xlsx');

/**
 * Recompute every sheet's `!ref` from the parsed cells. SheetJS trusts the worksheet's `<dimension>`
 * tag; tools that append rows without updating it leave a too-small range, and the previews would
 * silently drop everything outside. Union-only: a wider `<dimension>` is never shrunk.
 */
export function recomputeSheetRefs(wb: WorkBook, XLSX: XlsxModule): void {
  for (const name of wb.SheetNames || []) {
    const ws = wb.Sheets?.[name];
    if (!ws) continue;

    let minR = Infinity;
    let minC = Infinity;
    let maxR = -1;
    let maxC = -1;
    for (const key of Object.keys(ws)) {
      if (key[0] === '!') continue;
      const cell = XLSX.utils.decode_cell(key);
      if (cell.r < minR) minR = cell.r;
      if (cell.c < minC) minC = cell.c;
      if (cell.r > maxR) maxR = cell.r;
      if (cell.c > maxC) maxC = cell.c;
    }
    if (maxR < 0) continue; // no cells — leave whatever !ref it had

    const range = { s: { r: minR, c: minC }, e: { r: maxR, c: maxC } };
    if (ws['!ref']) {
      const declared = XLSX.utils.decode_range(ws['!ref']);
      range.s.r = Math.min(range.s.r, declared.s.r);
      range.s.c = Math.min(range.s.c, declared.s.c);
      range.e.r = Math.max(range.e.r, declared.e.r);
      range.e.c = Math.max(range.e.c, declared.e.c);
    }
    ws['!ref'] = XLSX.utils.encode_range(range);
  }
}
