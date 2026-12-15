import { TestCase, TestUnit, toResultV1 } from '@rqgtest/node';
import { add } from './production.js';

class AddCase extends TestCase<[number], number> {
  get_enterpoint() { return add; }
  get_input_data(): [number][] { return [[1], [2], [3]]; }
  get_output_data(): number[] { return [2, 3, 4]; }
  equals(expected: number, actual: unknown) { return expected === actual; }
}

const source = new URL('../src/production.ts', import.meta.url).pathname;
const observations = await TestUnit.run(new AddCase(), 'add');
console.log(JSON.stringify(toResultV1(observations, {
  language: 'typescript', target: 'production.add', sourceFiles: [source],
})));
