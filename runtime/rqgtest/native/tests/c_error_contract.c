#include <rqgtest/testcase.h>
#include <assert.h>
/* C communicates expected error via observable API return data, never imaginary exceptions. */
typedef struct Request {int numerator; int denominator;} Request;
typedef struct Result {int error_code; int value;} Result;
static Result divide(Request r){return r.denominator==0?(Result){1,0}:(Result){0,r.numerator/r.denominator};}
static bool compare(Result e,Result a){return e.error_code==a.error_code && e.value==a.value;}
RQGTEST_CHECK_CASE(Request,Result,divide,compare);
RQGTEST_DECLARE_CASE(DivideCase,Request,Result);
RQGTEST_DEFINE_RUNNER(DivideCase,Request,Result);
int main(void){
 const Request inputs[]={{8,2},{8,0},{12,3}};
 const Result expected[]={{0,4},{1,0},{0,4}};
 const DivideCase c={divide,inputs,expected,3,compare};
 rqgtest_sample_result ledger[3];
 size_t n=DivideCase_run_report(&c,ledger,3,5);
 assert(n==3);
 for(size_t i=0;i<n;i++)assert(ledger[i].status==RQGTEST_PASS);
 assert(DivideCase_run(&c)==0);
 return 0;
}
