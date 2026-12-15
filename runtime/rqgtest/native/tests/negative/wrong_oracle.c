#include <rqgtest/testcase.h>
static int entry(int x){return x;}
static int wrong_oracle(int a,int b){return a==b;}
RQGTEST_CHECK_CASE(int,int,entry,wrong_oracle);
int main(void){return 0;}
