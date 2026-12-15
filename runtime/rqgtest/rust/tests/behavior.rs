use rqgtest::{Batch, Expected, StateStep, StatefulTestCase, Status, TestCase, run_case, run_stateful_case};

struct Plus { actual_offset: i32, expected: Vec<Expected<i32>>, explode_oracle: bool }
impl TestCase for Plus {
    type Input = (i32,i32);
    type Actual = i32;
    type Expected = i32;
    type Error = &'static str;
    type Entrypoint = Box<dyn FnMut((i32,i32)) -> Result<i32, &'static str>>;
    fn get_enterpoint(&self) -> Self::Entrypoint { let offset=self.actual_offset; Box::new(move |(x,y)| Ok(x+y+offset)) }
    fn get_input_data(&self) -> Vec<Self::Input> { vec![(2,3),(3,4)] }
    fn get_output_data(&self) -> Vec<Expected<i32>> { self.expected.clone() }
    fn equals(&self, expected:&i32, actual:&i32) -> bool { if self.explode_oracle { panic!("oracle bug") }; expected == actual }
}
struct Delta(i32);
impl StateStep<i32,i32,&'static str> for Delta { fn apply(&self, production: &mut i32) -> Result<i32,&'static str> { *production+=self.0; Ok(*production) } }
struct Counter;
impl StatefulTestCase for Counter {
    type Production = i32;
    type Step = Delta;
    type Actual = i32;
    type Expected = i32;
    type Error = &'static str;
    fn get_enterpoint(&self) -> Self::Production { 0 }
    fn get_input_data(&self) -> Vec<Self::Step> { vec![Delta(2),Delta(3),Delta(1)] }
    fn get_output_data(&self) -> Vec<Expected<i32>> { vec![Expected::Return(2),Expected::Return(5),Expected::Return(6)] }
    fn equals(&self, expected: &i32, actual: &i32) -> bool { expected == actual }
}
#[test] fn normal_production_oracle() {
 let case=Plus {actual_offset:0,expected:vec![Expected::Return(5), Expected::Return(7)], explode_oracle:false};
 let b=run_case(&case,10); assert_eq!(b.status,Status::Pass); assert_eq!(b.samples.len(),2);
}
#[test] fn mutation_sensitive() {
 let case=Plus {actual_offset:1,expected:vec![Expected::Return(5), Expected::Return(7)], explode_oracle:false};
 let b=run_case(&case,10); assert_eq!(b.status,Status::Fail); assert_eq!(b.samples.len(),2);
}
#[test] fn oracle_panics_invalid() {
 let case=Plus {actual_offset:0,expected:vec![Expected::Return(5), Expected::Return(7)], explode_oracle:true};
 assert_eq!(run_case(&case,10).status,Status::Invalid);
}
#[test] fn state_persists() {
 let b=run_stateful_case(&Counter,10); assert_eq!(b.status,Status::Pass); assert_eq!(b.samples.len(),3);
}
#[test] fn state_sample_limit_preserves_ledger() {
 let b=run_stateful_case(&Counter,2); assert_eq!(b.status,Status::Invalid); assert_eq!(b.samples.len(),2);
}
#[test] fn input_mismatch_invalid() {
 let case=Plus { actual_offset:0,expected:vec![Expected::Return(5)],explode_oracle:false};
 let b:Batch=run_case(&case,10); assert_eq!(b.status,Status::Invalid); assert!(b.samples.is_empty());
}

struct RefactoredPlus;
impl TestCase for RefactoredPlus {
    type Input = (i32,i32);
    type Actual = i32;
    type Expected = i32;
    type Error = &'static str;
    type Entrypoint = Box<dyn FnMut((i32,i32)) -> Result<i32,&'static str>>;
    fn get_enterpoint(&self) -> Self::Entrypoint {
        Box::new(|(a,b)| { let intermediate = a - (-b); Ok(intermediate) })
    }
    fn get_input_data(&self) -> Vec<Self::Input> { vec![(2,3),(3,4)] }
    fn get_output_data(&self) -> Vec<Expected<i32>> { vec![Expected::Return(5),Expected::Return(7)] }
    fn equals(&self, expected:&i32,actual:&i32)->bool { expected==actual }
}
#[test] fn equivalent_internal_refactor_preserves_public_outcomes() {
    let original=Plus { actual_offset:0,expected:vec![Expected::Return(5),Expected::Return(7)],explode_oracle:false };
    let refactored=RefactoredPlus;
    let original_results=run_case(&original,10);
    let changed_results=run_case(&refactored,10);
    assert_eq!(original_results.status,Status::Pass);
    assert_eq!(changed_results.status,Status::Pass);
    assert_eq!(original_results.samples.len(),changed_results.samples.len());
}
