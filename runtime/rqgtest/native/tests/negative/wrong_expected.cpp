#include <rqgtest/testcase.hpp>
#include <vector>
#include <tuple>
struct Bad final:rqgtest::TestCase<Bad,int,int>{
 auto get_enterpoint()->int(*)(int){return nullptr;}
 auto get_input_data()->std::vector<std::tuple<int>>{return {{1}};}
 auto get_output_data()->std::vector<double>{return {2.0};}
 bool equals(int a,int b){return a==b;}
};
int main(){Bad b;b.validate(b);}
