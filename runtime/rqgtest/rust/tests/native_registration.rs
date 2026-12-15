use rqgtest::{Expected, TestCase, StatefulTestCase, StateStep, rqgtest_case, rqgtest_stateful_case};
struct Case;
impl TestCase for Case {
 type Input=u32; type Actual=u32; type Expected=u32; type Error=();
 type Entrypoint=fn(u32)->Result<u32,()>;
 fn get_enterpoint(&self)->Self::Entrypoint { |i| Ok(i*3) }
 fn get_input_data(&self)->Vec<u32>{vec![1,2]}
 fn get_output_data(&self)->Vec<Expected<u32>>{vec![Expected::Return(3),Expected::Return(6)]}
 fn equals(&self,e:&u32,a:&u32)->bool{e==a}
}
struct Step(u32);
impl StateStep<u32,u32,()> for Step {fn apply(&self,prod:&mut u32)->Result<u32,()>{*prod+=self.0;Ok(*prod)}}
struct Stateful;
impl StatefulTestCase for Stateful {
 type Production=u32; type Step=Step; type Actual=u32; type Expected=u32; type Error=();
 fn get_enterpoint(&self)->u32{0}
 fn get_input_data(&self)->Vec<Step>{vec![Step(2),Step(3)]}
 fn get_output_data(&self)->Vec<Expected<u32>>{vec![Expected::Return(2),Expected::Return(5)]}
 fn equals(&self,e:&u32,a:&u32)->bool{e==a}
}
rqgtest_case!(rqgtest_normal_case, Case);
rqgtest_stateful_case!(rqgtest_stateful_case, Stateful);
// Native libtest has additional crate tests. They do not produce rqgtest ledger entries.
#[test] fn native_framework_sanity_not_a_case() { assert_eq!(2+2,4); }
