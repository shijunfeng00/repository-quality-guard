#include "contract.hpp"
int add(int a,int b){return a+b;}
struct Wrong : rqgtest_probe::TestCase<Wrong,int,int,int>{
 auto get_enterpoint(){return &add;}
 auto get_input_data(){return std::vector<std::tuple<int,int>>{{2,3}};}
 auto get_output_data(){return std::vector<int>{5};}
 const char* equals(int,int){return "true";}
};
int main(){Wrong c; auto r=Wrong::run(c); return r.size();}
