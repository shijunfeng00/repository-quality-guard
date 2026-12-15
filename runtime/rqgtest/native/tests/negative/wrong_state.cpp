#include <rqgtest/testcase.hpp>
#include <vector>
struct S{};
struct Bad final:rqgtest::StatefulTestCase<Bad,S,int,int>{
 auto get_enterpoint()->S(*)(){return nullptr;}
 auto get_input_data()->std::vector<int>{return {1};}
 auto get_output_data()->std::vector<int>{return {1};}
 bool equals(int a,int b){return a==b;}
};
int main(){Bad b;b.validate(b);}
