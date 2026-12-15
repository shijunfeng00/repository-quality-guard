#include <rqgtest/testcase.hpp>
#include "public.h"
#include <cassert>
#include <tuple>
#include <vector>

struct ArithmeticCase final : rqgtest::TestCase<ArithmeticCase,int,int> {
    int (*entry)(int);
    explicit ArithmeticCase(int (*func)(int)) : entry(func) {}
    auto get_enterpoint() -> int (*)(int) { return entry; }
    auto get_input_data() -> std::vector<std::tuple<int>> { return {{0},{2},{-3}}; }
    auto get_output_data() -> std::vector<int> { return {1,3,-2}; }
    bool equals(int expected,int actual) { return expected==actual; }
};
int main() {
    const auto evaluate = [](int (*production)(int), rqgtest::Status want) {
        ArithmeticCase c(production);
        const auto ledger = c.run_results(c);
        assert(ledger.size()==3);
        for (const auto& item : ledger) assert(item.status == want);
    };
    evaluate(add_one, rqgtest::Status::PASS);
    evaluate(add_one_broken, rqgtest::Status::FAIL);
    evaluate(add_one_refactored, rqgtest::Status::PASS);
    return 0;
}
