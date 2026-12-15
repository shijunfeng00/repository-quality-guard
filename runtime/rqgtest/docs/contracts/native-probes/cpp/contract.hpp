#pragma once
#include <tuple>
#include <type_traits>
#include <utility>
#include <vector>

// Contract probe only: not the production C++ SDK.
namespace rqgtest_probe {
template <typename Derived, typename Result, typename... Args>
struct TestCase {
    static_assert(!std::is_void<Result>::value, "Outcome must be observable");
    static std::vector<bool> run(Derived& c) {
        // Delay checks until concrete Derived is complete; reject incorrect API at compile-time.
        static_assert(std::is_same<decltype(c.get_enterpoint()), Result(*)(Args...)>::value,
                      "entrypoint must be a typed production function pointer");
        static_assert(std::is_same<decltype(c.get_input_data()), std::vector<std::tuple<Args...>>>::value,
                      "inputs must be tuples of the declared arguments");
        static_assert(std::is_same<decltype(c.get_output_data()), std::vector<Result>>::value,
                      "expected outputs must match declared return type");
        static_assert(std::is_same<decltype(c.equals(std::declval<Result>(), std::declval<Result>())), bool>::value,
                      "Oracle must return bool");
        auto entry = c.get_enterpoint();
        auto inputs = c.get_input_data();
        auto outputs = c.get_output_data();
        if(inputs.empty() || inputs.size()!=outputs.size()) return {};
        std::vector<bool> results;
        for(std::size_t i=0;i<inputs.size();++i) {
            results.push_back(c.equals(outputs[i],std::apply(entry,inputs[i])));
        }
        return results;
    }
};
}  // namespace rqgtest_probe
