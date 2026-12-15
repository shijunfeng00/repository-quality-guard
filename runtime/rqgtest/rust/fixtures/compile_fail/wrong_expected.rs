use rqgtest::{Expected,TestCase};
struct Wrong;
impl TestCase for Wrong {
 type Input=i32; type Actual=i32; type Expected=i32; type Error=();
 type Entrypoint=fn(i32)->Result<i32,()>;
 fn get_enterpoint(&self)->Self::Entrypoint{|x|Ok(x)}
 fn get_input_data(&self)->Vec<i32>{vec![1]}
 fn get_output_data(&self)->Vec<Expected<String>>{vec![Expected::Return("1".to_owned())]}
 fn equals(&self,e:&i32,a:&i32)->bool{e==a}
}
fn main() {}
