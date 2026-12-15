import {it} from 'vitest';
import {TestCase, StatefulTestCase, registerVitestCases} from '../../dist/index.js';

class Positive extends TestCase {
  get_enterpoint() { return (a, b) => a + b; }
  get_input_data() { return [[2, 3]]; }
  get_output_data() { return [5]; }
  equals(expected, actual) { return expected === actual; }
}
class Counter extends StatefulTestCase {
  get_enterpoint() { return () => ({value: 0}); }
  get_input_data() { return [{method: (receiver, delta) => receiver.value += delta, args: [2]}, {method: (receiver, delta) => receiver.value += delta, args: [3]}]; }
  get_output_data() { return [2, 5]; }
  equals(expected, actual) { return expected === actual; }
}
// Use the real Vitest scheduler; only rqgtest TestUnit executes production targets.
registerVitestCases(it, [{id: 'positive', case: new Positive()}, {id: 'stateful', case: new Counter()}]);
