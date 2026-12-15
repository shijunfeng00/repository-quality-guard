#include <rqgtest/testcase.hpp>
#include <rqgtest/result_v1.h>
#include <cstdio>
#include <vector>
#include <tuple>
static int prod(int n){return n==2?0:n+1;}
struct ReportCase final:rqgtest::TestCase<ReportCase,int,int> {
    auto get_enterpoint()->int(*)(int){return &prod;}
    auto get_input_data()->std::vector<std::tuple<int>>{return {{1},{2},{3}};}
    auto get_output_data()->std::vector<int>{return {2,3,4};}
    bool equals(int e,int a){return e==a;}
};
int main(int argc,char **argv){
    if(argc!=2)return 2;
    ReportCase c;auto ledger=c.run_results(c,2);
    if(ledger.size()!=3||ledger[1].status!=rqgtest::Status::FAIL||ledger[2].status!=rqgtest::Status::INVALID)return 3;
    std::vector<rqgtest_sample_result> rows;
    for(auto const& s:ledger)rows.push_back({s.index,
        s.status==rqgtest::Status::PASS?RQGTEST_PASS:
        s.status==rqgtest::Status::FAIL?RQGTEST_FAIL:RQGTEST_INVALID,s.detail.c_str()});
    FILE *out=std::fopen(argv[1],"wb");if(!out)return 4;
    rqgtest_v1_provenance p={"cpp_result_v1","production","cpp",__FILE__,argv[0],
       RQGTEST_COMPILER_VERSION,RQGTEST_BUILD_CONFIG};
    int ok=rqgtest_write_result_v1(out,&p,rows.data(),rows.size(),nullptr);
    if(std::fclose(out)!=0||!ok)return 5;
    return rqgtest_v1_exit_code(rows.data(),rows.size(),nullptr);
}
