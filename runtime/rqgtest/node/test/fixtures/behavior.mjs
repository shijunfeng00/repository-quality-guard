import { TestCase, TestUnit } from '../../dist/index.js';
const version = process.argv[2] ?? 'correct';
let invocations=0;
const helper = (v)=>v*2;
const publicAdd=(a,b)=>{ invocations++; return version==='broken'?0:version==='refactor'?(a+b):helper(a+b)/2; };
class AddCase extends TestCase {
  get_enterpoint() { return publicAdd; }
  get_input_data() { return [[2,3],[-2,1]]; }
  get_output_data() { return [5,-1]; }
  equals(expected, actual) { return expected===actual; }
}
const result=await TestUnit.run(new AddCase(),'AddCase');
if(invocations!==2 || result.length!==2) throw new Error('Missing real invocations');
const expectedStatus=version==='broken'?'FAIL':'PASS';
if(result.some(s=>s.status!==expectedStatus)) throw new Error(`Expected ${expectedStatus}, got ${JSON.stringify(result)}`);
console.log(JSON.stringify({version,results:result,invocations}));
