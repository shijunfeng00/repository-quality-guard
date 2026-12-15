#include <rqgtest/testcase.h>
#include "public.h"
#include <assert.h>

static bool equal_int(int expected, int actual) { return expected == actual; }
RQGTEST_CHECK_CASE(int, int, add_one, equal_int);
RQGTEST_CHECK_CASE(int, int, add_one_refactored, equal_int);
RQGTEST_CHECK_CASE(int, int, add_one_broken, equal_int);
RQGTEST_DECLARE_CASE(ArithmeticCase, int, int);
RQGTEST_DEFINE_RUNNER(ArithmeticCase, int, int);

int main(void) {
    const int inputs[] = {0, 2, -3};
    const int expected[] = {1, 3, -2};
    const ArithmeticCase examples[] = {
        {add_one, inputs, expected, 3, equal_int},
        {add_one_broken, inputs, expected, 3, equal_int},
        {add_one_refactored, inputs, expected, 3, equal_int}
    };
    const rqgtest_status want[] = {RQGTEST_PASS, RQGTEST_FAIL, RQGTEST_PASS};
    for (size_t variant = 0; variant < 3; ++variant) {
        rqgtest_sample_result samples[3];
        const size_t count = ArithmeticCase_run_report(&examples[variant], samples, 3, 3);
        assert(count == 3);
        for (size_t i = 0; i < count; ++i) assert(samples[i].status == want[variant]);
    }
    return 0;
}
