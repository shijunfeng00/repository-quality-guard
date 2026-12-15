import { TestCase } from '../../dist/index.js';
export class Parent extends TestCase<[number], number> {
  get_enterpoint() { return (n:number)=>n; }
  get_input_data(): [number][] { return [[3]]; }
  get_output_data() { return [3]; }
  equals(expected:number,actual:unknown) { return expected===actual; }
}
export class IndirectCase extends Parent {}
new IndirectCase();
// This compiles, but SDK runtime constructor correctly rejects indirect leaf.
