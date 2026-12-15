#include <rqgtest/testcase.h>
#include <stdbool.h>
static double wrong(int x){return x;}
static bool eq(int a,int b){return a==b;}
RQGTEST_CHECK_CASE(int,int,wrong,eq);
int main(void){return 0;}
