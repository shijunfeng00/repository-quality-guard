/** An observed ledger projection; deliberately never invokes a production target. */
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import type {SampleResult} from './index.js';

export type NativeLanguage = 'typescript' | 'javascript';
export type ResultV1 = Readonly<{
  protocol_version: 'rqgtest/result/v1';
  executor: 'rqgtest/node';
  language: NativeLanguage;
  target: string;
  environment: Readonly<{runtime: string; platform: string}>;
  passed: number;
  total: number;
  succeeded: boolean;
  invalid: string | null;
  samples: ReadonlyArray<SampleResult>;
  case_sha256: Readonly<Record<string, string>>;
}>;

export function toResultV1(
  samples: ReadonlyArray<SampleResult>,
  opts: Readonly<{language: NativeLanguage; target: string; sourceFiles: ReadonlyArray<string>; invalid?: string | null}>,
): ResultV1 {
  if (opts.language !== 'javascript' && opts.language !== 'typescript') {
    throw new TypeError('Unsupported language for Node SDK');
  }
  if (typeof opts.target !== 'string' || !opts.target.trim()) throw new TypeError('target required');
  if (!Array.isArray(opts.sourceFiles) || !opts.sourceFiles.length) throw new TypeError('Real source files required');
  if (opts.invalid != null && typeof opts.invalid !== 'string') throw new TypeError('Invalid batch reason');
  const sourceHashes: Record<string,string> = Object.create(null) as Record<string,string>;
  for (const filename of opts.sourceFiles) {
    if (typeof filename !== 'string' || !filename.trim()) throw new TypeError('Invalid source path');
    const file = resolve(filename);
    if (Object.hasOwn(sourceHashes,file)) throw new TypeError('Duplicate source path');
    sourceHashes[file] = createHash('sha256').update(readFileSync(file)).digest('hex');
  }
  let passed = 0;
  for (const sample of samples) {
    if (typeof sample.name !== 'string' || !sample.name || typeof sample.detail !== 'string' ||
        !['PASS','FAIL','INVALID'].includes(sample.status)) throw new TypeError('Malformed sample ledger');
    if (sample.status === 'PASS') passed++;
  }
  const invalid = opts.invalid ?? null;
  return {
    protocol_version:'rqgtest/result/v1', executor:'rqgtest/node', language:opts.language,
    target:opts.target,
    environment: {runtime:process.version,platform:`${process.platform}/${process.arch}`},
    passed,total:samples.length,succeeded:samples.length>0 && passed===samples.length && invalid===null,
    invalid,samples: [...samples],case_sha256:sourceHashes,
  };
}
