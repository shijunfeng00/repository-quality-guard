#include <rqgtest/testcase.hpp>
#include <cassert>
#include <memory>
#include <stdexcept>
using rqgtest::Status;
static int calls = 0;
static int add(int a) { ++calls; if(a==2) throw std::runtime_error("target"); return a+1; }
struct Case final:rqgtest::TestCase<Case,int,int> {
  auto get_enterpoint()->int(*)(int) {return &add;}
  auto get_input_data()->std::vector<std::tuple<int>> {return {{1},{2},{3},{4}};}
  auto get_output_data()->std::vector<int> {return {2,3,4,0};}
  bool equals(int expected, int actual) {if(actual==4) throw std::runtime_error("oracle"); return expected==actual;}
};
struct State {static int destroyed; int v=0; ~State(){++destroyed;}};
int State::destroyed=0;
static State factory(){return {};}
static int step(State& s, int v){if(v==2)throw std::runtime_error("step"); s.v+=v;return s.v;}
struct SCase final:rqgtest::StatefulTestCase<SCase,State,int,int>{
 auto get_enterpoint()->State(*)(){return &factory;}
 auto get_input_data()->std::vector<rqgtest::StateStep<State,int,int>>{return {{step,1},{step,2},{step,3},{step,4}};}
 auto get_output_data()->std::vector<int>{return {1,2,4,0};}
 bool equals(int e,int a){ if(a==4)throw std::runtime_error("oracle");return e==a;}
};
int main(){
 Case c;
 auto r=c.run_results(c);
 assert(r.size()==4&&calls==4);
 assert(r[0].status==Status::PASS);
 assert(r[1].status==Status::FAIL&&r[1].detail=="unexpected production exception");
 assert(r[2].status==Status::INVALID&&r[2].detail=="oracle threw");
 assert(r[3].status==Status::FAIL);
 calls=0; auto limited=c.run_results(c,2);
 assert(calls==2 && limited.size()==3 && limited[2].status==Status::INVALID);
 auto badlimit=c.run_results(c,0);assert(badlimit.size()==1&&badlimit[0].status==Status::INVALID);
 SCase s; auto state=s.run_results(s);
 assert(state.size()==4 && state[0].status==Status::PASS && state[1].status==Status::FAIL);
 assert(state[2].status==Status::INVALID && state[3].status==Status::FAIL);
 assert(State::destroyed==1);
 auto small=s.run_results(s,1);assert(small.size()==2&&small[1].status==Status::INVALID);
 assert(State::destroyed==2);
}
