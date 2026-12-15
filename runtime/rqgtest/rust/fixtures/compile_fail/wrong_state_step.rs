use rqgtest::{Expected,StatefulTestCase};
struct WrongStep;
impl StatefulTestCase for WrongStep {
 type Production=i32; type Step=String; type Actual=i32; type Expected=i32; type Error=();
 fn get_enterpoint(&self)->i32{0}
 fn get_input_data(&self)->Vec<String>{vec!["x".into()]}
 fn get_output_data(&self)->Vec<Expected<i32>>{vec![Expected::Return(1)]}
 fn equals(&self,e:&i32,a:&i32)->bool{e==a}
}
fn main() {}
