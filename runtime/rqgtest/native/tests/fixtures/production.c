#include "public.h"
/* private implementation stays in production file, unexposed to Case */
static int internal_algorithm(int x) { return x+1; }
int add_one(int x) { return internal_algorithm(x); }

/* Equivalent implementation, different private intermediate representation. */
static int algorithm_refactored(int x) { const int next = x + 2; return next - 1; }
int add_one_refactored(int x) { return algorithm_refactored(x); }
/* Deliberately incorrect behavior: the standard Case Oracle must detect it. */
int add_one_broken(int x) { return x + 2; }
