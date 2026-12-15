import { TestCase } from '../../dist/index.js';
export class WrongInput extends TestCase<[number], number> {
  get_enterpoint() { return (n:number):number=>n; }
  get_input_data(): [string][] { return [['3']]; }
  get_output_data() { return [3]; }
  equals(expected:number, actual:unknown) { return expected===actual; }
}
