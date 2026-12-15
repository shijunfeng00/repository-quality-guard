#include "contract.hpp"
#include <cassert>
#include <iostream>
#ifdef RQGTEST_REFACTOR
int add(int a,int b) { return a + b; }
#else
int private_helper(int v) { return v * 2; }
int add(int a, int b) { return private_helper(a+b)/2; }
#endif
struct Good : rqgtest_probe::TestCase<Good, int, int, int> {
    auto get_enterpoint() { return &add; }
    auto get_input_data() { return std::vector<std::tuple<int,int>>{{2,3},{-2,1}}; }
    auto get_output_data() { return std::vector<int>{5,-1}; }
    bool equals(int expected, int actual) { return expected==actual; }
};
int main() {
    Good test;
    const auto result = Good::run(test);
    assert(result.size()==2 && result[0] && result[1]);
    std::cout << "CPP PASS 2/2\n";
}
