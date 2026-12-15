# Native C/C++ contract candidate

Baseline: C11 and C++17; validated using GCC/Clang when available. MSVC is
`NOT_MEASURED` until a Windows compiler can actually build the sample.
Public headers are in repository root `include/rqgtest/`; only the public `rqgtest::case` interface is exported. Production
fixtures are linked as independent targets; no private production source or
header is automatically exposed to consumers.

As a dependency, `add_subdirectory(3rd_party/rqgtest)` exports the header-only `rqgtest::case` target without adding framework self-tests, even when the parent sets `BUILD_TESTING=ON`. Use `#include <rqgtest/testcase.hpp>` (C++), or `<rqgtest/testcase.h>` (C).

To explicitly run rqgtest framework self-tests:

`cmake -S native -B build/native -DRQGTEST_BUILD_TESTS=ON && cmake --build build/native && ctest --test-dir build/native`

The current development SDK includes C11 ordinary/stateful execution, C++17
ordinary/stateful execution, typed return/expected-exception observations and
partial PASS/FAIL/INVALID ledgers. It does not claim a released binary or MSVC
certification. A packed external CMake consumer can use `find_package(rqgtest
CONFIG REQUIRED)`, link `rqgtest::case`, and optionally use
`rqgtest_add_case(NAME name TARGET executable)` to register the Case-backed
executable with CTest. Plain GoogleTest TEST() functions are not automatically
accepted as rqgtest Cases. See [language entry](../docs/languages/README.md).
