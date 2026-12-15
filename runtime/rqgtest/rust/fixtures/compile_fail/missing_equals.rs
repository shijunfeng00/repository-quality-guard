use rqgtest::{Expected,TestCase};
struct Incomplete;
impl TestCase for Incomplete {
 type Input=i32; type Actual=i32; type Expected=i32; type Error=();
 type Entrypoint=fn(i32)->Result<i32,()>;
 fn get_enterpoint(&self)->Self::Entrypoint{|x|Ok(x)}
 fn get_input_data(&self)->Vec<i32>{vec![1]}
 fn get_output_data(&self)->Vec<Expected<i32>>{vec![Expected::Return(1)]}
}
fn main() {}
