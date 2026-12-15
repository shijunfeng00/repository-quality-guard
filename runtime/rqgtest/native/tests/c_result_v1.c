#include <rqgtest/testcase.h>
#include <rqgtest/result_v1.h>
#include <stdio.h>
#include <assert.h>
static int production(int n) { return n == 2 ? 0 : n + 1; }
static bool oracle(int e,int a) {return e==a;}
RQGTEST_CHECK_CASE(int,int,production,oracle);
RQGTEST_DECLARE_CASE(ReportCase,int,int);
RQGTEST_DEFINE_RUNNER(ReportCase,int,int);
int main(int argc,char **argv) {
    if(argc!=2)return 2;
    const int inputs[]={1,2,3};
    const int expected[]={2,3,4};
    ReportCase c={production,inputs,expected,3,oracle};
    rqgtest_sample_result ledger[4];
    size_t size=ReportCase_run_report(&c,ledger,4,2);
    assert(size==3 && ledger[1].status==RQGTEST_FAIL && ledger[2].status==RQGTEST_INVALID);
    FILE *out=fopen(argv[1],"wb");
    if(!out)return 3;
    rqgtest_v1_provenance provenance={"c_result_v1","production","c",__FILE__,argv[0],
        RQGTEST_COMPILER_VERSION, RQGTEST_BUILD_CONFIG};
    int ok=rqgtest_write_result_v1(out,&provenance,ledger,size,NULL);
    if(fclose(out)!=0||!ok)return 4;
    return rqgtest_v1_exit_code(ledger,size,NULL);
}
