#include <rqgtest/testcase.hpp>
#include <tuple>
#include <vector>
struct Leaf;
struct Layer : rqgtest::TestCase<Leaf,int,int> {};
struct Leaf final: Layer{
  auto get_enterpoint()->int(*)(int){return nullptr;}
  auto get_input_data()->std::vector<std::tuple<int>>{return {{1}};}
  auto get_output_data()->std::vector<int>{return {2};}
  bool equals(int a,int b){return a==b;}
};
int main(){Leaf c;c.validate(c);}
