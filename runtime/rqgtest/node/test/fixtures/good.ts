import { TestCase, TestUnit } from '../../dist/index.js';
const add = (a: number, b: number): number => a + b;
export class AddCase extends TestCase<[number, number], number> {
  get_enterpoint() { return add; }
  get_input_data(): [number,number][] { return [[2,3],[-2,1]]; }
  get_output_data() { return [5,-1]; }
  equals(expected:number, actual:unknown) { return expected === actual; }
}
const results = await TestUnit.run(new AddCase(), 'AddCase');
if (results.some(r=>r.status!=='PASS')) throw new Error('Expected PASS');
