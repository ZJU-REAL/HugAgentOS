import assert from 'node:assert/strict';

import { matchesLocation } from '../src/components/sidebar/locationFilter';

{
  // 全部：本机、云端都列出
  assert.equal(matchesLocation('all', true), true);
  assert.equal(matchesLocation('all', false), true);
  // 只看本机 / 只看云端
  assert.equal(matchesLocation('local', true), true);
  assert.equal(matchesLocation('local', false), false);
  assert.equal(matchesLocation('cloud', true), false);
  assert.equal(matchesLocation('cloud', false), true);
}

console.log('sidebar location filter tests passed');
