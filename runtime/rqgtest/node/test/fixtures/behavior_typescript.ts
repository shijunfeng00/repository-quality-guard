import { TestCase, TestUnit } from '../../dist/index.js';

type Arguments = [number, number];
const publicAdd = (a: number, b: number): number => a + b;
const publicAddBroken = (a: number, b: number): number => a + b + 1;
const publicAddRefactored = (a: number, b: number): number => {
  const intermediate = a - (-b);
  return intermediate;
};

class ArithmeticCase extends TestCase<Arguments, number> {
  private readonly production: (...args: Arguments) => number;
  constructor(production: (...args: Arguments) => number) { super(); this.production = production; }
  get_enterpoint() { return this.production; }
  get_input_data(): Arguments[] { return [[2, 3], [3, -2]]; }
  get_output_data(): number[] { return [5, 1]; }
  equals(expected: number, actual: unknown) { return expected === actual; }
}

for (const [production, expected] of [
  [publicAdd, 'PASS'],
  [publicAddBroken, 'FAIL'],
  [publicAddRefactored, 'PASS'],
] as const) {
  const samples = await TestUnit.run(new ArithmeticCase(production), 'ArithmeticCase');
  if (samples.length !== 2 || samples.some(sample => sample.status !== expected)) {
    throw new Error(`Expected ${expected}: ${JSON.stringify(samples)}`);
  }
}
console.log('TypeScript behavior/refactor: 3/3 PASS');
