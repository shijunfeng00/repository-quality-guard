// @ts-check
import { TestCase } from '../../../dist/index.js';
/** @extends {TestCase<[number], number>} */
export class WrongEntryCase extends TestCase {
  get_enterpoint() { return (/** @type {string} */ text) => text; }
  get_input_data() { return /** @type {[number][]} */ ([[3]]); }
  get_output_data() { return [3]; }
  /** @param {number} expected @param {number} actual */
  equals(expected, actual) { return expected === actual; }
}
