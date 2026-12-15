import {it} from 'vitest';
import {TestCase, registerVitestCases} from '../../dist/index.js';
class WrongExpected extends TestCase {
  get_enterpoint() { return (a, b) => a + b; }
  get_input_data() { return [[2, 3]]; }
  get_output_data() { return [99]; }
  equals(expected, actual) { return expected === actual; }
}
// This suite MUST exit nonzero because the real production result differs from the oracle.
registerVitestCases(it, [{id: 'must_fail', case: new WrongExpected()}]);
