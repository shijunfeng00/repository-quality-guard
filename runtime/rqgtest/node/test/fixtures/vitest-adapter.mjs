import assert from 'node:assert/strict';
import {mkdtempSync, writeFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {TestCase, StatefulTestCase, registerVitestCases} from '../../dist/index.js';
class Add extends TestCase {
  get_enterpoint() { return (a, b) => a + b; }
  get_input_data() { return [[1, 2]]; }
  get_output_data() { return [3]; }
  equals(e, a) { return e === a; }
}
class Bad extends Add {
  get_output_data() { return [123]; }
}
class Mismatch extends TestCase {
  get_enterpoint() { return (a, b) => a + b; }
  get_input_data() { return [[1, 2]]; }
  get_output_data() { return [99]; }
  equals(e, a) { return e === a; }
}
class InvalidOracle extends TestCase {
  get_enterpoint() { return () => 3; }
  get_input_data() { return [[]]; }
  get_output_data() { return [3]; }
  equals() { throw new Error('Oracle failure'); }
}
class Counter extends StatefulTestCase {
  get_enterpoint() { return () => ({n: 0}); }
  get_input_data() { return [{method:(s, d)=>s.n+=d,args:[2]}, {method:(s,d)=>s.n+=d,args:[3]}]; }
  get_output_data() { return [2, 5]; }
  equals(e, a) { return e === a; }
}
const queued = new Map();
const fakeIt = (name, callback) => queued.set(name, callback);
registerVitestCases(fakeIt, [
  {id:'normal',case:new Add()},
  {id:'stateful',case:new Counter()},
  {id:'mismatch',case:new Mismatch()},
  {id:'invalid',case:new InvalidOracle()},
]);
assert.equal(queued.size, 4);
for (const id of ['normal','stateful']) await queued.get(id)();
for (const id of ['mismatch','invalid']) await assert.rejects(queued.get(id), /rqgtest.*did not pass/);
assert.throws(() => registerVitestCases(fakeIt, [{id:'normal',case:new Add()},{id:'normal',case:new Counter()}]), /Duplicate/);
const untouched = new Map();
assert.throws(() => registerVitestCases((name, fn) => untouched.set(name, fn), [{id:'valid',case:new Add()}, {id:'invalid',case:{}}]), /Invalid rqgtest Case/);
assert.equal(untouched.size, 0, 'invalid batch must not partially register tests');
assert.throws(() => registerVitestCases(fakeIt, [{id:'bad',case:new Bad()}]), /Invalid rqgtest Case|directly extend/);
assert.throws(() => registerVitestCases(fakeIt, [{id:'wrong',case:{}}]), /Invalid rqgtest Case/);
// A JS user who omitted checkJs must still not schedule an incomplete direct Case.
class MissingEquals extends TestCase {
  get_enterpoint() { return () => 1; }
  get_input_data() { return [[]]; }
  get_output_data() { return [1]; }
}
const unregistered = new Map();
assert.throws(() => registerVitestCases((name, fn) => unregistered.set(name, fn),
  [{id:'good',case:new Add()}, {id:'missing_equals',case:new MissingEquals()}]),
  /Invalid rqgtest Case/);
assert.equal(unregistered.size, 0, 'incomplete JS Case must fail before any scheduling');
const selective = new Map();
registerVitestCases((name, callback) => selective.set(name, callback), [
  {id:'normal',case:new Add()}, {id:'stateful',case:new Counter()},
], ['stateful']);
assert.deepEqual([...selective.keys()], ['stateful']);
await selective.get('stateful')();
assert.throws(() => registerVitestCases(fakeIt, [{id:'normal',case:new Add()}], ['missing']), /not found/);
const folder = mkdtempSync(join(tmpdir(), 'rqgtest-node-source-'));
try {
  const source = join(folder, 'production.js');
  writeFileSync(source, 'export const answer = 1;\n');
  class Mutator extends TestCase {
    get_enterpoint() { return () => { writeFileSync(source, 'export const answer = 2;\n'); return 2; }; }
    get_input_data() { return [[]]; }
    get_output_data() { return [2]; }
    equals(e, a) { return e === a; }
  }
  const queuedMutation = new Map();
  registerVitestCases((name, callback) => queuedMutation.set(name, callback), [
    {id:'source_mutation', case:new Mutator(), sourceFiles:[source]},
  ]);
  await assert.rejects(queuedMutation.get('source_mutation'), /INVALID: production source changed/);
} finally { rmSync(folder, {recursive:true, force:true}); }
console.log('VITEST ADAPTER BOUNDARY 12/12 PASS; includes exact selection and source mutation');
