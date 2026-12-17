import { ITestCase, TestCase, TestUnit } from '../../dist/index.js';
class Good extends TestCase {
 get_enterpoint(){return x=>x;}
 get_input_data(){return [[3]];}
 get_output_data(){return [3];}
 equals(e,a){return e===a;}
}
class Parent extends Good {}
class IllegalDirect extends ITestCase {
 get_enterpoint(){return x=>x;}
 get_input_data(){return [[3]];}
 get_output_data(){return [3];}
 equals(e,a){return e===a;}
}
class BogusOracle extends Good { equals(){return 'true';} }
class Empty extends Good { get_input_data(){return [];}}
for(const Illegal of [Parent,IllegalDirect,BogusOracle,Empty]) {
  let caught=false;
  try { new Illegal(); } catch(e){ caught= e instanceof TypeError && /directly extend/.test(e.message); }
  if (!caught) throw new Error('Illegal Case was accepted: '+Illegal.name);
}
let invocations=0;
// The indirect Case is rejected before invocation; a *direct* bad Oracle is INVALID.
class InvalidOracle extends TestCase {
 get_enterpoint(){return x=>{invocations++;return x;}}
 get_input_data(){return [[3]];}
 get_output_data(){return [3];}
 equals(){return 'true';}
}
const invalid=await TestUnit.run(new InvalidOracle(),'invalid');
if (invocations!==1 || invalid[0]?.status!=='INVALID')throw new Error('Oracle not flagged INVALID');
let badEmpty=false;
// Empty itself is indirect; use a direct subclass to verify zero-sample rejection.
class EmptyDirect extends TestCase {
 get_enterpoint(){return x=>x;}
 get_input_data(){return [];}
 get_output_data(){return [];}
 equals(e,a){return e===a;}
}
try { await TestUnit.run(new EmptyDirect(),'empty'); } catch(e){badEmpty=/Nonempty/.test(e.message);}
if(!badEmpty)throw new Error('Zero-sample Case falsely accepted');
console.log('RUNTIME NEGATIVES PASS: direct-leaf, no direct ITestCase, INVALID Oracle, zero samples');
