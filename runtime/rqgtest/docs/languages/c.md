# C11 · 最小 Case

需要 C11 编译器与 CMake。尚为开发版；原生安装目录导出 `rqgtest::case`，不需要 Python 或 C FFI。

```c
#include <rqgtest/testcase.h>
#include <stdbool.h>

extern int add_one(int);  // 正式生产 API
static bool equals(int expected, int actual) { return expected == actual; }
RQGTEST_CHECK_CASE(int, int, add_one, equals);
RQGTEST_DECLARE_CASE(AddCase, int, int);
RQGTEST_DEFINE_RUNNER(AddCase, int, int);

int main(void) {
    const int inputs[] = {1, 2}, expected[] = {2, 3};
    const AddCase c = {add_one, inputs, expected, 2, equals};
    return AddCase_run(&c);
}
```

编译与选择性运行：参见 [`native/CMakeLists.txt`](../../native/CMakeLists.txt) 和 [`native/tests/c_case.c`](../../native/tests/c_case.c)。不允许将原生 CTest 可执行程序直接当作符合 Case 契约的证据；程序必须调用 rqgtest 的受控执行逻辑。

需要机器可读账本时，可选择 `#include <rqgtest/result_v1.h>`，将**已经执行**的 `rqgtest_sample_result` 以及真实 Case 源码、可执行文件路径传入 `rqgtest_write_result_v1`；导出时读取文件 SHA256，不会重新执行测试。完整样本见 `native/tests/c_result_v1.c` / `cpp_result_v1.cpp`。
