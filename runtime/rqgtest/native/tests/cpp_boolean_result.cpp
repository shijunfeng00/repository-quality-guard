#include <rqgtest/testcase.hpp>
#include <tuple>
#include <vector>

static bool is_positive(int n) { return n > 0; }
struct BooleanCase final: rqgtest::TestCase<BooleanCase, bool, int> {
    auto get_enterpoint() -> bool (*)(int) { return &is_positive; }
    auto get_input_data() -> std::vector<std::tuple<int>> { return {{3}, {0}, {-1}}; }
    auto get_output_data() -> std::vector<bool> { return {true, false, false}; }
    bool equals(bool expected, bool actual) { return expected == actual; }
};
struct Counter { int value = 0; };
static Counter init_counter() { return {}; }
static bool add_positive(Counter& state, int input) {
    state.value += input;
    return state.value > 0;
}
struct BooleanStatefulCase final:
    rqgtest::StatefulTestCase<BooleanStatefulCase, Counter, int, bool> {
    auto get_enterpoint() -> Counter (*)() { return &init_counter; }
    auto get_input_data() -> std::vector<rqgtest::StateStep<Counter, int, bool>> {
        return {{&add_positive, 3}, {&add_positive, -3}, {&add_positive, -1}};
    }
    auto get_output_data() -> std::vector<bool> { return {true, false, false}; }
    bool equals(bool expected, bool actual) { return expected == actual; }
};
int main() {
    BooleanCase ordinary;
    BooleanStatefulCase stateful;
    const auto a = BooleanCase::run_results(ordinary);
    const auto b = BooleanStatefulCase::run_results(stateful);
    if (a.size() != 3 || b.size() != 3) return 1;
    for (const auto& item : a) if (item.status != rqgtest::Status::PASS) return 2;
    for (const auto& item : b) if (item.status != rqgtest::Status::PASS) return 3;
    return 0;
}
