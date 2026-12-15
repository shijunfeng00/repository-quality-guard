import { TestCase } from '../../dist/index.js';
export class MissingCase extends TestCase<[number], number> {
  get_enterpoint() { return (x:number)=>x; }
  get_input_data(): [number][] { return [[3]]; }
  get_output_data() { return [3]; }
}
new MissingCase();
