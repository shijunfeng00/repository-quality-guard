// @ts-check
import { TestCase } from '../../../dist/index.js';
const add = (/** @type {number} */ a, /** @type {number} */ b) => a + b;
/** @extends {TestCase<[number, number], number>} */
export class AddCase extends TestCase {
  get_enterpoint() { return add; }
  get_input_data() { return /** @type {[number, number][]} */ ([[2, 3], [-1, 4]]); }
  get_output_data() { return [5, 3]; }
  /** @param {number} expected @param {number} actual */
  equals(expected, actual) { return expected === actual; }
}
