import {TestCase, StatefulTestCase, TestUnit} from './index.js';
import type {SampleResult} from './index.js';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';

/** Small framework boundary: the scheduler owns discovery; TestUnit owns the actual assertions. */
export type VitestIt = (name: string, run: () => Promise<void>) => void;
export type CaseRegistration = Readonly<{
  id: string;
  case: TestCase<any, any> | StatefulTestCase<any, any, any>;
  maxSamples?: number;
  /** Real production files to check for mutation during this Case run. */
  sourceFiles?: ReadonlyArray<string>;
}>;

function isDirectCase(value: unknown): value is CaseRegistration['case'] {
  if (!value || typeof value !== 'object') return false;
  const parent = Object.getPrototypeOf(Object.getPrototypeOf(value));
  const direct = (value instanceof TestCase && parent === TestCase.prototype) ||
                 (value instanceof StatefulTestCase && parent === StatefulTestCase.prototype);
  // JavaScript can bypass checkJs. Fail registration before scheduling any incomplete
  // Case, even if its prototype does directly extend a standard Case root.
  const methods = value as Record<string, unknown>;
  return direct && ['get_enterpoint', 'get_input_data', 'get_output_data', 'equals']
    .every(name => typeof methods[name] === 'function');
}

function hashSource(filename: string): string {
  return createHash('sha256').update(readFileSync(resolve(filename))).digest('hex');
}

/** Only compliant Case objects are registered as rqgtest tests.
 *  Optional exact selection happens before scheduling; unmatched IDs are errors.
 *  Source snapshots are optional but, when supplied, mutations invalidate the run.
 */
export function registerVitestCases(
  it: VitestIt, cases: ReadonlyArray<CaseRegistration>, selectedCaseIds?: ReadonlyArray<string>,
): void {
  if (typeof it !== 'function') throw new TypeError('A native Vitest it function is required');
  if (!cases.length) throw new TypeError('No rqgtest Cases registered');
  if (selectedCaseIds !== undefined && (!Array.isArray(selectedCaseIds) || selectedCaseIds.length === 0 ||
      selectedCaseIds.some(id => typeof id !== 'string' || !id.trim()) ||
      new Set(selectedCaseIds).size !== selectedCaseIds.length)) {
    throw new TypeError('Selected Case IDs must be a nonempty unique list');
  }
  const ids = new Set<string>();
  for (const item of cases) {
    if (!item || typeof item.id !== 'string' || !/^[A-Za-z_][A-Za-z_0-9.-]*$/.test(item.id)) {
      throw new TypeError('Case ID must be a single nonempty identifier');
    }
    if (ids.has(item.id)) throw new TypeError(`Duplicate Case ID: ${item.id}`);
    if (!isDirectCase(item.case)) throw new TypeError(`Invalid rqgtest Case: ${item.id}`);
    const limit = item.maxSamples ?? 10000;
    if (!Number.isSafeInteger(limit) || limit < 1) throw new RangeError('maxSamples must be positive');
    if (item.sourceFiles !== undefined && (!Array.isArray(item.sourceFiles) || !item.sourceFiles.length ||
      item.sourceFiles.some(path => typeof path !== 'string' || !path.trim()))) {
      throw new TypeError('sourceFiles must be nonempty source paths');
    }
    ids.add(item.id);
  }
  if (selectedCaseIds?.some(id => !ids.has(id))) {
    throw new TypeError('Requested Case ID not found');
  }
  // Validate the entire registration batch before committing any scheduler side effects.
  for (const item of cases) {
    if (selectedCaseIds && !selectedCaseIds.includes(item.id)) continue;
    const limit = item.maxSamples ?? 10000;
    it(item.id, async () => {
      const sourceBefore = item.sourceFiles?.map(path => hashSource(path));
      const results: ReadonlyArray<SampleResult> = item.case instanceof StatefulTestCase
        ? await TestUnit.runStateful(item.case, item.id, limit)
        : await TestUnit.run(item.case, item.id, limit);
      if (item.sourceFiles && sourceBefore?.some((hash, i) => hashSource(item.sourceFiles![i]) !== hash)) {
        throw new Error(`rqgtest ${item.id} INVALID: production source changed during test`);
      }
      if (results.length === 0 || results.some(result => result.status !== 'PASS')) {
        // Throwing delegates display/status to Vitest, never changes FAIL/INVALID to PASS.
        throw new Error(`rqgtest ${item.id} did not pass: ${JSON.stringify(results)}`);
      }
    });
  }
}
