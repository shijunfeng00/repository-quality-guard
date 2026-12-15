import assert from 'node:assert/strict';
import {readFileSync, writeFileSync, mkdtempSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash} from 'node:crypto';
import {TestCase, TestUnit, toResultV1} from '../../dist/index.js';
class MixedCase extends TestCase {
  get_enterpoint() {return n => n===3 ? 0 : n+1;}
  get_input_data() {return [[1],[2],[3]];}
  get_output_data() {return [2,3,4];}
  equals(a,b) {return a===b;}
}
const dir=mkdtempSync(join(tmpdir(),'rqgtest-v1-'));
try {
  const file=join(dir,'production.js');
  writeFileSync(file,'export const add=(n)=>n+1;\n');
  const samples=await TestUnit.run(new MixedCase(),'MixedCase');
  const result=toResultV1(samples,{language:'javascript',target:'production.add',sourceFiles:[file]});
  assert.equal(result.passed,2);
  assert.equal(result.total,3);
  assert.equal(result.succeeded,false);
  assert.equal(result.samples[2].status,'FAIL');
  assert.equal(result.case_sha256[file],createHash('sha256').update(readFileSync(file)).digest('hex'));
  assert.throws(()=>toResultV1(samples,{language:'javascript',target:'prod',sourceFiles:[file,file]}),/Duplicate/);
  assert.throws(()=>toResultV1(samples,{language:'javascript',target:'prod',sourceFiles:[join(dir,'nonexistent')]}),/ENOENT/);
  assert.throws(()=>toResultV1([{name:'BAD',status:'IGNORED',detail:''}],{language:'javascript',target:'prod',sourceFiles:[file]}),/Malformed/);
  console.log(JSON.stringify(result));
} finally {rmSync(dir,{recursive:true,force:true});}
