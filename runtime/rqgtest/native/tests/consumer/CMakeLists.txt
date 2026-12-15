cmake_minimum_required(VERSION 3.16)
project(rqgtest_installed_consumer LANGUAGES C CXX)
find_package(rqgtest CONFIG REQUIRED)
add_executable(c_consumer main.c)
target_link_libraries(c_consumer PRIVATE rqgtest::case)
add_executable(cpp_consumer main.cpp)
target_link_libraries(cpp_consumer PRIVATE rqgtest::case)

# Installed CTest adapter selects the same Case-backed executable, without
# reimplementing its assertions or peeking into production internals.
enable_testing()
rqgtest_add_case(NAME cpp_consumer_case TARGET cpp_consumer)
