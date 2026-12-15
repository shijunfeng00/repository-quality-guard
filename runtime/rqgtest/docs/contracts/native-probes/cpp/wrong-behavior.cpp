#include "contract.hpp"
#include <cassert>
#include <iostream>
int add(int, int) { return 0; }
struct Broken : rqgtest_probe::TestCase<Broken,int,int,int> {
    auto get_enterpoint(){ return &add; }
    auto get_input_data(){return std::vector<std::tuple<int,int>>{{2,3},{-2,1}};}
    auto get_output_data(){return std::vector<int>{5,-1};}
    bool equals(int expected,int actual){return expected==actual;}
};
int main(){Broken c; const auto r=Broken::run(c); assert(r.size()==2 && !r[0] && !r[1]); std::cout << "CPP observed expected FAIL 2/2\n";}
