#include <rqgtest/testcase.h>
#include "public.h"
#include <stdbool.h>
static bool equals(int expected,int actual){return expected==actual;}
RQGTEST_CHECK_CASE(int,int,add_one,equals);
RQGTEST_DECLARE_CASE(AddCase,int,int);
RQGTEST_DEFINE_RUNNER(AddCase,int,int);
int main(void){
  const int inputs[]={1,2}; const int expected[]={2,3};
  const AddCase c={add_one,inputs,expected,2,equals};
  return AddCase_run(&c);
}
