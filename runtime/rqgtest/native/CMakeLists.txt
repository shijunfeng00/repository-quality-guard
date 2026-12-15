cmake_minimum_required(VERSION 3.16)
file(STRINGS "${CMAKE_CURRENT_SOURCE_DIR}/../VERSION" RQGTEST_SDK_VERSION LIMIT_COUNT 1)
string(REGEX REPLACE "-.*$" "" RQGTEST_VERSION_CORE "${RQGTEST_SDK_VERSION}")
project(rqgtest_native_contract VERSION "${RQGTEST_VERSION_CORE}" LANGUAGES NONE)
option(RQGTEST_BUILD_TESTS "Build rqgtest framework self-tests" OFF)
include(${CMAKE_CURRENT_SOURCE_DIR}/cmake/rqgtestAddCase.cmake)
add_library(rqgtest_case INTERFACE)
add_library(rqgtest::case ALIAS rqgtest_case)
set_target_properties(rqgtest_case PROPERTIES EXPORT_NAME case)
target_include_directories(rqgtest_case INTERFACE
  $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/../include>
  $<INSTALL_INTERFACE:include>)
target_compile_features(rqgtest_case INTERFACE c_std_11 cxx_std_17)

# Framework self-tests are opt-in even if the consumer enables BUILD_TESTING.
if(RQGTEST_BUILD_TESTS)
  enable_language(C CXX)
  enable_testing()
  add_library(rqgtest_fixture STATIC tests/fixtures/production.c)
  target_include_directories(rqgtest_fixture PUBLIC tests/fixtures)
  add_executable(c_case tests/c_case.c)
  add_executable(c_ledger tests/c_ledger.c)
  add_executable(c_error_contract tests/c_error_contract.c)
  add_executable(cpp_case tests/cpp_case.cpp)
  add_executable(cpp_ledger tests/cpp_ledger.cpp)
  add_executable(cpp_expected_exception tests/cpp_expected_exception.cpp)
  add_executable(cpp_boolean_result tests/cpp_boolean_result.cpp)
  add_executable(c_behavior_refactor tests/c_behavior_refactor.c)
  add_executable(cpp_behavior_refactor tests/cpp_behavior_refactor.cpp)
  foreach(case IN ITEMS c_behavior_refactor cpp_behavior_refactor)
    target_link_libraries(${case} PRIVATE rqgtest::case rqgtest_fixture)
    rqgtest_add_case(NAME ${case} TARGET ${case})
  endforeach()
  foreach(case IN ITEMS c_case cpp_case)
    target_link_libraries(${case} PRIVATE rqgtest::case rqgtest_fixture)
  endforeach()
  foreach(case IN ITEMS c_ledger c_error_contract cpp_ledger cpp_expected_exception cpp_boolean_result)
    target_link_libraries(${case} PRIVATE rqgtest::case)
  endforeach()
  foreach(case IN ITEMS c_case c_ledger c_error_contract cpp_case cpp_ledger cpp_expected_exception cpp_boolean_result)
    rqgtest_add_case(NAME ${case} TARGET ${case})
  endforeach()
  file(MAKE_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/reports")
  add_executable(c_result_v1 tests/c_result_v1.c)
  add_executable(cpp_result_v1 tests/cpp_result_v1.cpp)
  target_link_libraries(c_result_v1 PRIVATE rqgtest::case)
  target_link_libraries(cpp_result_v1 PRIVATE rqgtest::case)
  target_compile_definitions(c_result_v1 PRIVATE
    RQGTEST_BUILD_CONFIG="$<CONFIG>"
    RQGTEST_COMPILER_VERSION="${CMAKE_C_COMPILER_ID}-${CMAKE_C_COMPILER_VERSION}")
  target_compile_definitions(cpp_result_v1 PRIVATE
    RQGTEST_BUILD_CONFIG="$<CONFIG>"
    RQGTEST_COMPILER_VERSION="${CMAKE_CXX_COMPILER_ID}-${CMAKE_CXX_COMPILER_VERSION}")
  rqgtest_add_case(NAME c_result_v1 TARGET c_result_v1 ARGS "${CMAKE_CURRENT_BINARY_DIR}/reports/c_result_v1.json")
  rqgtest_add_case(NAME cpp_result_v1 TARGET cpp_result_v1 ARGS "${CMAKE_CURRENT_BINARY_DIR}/reports/cpp_result_v1.json")
  # These are deliberate negative Case fixtures: the exporter must preserve
  # FAIL/INVALID and the native executable must exit nonzero.
  set_tests_properties(c_result_v1 cpp_result_v1 PROPERTIES WILL_FAIL TRUE)
endif()

install(DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}/../include/ DESTINATION include)
install(TARGETS rqgtest_case EXPORT rqgtestTargets)
install(EXPORT rqgtestTargets NAMESPACE rqgtest:: DESTINATION lib/cmake/rqgtest)
include(CMakePackageConfigHelpers)
configure_package_config_file(${CMAKE_CURRENT_SOURCE_DIR}/cmake/rqgtestConfig.cmake.in
  ${CMAKE_CURRENT_BINARY_DIR}/rqgtestConfig.cmake
  INSTALL_DESTINATION lib/cmake/rqgtest)
write_basic_package_version_file(${CMAKE_CURRENT_BINARY_DIR}/rqgtestConfigVersion.cmake
  VERSION ${PROJECT_VERSION} COMPATIBILITY SameMajorVersion)
install(FILES ${CMAKE_CURRENT_BINARY_DIR}/rqgtestConfig.cmake
  ${CMAKE_CURRENT_BINARY_DIR}/rqgtestConfigVersion.cmake
  ${CMAKE_CURRENT_SOURCE_DIR}/cmake/rqgtestAddCase.cmake
  DESTINATION lib/cmake/rqgtest)
