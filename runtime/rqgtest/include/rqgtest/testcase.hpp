#pragma once
#include <cstddef>
#include <exception>
#include <optional>
#include <variant>
#include <stdexcept>
#include <string>
#include <tuple>
#include <type_traits>
#include <utility>
#include <vector>

namespace rqgtest {
// Result records are value types. No C FFI, reflection, heap-owned runner or
// vtable is needed for dispatching user production functions.
enum class Status { PASS, FAIL, INVALID };
struct SampleResult { std::size_t index; Status status; std::string detail; };

inline std::vector<SampleResult> invalid_batch(const char* reason) {
    return {{0, Status::INVALID, reason}};
}

// An opt-in expected result representation can express return OR exception
// without another public Case root, an extra abstract method or type erasure.
// Ordinary Output keeps its existing four-method contract unchanged.
template<typename Expected>
struct Observation {
    using returned_type = Expected;
    static constexpr bool handles_exceptions = false;
    static Expected returned(Expected value) { return value; }
};
template<typename T>
struct Observation<std::variant<T, std::exception_ptr>> {
    using returned_type = T;
    static constexpr bool handles_exceptions = true;
    using expected_type = std::variant<T, std::exception_ptr>;
    static expected_type returned(T value) { return expected_type{std::in_place_index<0>, std::move(value)}; }
    static expected_type threw(std::exception_ptr error) {
        return expected_type{std::in_place_index<1>, std::move(error)};
    }
};

template<typename Case, typename Expected>
void compare_observation(Case& c, const Expected& expected, Expected& actual,
                         std::size_t index, std::vector<SampleResult>& results) {
    try {
        const bool matched = c.equals(expected, actual);
        results.push_back({index, matched ? Status::PASS : Status::FAIL,
                           matched ? "" : "oracle mismatch"});
    } catch (...) {
        results.push_back({index, Status::INVALID, "oracle threw"});
    }
}

template <typename Derived, typename Output, typename... Args>
struct TestCase {
private:
    TestCase() = default;
    friend Derived;
public:
    static_assert(!std::is_void<Output>::value, "output must be observable");
    static void validate(Derived& c) {
        static_assert(std::is_final<Derived>::value, "Case must be a final direct leaf");
        static_assert(std::is_same<decltype(c.get_enterpoint()), typename Observation<Output>::returned_type (*)(Args...)>::value,
                      "production entrypoint must match Case signature");
        static_assert(std::is_same<decltype(c.get_input_data()), std::vector<std::tuple<Args...>>>::value,
                      "input tuples must match Case signature");
        static_assert(std::is_same<decltype(c.get_output_data()), std::vector<Output>>::value,
                      "expected outputs must match Case output");
        static_assert(std::is_same<decltype(c.equals(std::declval<Output>(),std::declval<Output>())), bool>::value,
                      "Oracle must return bool");
        (void)c;
    }
    static std::vector<SampleResult> run_results(Derived& c, std::size_t max_samples = 10000) {
        validate(c);
        if (max_samples == 0) return invalid_batch("max_samples must be positive");
        auto entry = c.get_enterpoint();
        if (!entry) return invalid_batch("null production entrypoint");
        auto inputs = c.get_input_data();
        auto expect = c.get_output_data();
        if (inputs.empty() || inputs.size() != expect.size())
            return invalid_batch("nonempty aligned inputs and expected outputs required");
        std::vector<SampleResult> results;
        for (std::size_t i = 0; i < inputs.size(); ++i) {
            if (i == max_samples) {
                results.push_back({i, Status::INVALID, "max_samples exceeded"});
                break;
            }
            std::optional<Output> actual;
            std::exception_ptr production_error;
            try {
                actual.emplace(Observation<Output>::returned(std::apply(entry, inputs[i])));
            } catch (...) {
                production_error = std::current_exception();
            }
            if (production_error) {
                if constexpr (Observation<Output>::handles_exceptions) {
                    actual.emplace(Observation<Output>::threw(production_error));
                } else {
                    results.push_back({i, Status::FAIL, "unexpected production exception"});
                    continue;
                }
            }
            const Output expected_value = expect[i];
            compare_observation(c, expected_value, *actual, i, results);
        }
        return results;
    }
    // Compatibility with prototype call sites; records should be preferred.
    static std::vector<bool> run(Derived& c) {
        auto ledger = run_results(c);
        std::vector<bool> results;
        for (auto const& sample : ledger) results.push_back(sample.status == Status::PASS);
        return results;
    }
};

template<typename Receiver,typename Input,typename Output>
struct StateStep {
    Output (*method)(Receiver&, Input);
    Input input;
};
template<typename Derived, typename Receiver, typename Input, typename Output>
struct StatefulTestCase {
private:
    StatefulTestCase() = default;
    friend Derived;
public:
    static void validate(Derived& c) {
        static_assert(std::is_final<Derived>::value, "StatefulCase must be a final direct leaf");
        static_assert(std::is_same<decltype(c.get_enterpoint()), Receiver (*)()>::value,
                      "stateful entrypoint must be a receiver factory");
        static_assert(std::is_same<decltype(c.get_input_data()),
            std::vector<StateStep<Receiver, Input, typename Observation<Output>::returned_type>>>::value,
                      "stateful input must carry typed operations");
        static_assert(std::is_same<decltype(c.get_output_data()),std::vector<Output>>::value,
                      "stateful expectations must match output");
        static_assert(std::is_same<decltype(c.equals(std::declval<Output>(),std::declval<Output>())),bool>::value,
                      "stateful Oracle must return bool");
        (void)c;
    }
    static std::vector<SampleResult> run_results(Derived& c, std::size_t max_samples = 10000) {
        validate(c);
        if (max_samples == 0) return invalid_batch("max_samples must be positive");
        auto factory = c.get_enterpoint();
        if (!factory) return invalid_batch("null stateful factory");
        auto steps = c.get_input_data();
        auto expect = c.get_output_data();
        if (steps.empty() || steps.size() != expect.size())
            return invalid_batch("nonempty aligned stateful inputs and expected outputs required");
        // Receiver is constructed once and destroyed by RAII, including after an Oracle exception.
        try {
            Receiver receiver = factory();
            std::vector<SampleResult> results;
            for (std::size_t i = 0; i < steps.size(); ++i) {
                if (i == max_samples) {
                    results.push_back({i, Status::INVALID, "max_samples exceeded"});
                    break;
                }
                if (!steps[i].method) {
                    results.push_back({i, Status::INVALID, "null stateful method"});
                    continue;
                }
                std::optional<Output> actual;
                std::exception_ptr production_error;
                try {
                    actual.emplace(Observation<Output>::returned(
                        steps[i].method(receiver, steps[i].input)));
                } catch (...) {
                    production_error = std::current_exception();
                }
                if (production_error) {
                    if constexpr (Observation<Output>::handles_exceptions) {
                        actual.emplace(Observation<Output>::threw(production_error));
                    } else {
                        results.push_back({i, Status::FAIL, "unexpected stateful exception"});
                        continue;
                    }
                }
                const Output expected_value = expect[i];
                compare_observation(c, expected_value, *actual, i, results);
            }
            return results;
        } catch (...) {
            return invalid_batch("stateful receiver construction threw");
        }
    }
    static std::vector<bool> run(Derived& c) {
        auto ledger = run_results(c);
        std::vector<bool> results;
        for (auto const& sample : ledger) results.push_back(sample.status == Status::PASS);
        return results;
    }
};
}
