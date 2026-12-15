#include <rqgtest/testcase.hpp>
#include <vector>
#include <tuple>
struct Missing final:rqgtest::TestCase<Missing,int,int>{
 auto get_enterpoint()->int(*)(int){return nullptr;}
 auto get_input_data()->std::vector<std::tuple<int>>{return {{1}};}
 bool equals(int a,int b){return a==b;}
};
int main(){Missing c;c.validate(c);}
