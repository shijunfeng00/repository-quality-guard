#include <rqgtest/testcase.hpp>
#include <tuple>
#include <vector>
struct NotFinal : rqgtest::TestCase<NotFinal,int,int>{
  auto get_enterpoint()->int(*)(int){return nullptr;}
  auto get_input_data()->std::vector<std::tuple<int>>{return {{1}};}
  auto get_output_data()->std::vector<int>{return {2};}
  bool equals(int a,int b){return a==b;}
};
int main(){NotFinal c;c.validate(c);}
