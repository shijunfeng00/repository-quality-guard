use rqgtest::{Expected, TestCase, run_case, to_result_v1};
#[path = "cohort/production.rs"] mod production;

struct AddCase;
impl TestCase for AddCase {
    type Input = i32;
    type Actual = i32;
    type Expected = i32;
    type Error = &'static str;
    type Entrypoint = fn(i32) -> Result<i32, &'static str>;
    fn get_enterpoint(&self) -> Self::Entrypoint { |n| Ok(production::add(n)) }
    fn get_input_data(&self) -> Vec<Self::Input> { vec![1,2,3] }
    fn get_output_data(&self) -> Vec<Expected<Self::Expected>> {
        vec![Expected::Return(2),Expected::Return(3),Expected::Return(4)]
    }
    fn equals(&self, expected: &i32, actual: &i32) -> bool { expected == actual }
}
fn main() {
    let source=concat!(env!("CARGO_MANIFEST_DIR"), "/examples/cohort/production.rs");
    let report=run_case(&AddCase, 10);
    println!("{}",to_result_v1(&report,"cohort","production.add",&[source]).unwrap());
}
