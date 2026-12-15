import { TestCase, TestUnit, toResultV1 } from '../../dist/index.js';
import { add } from './cohort-production.mjs';
import { fileURLToPath } from 'node:url';

class AddCase extends TestCase {
  get_enterpoint() { return add; }
  get_input_data() { return [[1], [2], [3]]; }
  get_output_data() { return [2, 3, 4]; }
  equals(expected, actual) { return expected === actual; }
}

const samples = await TestUnit.run(new AddCase(), 'add');
const source = fileURLToPath(new URL('./cohort-production.mjs', import.meta.url));
console.log(JSON.stringify(toResultV1(samples, {
  language: 'javascript', target: 'cohort-production.add', sourceFiles: [source],
})));
