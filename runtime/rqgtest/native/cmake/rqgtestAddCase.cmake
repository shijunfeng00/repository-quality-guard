include(CMakeParseArguments)

# CTest is only the external discovery/scheduling layer; the executable must
# call rqgtest's typed Case/TestUnit contract. This helper does not reinterpret
# arbitrary GoogleTest TEST() functions as rqgtest Cases.
function(rqgtest_add_case)
  cmake_parse_arguments(RQG "" "NAME;TARGET" "ARGS" ${ARGN})
  if(RQG_UNPARSED_ARGUMENTS OR RQG_KEYWORDS_MISSING_VALUES OR NOT RQG_NAME OR NOT RQG_TARGET)
    message(FATAL_ERROR "rqgtest_add_case requires NAME <name> TARGET <executable>")
  endif()
  if(NOT TARGET "${RQG_TARGET}")
    message(FATAL_ERROR "rqgtest_add_case target '${RQG_TARGET}' does not exist")
  endif()
  get_target_property(rqg_kind "${RQG_TARGET}" TYPE)
  if(NOT rqg_kind STREQUAL "EXECUTABLE")
    message(FATAL_ERROR "rqgtest_add_case only accepts executable targets")
  endif()
  target_link_libraries("${RQG_TARGET}" PRIVATE rqgtest::case)
  add_test(NAME "${RQG_NAME}" COMMAND "$<TARGET_FILE:${RQG_TARGET}>" ${RQG_ARGS})
  set_tests_properties("${RQG_NAME}" PROPERTIES LABELS rqgtest)
endfunction()
