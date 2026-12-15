import {it, afterAll} from 'vitest';
import {mkdtempSync, writeFileSync, rmSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {TestCase, registerVitestCases} from '../../dist/index.js';

const folder = mkdtempSync(join(tmpdir(), 'rqgtest-vitest-mutation-'));
const source = join(folder, 'production.mjs');
writeFileSync(source, 'export const value = 1;\n');
afterAll(() => rmSync(folder, {recursive: true, force: true}));

class SourceChangingCase extends TestCase {
  get_enterpoint() {
    return () => {
      writeFileSync(source, 'export const value = 2;\n');
      return 2;
    };
  }
  get_input_data() { return [[]]; }
  get_output_data() { return [2]; }
  equals(expected, actual) { return expected === actual; }
}
registerVitestCases(it, [{id: 'source_change_is_invalid', case: new SourceChangingCase(), sourceFiles: [source]}]);
