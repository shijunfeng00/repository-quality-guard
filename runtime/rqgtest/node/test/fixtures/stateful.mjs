import assert from 'node:assert/strict';
import { StatefulTestCase, TestUnit } from '../../dist/index.js';
const observed = {created: 0, disposed: 0, operations: []};
const factory = async () => {
  observed.created++;
  return {value: 0, dispose: async () => { observed.disposed++; }};
};
const mutate = async (state, inc) => {
  observed.operations.push(inc);
  state.value += inc;
  return state.value;
};
class CounterCase extends StatefulTestCase {
  get_enterpoint() { return factory; }
  get_input_data() { return [1, 3, -2].map(n => ({method: mutate, args: [n]})); }
  get_output_data() { return [1, 4, 2]; }
  equals(expected, actual) { return expected === actual; }
}
assert.deepEqual((await TestUnit.runStateful(new CounterCase(), 'Counter')).map(x => x.status), ['PASS','PASS','PASS']);
assert.deepEqual(observed, {created: 1, disposed: 1, operations: [1,3,-2]});
assert.deepEqual((await TestUnit.runStateful(new CounterCase(), 'Limited', 2)).map(x => x.status), ['PASS','PASS','INVALID']);
class BrokenCase extends StatefulTestCase {
  get_enterpoint() { return () => ({v:0, dispose: () => { observed.disposed++; }}); }
  get_input_data() { return [
    {method: (s) => { s.v++; return 3; }, args: []},
    {method: (_s) => { throw Error('production error'); }, args: []},
    {method: (s) => s.v, args: []},
  ]; }
  get_output_data() { return [2, 0, 1]; }
  equals(expected, actual) { if (expected === 1) throw Error('oracle error'); return expected === actual; }
}
assert.deepEqual((await TestUnit.runStateful(new BrokenCase(),'Broken')).map(x => x.status), ['FAIL','FAIL','INVALID']);
class ThrowsCase extends StatefulTestCase {
  constructor() { super('exception'); }
  get_enterpoint() { return () => ({count:0}); }
  get_input_data() { return [
    {method: (r) => {r.count++; throw new RangeError('expected')}, args: []},
    {method: (r) => {r.count++; return r.count}, args: []},
  ]; }
  get_output_data() { return [RangeError, RangeError]; }
  equals(expected, actual) { return actual instanceof expected; }
}
assert.deepEqual((await TestUnit.runStateful(new ThrowsCase(),'Throws')).map(x => x.status), ['PASS','FAIL']);
class InitFailure extends StatefulTestCase {
  get_enterpoint() { return () => {throw Error('init');}; }
  get_input_data() { return [{method: () => 0, args: []}]; }
  get_output_data() { return [0]; }
  equals(a,b) { return a===b; }
}
assert.deepEqual((await TestUnit.runStateful(new InitFailure(),'Init')).map(x=>x.status), ['INVALID']);
class CleanupFailure extends StatefulTestCase {
  get_enterpoint() { return () => ({dispose() {throw Error('cleanup')}}); }
  get_input_data() { return [{method: () => 1, args: []}]; }
  get_output_data() { return [1]; }
  equals(a,b) { return a===b; }
}
assert.deepEqual((await TestUnit.runStateful(new CleanupFailure(),'Cleanup')).map(x=>x.status), ['PASS','INVALID']);
console.log('STATEFUL CONTRACT 5 scenarios PASS');
