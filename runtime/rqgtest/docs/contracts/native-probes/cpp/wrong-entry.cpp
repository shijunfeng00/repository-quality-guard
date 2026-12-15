#include "contract.hpp"
int add_wrong(const char*,int){return 0;}
struct Wrong : rqgtest_probe::TestCase<Wrong,int,int,int>{
 auto get_enterpoint(){return &add_wrong;}
 auto get_input_data(){return std::vector<std::tuple<int,int>>{{2,3}};}
 auto get_output_data(){return std::vector<int>{5};}
 bool equals(int a,int b){return a==b;}
};
int main(){Wrong c; auto r=Wrong::run(c); return r.size();}
