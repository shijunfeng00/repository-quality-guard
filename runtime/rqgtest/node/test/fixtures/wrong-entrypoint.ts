import { TestCase } from '../../dist/index.js';
export class WrongEntry extends TestCase<[number], number> {
  get_enterpoint() { return (s:string):number=>s.length; }
  get_input_data(): [number][] { return [[3]]; }
  get_output_data() { return [3]; }
  equals(expected:number, actual:unknown) { return expected===actual; }
}
