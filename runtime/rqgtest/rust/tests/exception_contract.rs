use rqgtest::{Expected, StateStep, StatefulTestCase, Status, TestCase, run_case, run_stateful_case};

struct Fallible;
impl TestCase for Fallible {
    type Input = usize;
    type Actual = usize;
    type Expected = usize;
    type Error = &'static str;
    type Entrypoint = fn(usize) -> Result<usize, &'static str>;
    fn get_enterpoint(&self) -> Self::Entrypoint { |x| if x == 0 { Err("not_found") } else { Ok(x+1) } }
    fn get_input_data(&self) -> Vec<usize> { vec![0,1,2] }
    fn get_output_data(&self) -> Vec<Expected<usize>> { vec![Expected::Error("\"not_found\"".into()),Expected::Return(2),Expected::Return(3)] }
    fn equals(&self,e:&usize,a:&usize) -> bool { e==a }
}
#[test] fn expected_errors_distinguishable() {
 let report=run_case(&Fallible, 5); assert_eq!(report.status,Status::Pass); assert_eq!(report.samples.len(),3);
}
struct Panicky;
impl TestCase for Panicky {
    type Input=usize; type Actual=usize; type Expected=usize; type Error=();
    type Entrypoint=fn(usize)->Result<usize,()>;
    fn get_enterpoint(&self)->Self::Entrypoint { |x| { if x==1 { panic!("production panic") } else { Ok(x) } } }
    fn get_input_data(&self)->Vec<usize> { vec![0,1,2] }
    fn get_output_data(&self)->Vec<Expected<usize>> { vec![Expected::Return(0),Expected::Return(1),Expected::Return(2)] }
    fn equals(&self,e:&usize,a:&usize)->bool { e==a }
}
#[test] fn panic_invalid_preserves_prior_and_next() {
 let report=run_case(&Panicky,3); assert_eq!(report.status,Status::Invalid);
 assert_eq!(report.samples.iter().map(|s|s.status).collect::<Vec<_>>(),vec![Status::Pass,Status::Invalid,Status::Pass]);
}
struct Step(isize);
impl StateStep<isize,isize,()> for Step {
 fn apply(&self,production:&mut isize)->Result<isize,()> { if self.0==13 {panic!("bad step");} *production+=self.0; Ok(*production) }
}
struct StatefulPanics;
impl StatefulTestCase for StatefulPanics {
 type Production=isize; type Step=Step; type Actual=isize; type Expected=isize; type Error=();
 fn get_enterpoint(&self)->isize {0}
 fn get_input_data(&self)->Vec<Step>{vec![Step(2),Step(13),Step(3)]}
 fn get_output_data(&self)->Vec<Expected<isize>>{vec![Expected::Return(2),Expected::Return(999),Expected::Return(5)]}
 fn equals(&self,e:&isize,a:&isize)->bool {e==a}
}
#[test] fn state_survives_step_panic() {
 let report=run_stateful_case(&StatefulPanics,3);
 assert_eq!(report.samples.iter().map(|s|s.status).collect::<Vec<_>>(),vec![Status::Pass,Status::Invalid,Status::Pass]);
}

use std::sync::atomic::{AtomicUsize, Ordering};
static RELEASES: AtomicUsize = AtomicUsize::new(0);
struct Tracked(i32);
impl Drop for Tracked { fn drop(&mut self) { RELEASES.fetch_add(1, Ordering::SeqCst); } }
struct Modify;
impl StateStep<Tracked,i32,()> for Modify {
 fn apply(&self,prod:&mut Tracked)->Result<i32,()> {prod.0+=1; Ok(prod.0)}
}
struct Managed;
impl StatefulTestCase for Managed {
 type Production=Tracked; type Step=Modify; type Actual=i32; type Expected=i32; type Error=();
 fn get_enterpoint(&self)->Tracked{Tracked(0)}
 fn get_input_data(&self)->Vec<Modify>{vec![Modify,Modify]}
 fn get_output_data(&self)->Vec<Expected<i32>>{vec![Expected::Return(1),Expected::Return(2)]}
 fn equals(&self,e:&i32,a:&i32)->bool{e==a}
}
#[test] fn drop_stateful_production_on_sample_limit() {
 let before=RELEASES.load(Ordering::SeqCst);
 let report=run_stateful_case(&Managed,1);
 assert_eq!(report.status,Status::Invalid);
 assert_eq!(report.samples.len(),1);
 assert_eq!(RELEASES.load(Ordering::SeqCst),before+1);
}
