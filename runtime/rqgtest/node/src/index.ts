/** Native Node Case contract. No Python process, C ABI or quality scanner dependency. */
export type SampleStatus = 'PASS' | 'FAIL' | 'INVALID';
export type SampleResult = Readonly<{ name: string; status: SampleStatus; detail: string }>;
export type Outcome = 'return' | 'exception';

/** Shared method contract; user cases must extend a concrete standard root. */
export abstract class ITestCase<Entry, Inputs, R> {
  protected constructor(readonly outcome: Outcome = 'return') {
    if (new.target === ITestCase) throw new TypeError('ITestCase cannot be constructed');
    const parent = Object.getPrototypeOf(new.target?.prototype);
    if (parent !== TestCase.prototype && parent !== StatefulTestCase.prototype) {
      throw new TypeError('Case must directly extend TestCase or StatefulTestCase');
    }
  }
  abstract get_enterpoint(): Entry;
  abstract get_input_data(): Inputs;
  abstract get_output_data(): ReadonlyArray<R>;
  abstract equals(expected: R, actual: R | unknown): boolean;
}

export abstract class TestCase<A extends unknown[], R> extends ITestCase<(...args: A) => R | Promise<R>, ReadonlyArray<Readonly<A>>, R> {
  constructor(outcome: Outcome = 'return') {
    super(outcome);
    // Only concrete direct leaves; no user-defined alternate root or inheritance chain.
    if (new.target !== TestCase && Object.getPrototypeOf(new.target.prototype) !== TestCase.prototype) {
      throw new TypeError('Case must directly extend TestCase');
    }
  }
}

/** State is retained across ordered invocations of a single factory-created object. */
export type StateStep<S, A extends unknown[], R> = Readonly<{
  method: (receiver: S, ...args: A) => R | Promise<R>;
  args: Readonly<A>;
}>;
export abstract class StatefulTestCase<S, A extends unknown[], R> extends ITestCase<() => S | Promise<S>, ReadonlyArray<StateStep<S, A, R>>, R> {
  constructor(outcome: Outcome = 'return') {
    super(outcome);
    if (new.target !== StatefulTestCase && Object.getPrototypeOf(new.target.prototype) !== StatefulTestCase.prototype) {
      throw new TypeError('Case must directly extend StatefulTestCase');
    }
  }
  abstract override get_enterpoint(): () => S | Promise<S>;
  abstract override get_input_data(): ReadonlyArray<StateStep<S, A, R>>;
}

/** Only SDK code invokes production targets; tests never supply their own runner. */
export const TestUnit = Object.freeze({
  async runStateful<S, A extends unknown[], R>(caseValue: StatefulTestCase<S, A, R>, name: string, maxSamples = 10000): Promise<ReadonlyArray<SampleResult>> {
    return runStateful(caseValue, name, maxSamples);
  },
  async run<A extends unknown[], R>(caseValue: TestCase<A, R>, name: string, maxSamples = 10000): Promise<ReadonlyArray<SampleResult>> {
    if (!(caseValue instanceof TestCase) || !(Object.getPrototypeOf(caseValue.constructor.prototype) === TestCase.prototype)) {
      throw new TypeError('Expected a direct TestCase leaf');
    }
    if (!Number.isSafeInteger(maxSamples) || maxSamples < 1) throw new RangeError('maxSamples must be positive');
    const target = caseValue.get_enterpoint();
    if (typeof target !== 'function') throw new TypeError('get_enterpoint must return a function');
    const inputs = caseValue.get_input_data();
    const expected = caseValue.get_output_data();
    if (!Array.isArray(inputs) || !Array.isArray(expected) || inputs.length === 0 || inputs.length !== expected.length) {
      throw new TypeError('Nonempty aligned inputs and oracles required');
    }
    const results: SampleResult[] = [];
    for (let i = 0; i < inputs.length; i++) {
      if (i >= maxSamples) {
        results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:`maxSamples exceeded (${maxSamples})`});
        break;
      }
      const args = inputs[i];
      if (!Array.isArray(args)) {
        results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:'Invalid argument tuple'});
        continue;
      }
      let actual: unknown;
      let caught = false;
      try { actual = await target(...args as A); }
      catch (err) { caught = true; actual = err; }
      if (caught && caseValue.outcome === 'return') {
        results.push({name:`${name}[${i + 1}]`,status:'FAIL',detail:'Unexpected target error'});
        continue;
      }
      if (!caught && caseValue.outcome === 'exception') {
        results.push({name:`${name}[${i + 1}]`,status:'FAIL',detail:'Expected exception, target returned'});
        continue;
      }
      try {
        const match: unknown = caseValue.equals(expected[i], actual);
        if (typeof match !== 'boolean') {
          results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:'equals must return bool'});
        } else {
          results.push({name:`${name}[${i + 1}]`,status:match?'PASS':'FAIL',detail:match?'':'Oracle mismatch'});
        }
      } catch (_err) {
        results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:'Oracle threw'});
      }
    }
    return results;
  }
});

