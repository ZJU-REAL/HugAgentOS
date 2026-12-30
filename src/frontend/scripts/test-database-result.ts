/** Database results: every shape reads as a table, and formatting never changes what a value means. */
import assert from 'node:assert/strict';
import { cellText, columnFormats, databaseStatement, parseDatabaseResult, tableToTsv } from '../src/utils/databaseResult';

const query = parseDatabaseResult(JSON.stringify({
  columns: ['region', 'order_id', 'year', 'amount', 'zip'],
  rows: [['north', 1234567, 2026, '3862400.10', '0100'], ['south', 7654321, 2025, 1200, null]],
  row_count: 2, truncated: false, cite_id: 'e4',
}))!;
const formats = columnFormats(query);
assert.deepEqual(query.rows[0].map((value, i) => cellText(value, formats[i])), ['north', '1234567', '2026', '3,862,400.10', '0100']);
assert.equal(cellText(null), '—');
assert.equal(cellText('-1234567.50', { numeric: true, grouped: true }), '-1,234,567.50');
assert.deepEqual(formats.map((format) => format.numeric), [false, true, true, true, false]);
// Copying keeps the raw values, so they paste as numbers.
assert.equal(tableToTsv(query).split('\n')[1], 'north\t1234567\t2026\t3862400.10\t0100');

const tables = parseDatabaseResult({ tables: [{ name: 'orders', comment: null, row_estimate: 20 }], count: 1 })!;
assert.equal(tables.columns.length, 2, 'a column nobody fills in is left out');
assert.deepEqual(tables.rows, [['orders', 20]]);
const structure = parseDatabaseResult({ table: 'orders', columns: [{ name: 'id', type: 'int', comment: null }] })!;
assert.deepEqual(structure.rows, [['id', 'int']]);
assert.equal(parseDatabaseResult({ columns: [], rows: [], row_count: 0, affected_rows: 1 })!.affectedRows, 1);

// A result saved to a sandbox file shows its first rows, the file's real row count and where it is.
const saved = parseDatabaseResult({ path: '/workspace/data/orders_1.csv', columns: ['id'], preview: [[1], [2]], row_count: 48210, truncated: false })!;
assert.deepEqual([saved.rows, saved.rowCount, saved.truncated], [[[1], [2]], 48210, false]);
assert.match(saved.note!, /orders_1\.csv/);

// Outlines cut mid-JSON, search responses and errors are not tables.
for (const other of ['{"columns": ["a"], "rows": [[1', { hits: [] }, { result: 'failed' }, null]) assert.equal(parseDatabaseResult(other), null);
assert.equal(databaseStatement({ sql: ' SELECT 1 ' }), 'SELECT 1');
assert.equal(databaseStatement({ query: { match_all: {} } }), '');
console.log('database result tests passed');
