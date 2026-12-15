# C++17 · 最小 Case

模板/CRTP 在编译期约束签名，无虚派发和跨语言 FFI。

```cpp
#include <rqgtest/testcase.hpp>
#include <tuple>
#include <vector>

int add_one(int);  // 正式生产 API
struct AddCase final : rqgtest::TestCase<AddCase, int, int> {
    auto get_enterpoint() -> int (*)(int) { return &add_one; }
    auto get_input_data() -> std::vector<std::tuple<int>> { return {{1}, {2}}; }
    auto get_output_data() -> std::vector<int> { return {2, 3}; }
    bool equals(int expected, int actual) { return expected == actual; }
};

int main() {
    AddCase c;
    const auto result = c.run_results(c);
    return result.size() == 2 && result[0].status == rqgtest::Status::PASS
           && result[1].status == rqgtest::Status::PASS ? 0 : 1;
}
```

对同一接收者的有序操作，使用 `StatefulTestCase`；对预期异常，可将预期结果类型定义为 `std::variant<Return, std::exception_ptr>`，由 `equals` 比较对应的异常事实。实测样本见 [`cpp_expected_exception.cpp`](../../native/tests/cpp_expected_exception.cpp)。

安装后的 CMake 用法为 `find_package(rqgtest CONFIG REQUIRED)`、`target_link_libraries(app PRIVATE rqgtest::case)`；选择性测试可使用 `rqgtest_add_case(NAME my_case TARGET my_case)`，由 CTest 负责发现与展示。

需要机器可读账本时，可选择 `#include <rqgtest/result_v1.h>`，将**已经执行**的 `rqgtest_sample_result` 以及真实 Case 源码、可执行文件路径传入 `rqgtest_write_result_v1`；导出时读取文件 SHA256，不会重新执行测试。完整样本见 `native/tests/c_result_v1.c` / `cpp_result_v1.cpp`。
