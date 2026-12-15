use rqgtest::rqgtest_case;
struct NotACase;
rqgtest_case!(should_refuse_plain_native_type, NotACase);
fn main() {}
