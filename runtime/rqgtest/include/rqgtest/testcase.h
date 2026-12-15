#ifndef RQGTEST_CASE_H
#define RQGTEST_CASE_H
#include <stdbool.h>
#include <stddef.h>
/* Generated header-only helpers may be used independently by a consumer.
 * Avoid Clang/GCC -Wunused-function when only one entrypoint is used. */
#if defined(__GNUC__) || defined(__clang__)
#define RQGTEST_UNUSED_HELPER __attribute__((unused))
#else
#define RQGTEST_UNUSED_HELPER
#endif
/* C11 Case contracts: typed native entrypoints, no introspection or C FFI. */
typedef enum rqgtest_status { RQGTEST_PASS, RQGTEST_FAIL, RQGTEST_INVALID } rqgtest_status;
typedef struct rqgtest_sample_result {
    size_t index;
    rqgtest_status status;
    const char *detail; /* immutable framework-owned diagnostics */
} rqgtest_sample_result;

#define RQGTEST_DECLARE_CASE(Name, Input, Output) \
    typedef struct Name { \
        Output (*get_enterpoint)(Input); \
        const Input *input_data; \
        const Output *output_data; \
        size_t count; \
        bool (*equals)(Output expected, Output actual); \
    } Name
#define RQGTEST_CHECK_CASE(Input, Output, Entry, Oracle) \
    _Static_assert(_Generic((Entry), Output (*)(Input): 1, default: 0), \
                   "rqgtest: production entrypoint signature mismatch"); \
    _Static_assert(_Generic((Oracle), bool (*)(Output, Output): 1, default: 0), \
                   "rqgtest: equals signature mismatch")

/* Caller-owned results; no implicit buffer allocation, execution or silent PASS. */
#define RQGTEST_DEFINE_RUNNER(Name, Input, Output) \
 static inline RQGTEST_UNUSED_HELPER size_t Name##_run_report(const Name *c, rqgtest_sample_result *results, \
                                       size_t capacity, size_t max_samples) { \
    if (!results || !capacity) return 0; \
    if (!c || !c->get_enterpoint || !c->equals || !c->input_data || !c->output_data || !c->count || !max_samples) { \
       results[0]=(rqgtest_sample_result){0,RQGTEST_INVALID,"invalid Case / empty inputs / limit"}; return 1; \
    } \
    size_t n=c->count<max_samples?c->count:max_samples; \
    size_t required=n+(c->count>max_samples?1u:0u); \
    if (capacity<required) { \
       results[0]=(rqgtest_sample_result){0,RQGTEST_INVALID,"insufficient result capacity"}; return 1; \
    } \
    for (size_t i=0;i<n;++i) { \
       Output actual=c->get_enterpoint(c->input_data[i]); \
       bool passed=c->equals(c->output_data[i],actual); \
       results[i]=(rqgtest_sample_result){i,passed?RQGTEST_PASS:RQGTEST_FAIL,passed?"":"oracle mismatch"}; \
    } \
    if (required>n) results[n]=(rqgtest_sample_result){n,RQGTEST_INVALID,"max_samples exceeded"}; \
    return required; \
 } \
 static inline RQGTEST_UNUSED_HELPER int Name##_run(const Name *c) { \
    if (!c || !c->count) return -1; \
    for (size_t i=0;i<c->count;++i) { \
       if (!c->get_enterpoint || !c->equals || !c->input_data || !c->output_data) return -1; \
       if (!c->equals(c->output_data[i],c->get_enterpoint(c->input_data[i]))) return 1; \
    } \
    return 0; \
 }

/* C has no exceptions: error codes, including expected failures, must be part
 * of Output and compared by the Case Oracle. Receiver is created once. */
#define RQGTEST_DECLARE_STATEFUL_CASE(Name, Receiver, Input, Output) \
    typedef struct Name##_step { Output (*method)(Receiver *,Input); Input input; } Name##_step; \
    typedef struct Name { \
       Receiver *(*get_enterpoint)(void); \
       void (*destroy)(Receiver *); \
       const Name##_step *steps; \
       const Output *expected; \
       size_t count; \
       bool (*equals)(Output,Output); \
    } Name
#define RQGTEST_CHECK_STATEFUL_CASE(Receiver,Input,Output,Factory,Destroy,Method,Oracle) \
    _Static_assert(_Generic((Factory),Receiver *(*)(void):1,default:0),"wrong factory signature"); \
    _Static_assert(_Generic((Destroy),void (*)(Receiver *):1,default:0),"wrong destructor signature"); \
    _Static_assert(_Generic((Method),Output (*)(Receiver *,Input):1,default:0),"wrong step signature"); \
    _Static_assert(_Generic((Oracle),bool (*)(Output,Output):1,default:0),"wrong Oracle signature")
#define RQGTEST_DEFINE_STATEFUL_RUNNER(Name,Receiver,Input,Output) \
 static inline RQGTEST_UNUSED_HELPER size_t Name##_run_report(const Name *c, rqgtest_sample_result *results, \
                                       size_t capacity, size_t max_samples) { \
    if (!results || !capacity) return 0; \
    if (!c || !c->get_enterpoint || !c->destroy || !c->equals || !c->steps || !c->expected || !c->count || !max_samples) { \
       results[0]=(rqgtest_sample_result){0,RQGTEST_INVALID,"invalid stateful Case / limit"}; return 1; \
    } \
    size_t n=c->count<max_samples?c->count:max_samples; \
    size_t required=n+(c->count>max_samples?1u:0u); \
    if (capacity<required) { \
       results[0]=(rqgtest_sample_result){0,RQGTEST_INVALID,"insufficient result capacity"}; return 1; \
    } \
    Receiver *receiver=c->get_enterpoint(); \
    if (!receiver) {results[0]=(rqgtest_sample_result){0,RQGTEST_INVALID,"stateful factory failed"};return 1;} \
    for (size_t i=0;i<n;++i) { \
      if (!c->steps[i].method) { \
        results[i]=(rqgtest_sample_result){i,RQGTEST_INVALID,"null stateful method"}; continue; \
      } \
      Output actual=c->steps[i].method(receiver,c->steps[i].input); \
      bool passed=c->equals(c->expected[i],actual); \
      results[i]=(rqgtest_sample_result){i,passed?RQGTEST_PASS:RQGTEST_FAIL,passed?"":"oracle mismatch"}; \
    } \
    c->destroy(receiver); \
    if (required>n) results[n]=(rqgtest_sample_result){n,RQGTEST_INVALID,"max_samples exceeded"}; \
    return required; \
 }
#endif
