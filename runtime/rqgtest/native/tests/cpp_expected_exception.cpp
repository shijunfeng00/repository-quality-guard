#include <rqgtest/testcase.hpp>
#include <cassert>
#include <stdexcept>
#include <string>
#include <variant>

using Observed = std::variant<int, std::exception_ptr>;
static int public_operation(int value) {
    if (value == 2) throw std::runtime_error("known");
    if (value == 4) throw std::logic_error("different");
    return value * 10;
}
static bool equal_observations(const Observed& expected, const Observed& actual) {
    if (expected.index() != actual.index()) return false;
    if (std::holds_alternative<int>(expected)) return std::get<int>(expected) == std::get<int>(actual);
    try { std::rethrow_exception(std::get<std::exception_ptr>(actual)); }
    catch (const std::runtime_error& error) { return std::string(error.what()) == "known"; }
    catch (...) { return false; }
}
struct ExpectedCase final : rqgtest::TestCase<ExpectedCase, Observed, int> {
    auto get_enterpoint() -> int (*)(int) { return &public_operation; }
    auto get_input_data() -> std::vector<std::tuple<int>> { return {{1}, {2}, {3}, {4}}; }
    auto get_output_data() -> std::vector<Observed> {
        return {Observed{10}, Observed{std::make_exception_ptr(std::runtime_error("known"))},
                Observed{31}, Observed{std::make_exception_ptr(std::runtime_error("known"))}};
    }
    bool equals(const Observed& expected, const Observed& actual) { return equal_observations(expected, actual); }
};
struct Counter { int value = 0; };
static Counter create_counter() { return {}; }
static int step(Counter& receiver, int value) { return public_operation(value) + (receiver.value += 1); }
struct ExpectedStateCase final : rqgtest::StatefulTestCase<ExpectedStateCase, Counter, int, Observed> {
    auto get_enterpoint() -> Counter (*)() { return &create_counter; }
    auto get_input_data() -> std::vector<rqgtest::StateStep<Counter,int,int>> {
        return {{&step,1},{&step,2},{&step,3}};
    }
    auto get_output_data() -> std::vector<Observed> {
        return {Observed{11},Observed{std::make_exception_ptr(std::runtime_error("known"))},Observed{32}};
    }
    bool equals(const Observed& expected, const Observed& actual) { return equal_observations(expected, actual); }
};
int main() {
    ExpectedCase c;
    auto samples = c.run_results(c);
    assert(samples.size() == 4);
    assert(samples[0].status == rqgtest::Status::PASS);
    assert(samples[1].status == rqgtest::Status::PASS);
    assert(samples[2].status == rqgtest::Status::FAIL);
    assert(samples[3].status == rqgtest::Status::FAIL);
    ExpectedStateCase s;
    auto state = s.run_results(s);
    assert(state.size() == 3);
    assert(state[0].status == rqgtest::Status::PASS);
    assert(state[1].status == rqgtest::Status::PASS);
    assert(state[2].status == rqgtest::Status::PASS);
}
