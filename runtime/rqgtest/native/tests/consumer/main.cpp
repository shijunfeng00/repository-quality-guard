#include <rqgtest/testcase.hpp>
#include <tuple>
#include <vector>
static int add(int x) {return x+1;}
struct C final:rqgtest::TestCase<C,int,int>{
 auto get_enterpoint()->int(*)(int){return add;}
 auto get_input_data()->std::vector<std::tuple<int>>{return {{1}};}
 auto get_output_data()->std::vector<int>{return {2};}
 bool equals(int a,int b){return a==b;}
};
int main(){C c;auto r=c.run(c);return (r.size()==1&&r[0])?0:1;}
