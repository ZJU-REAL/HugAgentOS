// URL text helpers.

/** Drop every trailing `/` (whitespace is kept; see config/brand.ts trimBase). */
export function trimTrailingSlashes(value: string): string {
  return value.replace(/\/+$/, '');
}
