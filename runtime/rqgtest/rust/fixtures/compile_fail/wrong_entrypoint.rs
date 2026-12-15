use rqgtest::{Expected,TestCase};
struct Wrong;
impl TestCase for Wrong {
 type Input=i32; type Actual=i32; type Expected=i32; type Error=();
 type Entrypoint=fn(String)->Result<i32,()>;
 fn get_enterpoint(&self)->Self::Entrypoint{|_|Ok(0)}
 fn get_input_data(&self)->Vec<i32>{vec![1]}
 fn get_output_data(&self)->Vec<Expected<i32>>{vec![Expected::Return(1)]}
 fn equals(&self,e:&i32,a:&i32)->bool{e==a}
}
fn main() {}
