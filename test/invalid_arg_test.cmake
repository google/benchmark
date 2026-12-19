# Runs a benchmark binary with an invalid flag value and verifies that it
# reports the problem through the usage text and exits cleanly with status 1
# (rather than succeeding or crashing).
if(NOT DEFINED TEST_EXECUTABLE OR NOT DEFINED TEST_FLAG)
  message(FATAL_ERROR "TEST_EXECUTABLE and TEST_FLAG must be defined")
endif()

execute_process(
  COMMAND "${TEST_EXECUTABLE}" --benchmark_filter=BM_NotChosen "${TEST_FLAG}"
  RESULT_VARIABLE result
  OUTPUT_VARIABLE output
  ERROR_VARIABLE error)

if(NOT result STREQUAL "1")
  message(FATAL_ERROR
          "Expected exit status 1 for `${TEST_FLAG}`, got `${result}`.\n"
          "Output:\n${output}\n${error}")
endif()

if(NOT "${output}${error}" MATCHES "--benchmark_list_tests")
  message(FATAL_ERROR
          "Expected usage output for `${TEST_FLAG}`.\n"
          "Output:\n${output}\n${error}")
endif()
