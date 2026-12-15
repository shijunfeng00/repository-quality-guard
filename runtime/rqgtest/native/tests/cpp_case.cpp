#include <rqgtest/testcase.hpp>
#include "public.h"
#include <tuple>
#include <vector>
struct AddCase final:rqgtest::TestCase<AddCase,int,int>{
 auto get_enterpoint()->int(*)(int){return &add_one;}
 auto get_input_data()->std::vector<std::tuple<int>>{return {{1},{2}};}
 auto get_output_data()->std::vector<int>{return {2,3};}
 bool equals(int a,int b){return a==b;}
};
struct Counter{int x=0;};
static Counter make_counter(){return {};}
static int push(Counter& c,int input){c.x+=input;return c.x;}
struct CounterCase final:rqgtest::StatefulTestCase<CounterCase,Counter,int,int>{
 auto get_enterpoint()->Counter(*)(){return &make_counter;}
 auto get_input_data()->std::vector<rqgtest::StateStep<Counter,int,int>>{return {{push,1},{push,2}};}
 auto get_output_data()->std::vector<int>{return {1,3};}
 bool equals(int a,int b){return a==b;}
};
int main(){
  AddCase c;auto normal=c.run(c);if(normal.size()!=2||!normal[0]||!normal[1])return 1;
  CounterCase s;auto state=s.run(s);if(state.size()!=2||!state[0]||!state[1])return 2;
  return 0;
}