/** Stateful execution owns a single production receiver and the ordered sample ledger.
 *  A production/Oracle error is a sample outcome, not an erased prior observation.
 *  This API does not impose a process timeout; callers may enforce a deadline
 *  via the native test scheduler. A receiver exposing dispose() is cleaned once.
 */
export async function runStateful<S, A extends unknown[], R>(
  caseValue: StatefulTestCase<S, A, R>, name: string, maxSamples = 10000,
): Promise<ReadonlyArray<SampleResult>> {
  if (!(caseValue instanceof StatefulTestCase) ||
      Object.getPrototypeOf(caseValue.constructor.prototype) !== StatefulTestCase.prototype) {
    throw new TypeError('Expected a direct StatefulTestCase leaf');
  }
  if (!Number.isSafeInteger(maxSamples) || maxSamples < 1) throw new RangeError('maxSamples must be positive');
  const factory = caseValue.get_enterpoint();
  if (typeof factory !== 'function') throw new TypeError('get_enterpoint must return a receiver factory');
  const steps = caseValue.get_input_data();
  const expected = caseValue.get_output_data();
  if (!Array.isArray(steps) || !Array.isArray(expected) || steps.length === 0 || steps.length !== expected.length) {
    throw new TypeError('Nonempty aligned steps and independent expectations required');
  }
  const results: SampleResult[] = [];
  let receiver: S;
  try { receiver = await factory(); }
  catch (_err) { return [{name:`${name}[0]`,status:'INVALID',detail:'Receiver construction threw'}]; }
  try {
    for (let i = 0; i < steps.length; i++) {
      if (i >= maxSamples) {
        results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:`maxSamples exceeded (${maxSamples})`});
        break;
      }
      const step = steps[i];
      if (!step || typeof step.method !== 'function' || !Array.isArray(step.args)) {
        results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:'Invalid state step'});
        continue;
      }
      let actual: unknown;
      let threw = false;
      try { actual = await step.method(receiver, ...step.args); }
      catch (err) { threw = true; actual = err; }
      if (threw && caseValue.outcome === 'return') {
        results.push({name:`${name}[${i + 1}]`,status:'FAIL',detail:'Unexpected target error'});
        continue;
      }
      if (!threw && caseValue.outcome === 'exception') {
        results.push({name:`${name}[${i + 1}]`,status:'FAIL',detail:'Expected exception, target returned'});
        continue;
      }
      try {
        const matched: unknown = caseValue.equals(expected[i], actual);
        if (typeof matched !== 'boolean') {
          results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:'equals must return bool'});
        } else {
          results.push({name:`${name}[${i + 1}]`,status:matched?'PASS':'FAIL',detail:matched?'':'Oracle mismatch'});
        }
      } catch (_err) { results.push({name:`${name}[${i + 1}]`,status:'INVALID',detail:'Oracle threw'}); }
    }
  } finally {
    const disposable = receiver as S & { dispose?: () => void | Promise<void> };
    if (typeof disposable?.dispose === 'function') {
      try { await disposable.dispose(); }
      catch (_err) {
        results.push({name:`${name}[cleanup]`,status:'INVALID',detail:'Receiver cleanup threw'});
      }
    }
  }
  return results;
}

export {toResultV1} from './result_v1.js';
export type {ResultV1, NativeLanguage} from './result_v1.js';

export {registerVitestCases} from './vitest_adapter.js';
export type {CaseRegistration, VitestIt} from './vitest_adapter.js';
