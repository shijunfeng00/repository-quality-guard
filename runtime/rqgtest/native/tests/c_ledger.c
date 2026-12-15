#include <rqgtest/testcase.h>
#include <assert.h>
#include <stdlib.h>
static int calls = 0, destroyed = 0;
static int public_add(int v){calls++;return v==2 ? 0 : v+1;}
static bool oracle(int e,int a){return e==a;}
RQGTEST_CHECK_CASE(int,int,public_add,oracle);
RQGTEST_DECLARE_CASE(AddCase,int,int);
RQGTEST_DEFINE_RUNNER(AddCase,int,int);
typedef struct Counter {int value;} Counter;
static Counter *factory(void){return calloc(1,sizeof(Counter));}
static void teardown(Counter *receiver){destroyed++;free(receiver);}
static int push(Counter *receiver,int v){receiver->value+=v;return receiver->value;}
RQGTEST_CHECK_STATEFUL_CASE(Counter,int,int,factory,teardown,push,oracle);
RQGTEST_DECLARE_STATEFUL_CASE(CounterCase,Counter,int,int);
RQGTEST_DEFINE_STATEFUL_RUNNER(CounterCase,Counter,int,int);
int main(void){
    const int inputs[]={1,2,3}; const int expected[]={2,3,4};
    const AddCase normal={public_add,inputs,expected,3,oracle};
    rqgtest_sample_result r[4];
    size_t n=AddCase_run_report(&normal,r,4,10);
    assert(n==3 && calls==3);
    assert(r[0].status==RQGTEST_PASS && r[1].status==RQGTEST_FAIL && r[2].status==RQGTEST_PASS);
    calls=0;n=AddCase_run_report(&normal,r,4,1);
    assert(n==2 && calls==1 && r[1].status==RQGTEST_INVALID);
    n=AddCase_run_report(&normal,r,1,10);
    assert(n==1 && r[0].status==RQGTEST_INVALID && calls==1);
    n=AddCase_run_report(&normal,r,4,0);
    assert(n==1 && r[0].status==RQGTEST_INVALID);
    assert(AddCase_run(&normal)==1); /* preserved prototype API */
    const CounterCase_step steps[]={{push,1},{push,2},{push,3}};
    const int states[]={1,3,6};
    const CounterCase state={factory,teardown,steps,states,3,oracle};
    n=CounterCase_run_report(&state,r,4,10);
    assert(n==3 && destroyed==1);
    for(size_t i=0;i<n;++i)assert(r[i].status==RQGTEST_PASS);
    n=CounterCase_run_report(&state,r,4,2);
    assert(n==3 && destroyed==2 && r[2].status==RQGTEST_INVALID);
    n=CounterCase_run_report(&state,r,1,10);
    assert(n==1 && destroyed==2 && r[0].status==RQGTEST_INVALID);
    CounterCase invalid=state;invalid.get_enterpoint=NULL;
    n=CounterCase_run_report(&invalid,r,4,10);
    assert(n==1&&r[0].status==RQGTEST_INVALID&&destroyed==2);
    return 0;
}
