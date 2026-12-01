# Refuses a configure whose links would run anything but HARNESS_LLD, the
# lld of the compiler's release that harness/cmake/llvm22.cmake names (owner,
# 2026-11-29: lld on every platform). Included after project(): the
# toolchain file makes it the CMAKE_PROJECT_INCLUDE, so every product's
# configure runs it, and a product may include it again after project().
# It runs once per configure and never inside try_compile.
#
# Two looks, each stopping the configure with a FATAL_ERROR that names the
# linker it found:
#   - CMake's own record of the linker, CMAKE_<LANG>_COMPILER_LINKER_ID
#     (CMake 3.29 and later), must be LLD;
#   - on every CMake, the link the compiler driver plans for this
#     configure's linker flags (clang -###, which runs nothing) must run
#     HARNESS_LLD itself, by the path the toolchain file gave. A
#     -DCMAKE_EXE_LINKER_FLAGS with a -fuse-ld or --ld-path of its own, or a
#     CMAKE_LINKER_TYPE naming another linker, is caught here.
include_guard(GLOBAL)
get_property(_harness_check_in_try_compile GLOBAL PROPERTY IN_TRY_COMPILE)
if(_harness_check_in_try_compile OR NOT HARNESS_LLD)
    return()
endif()

get_property(_harness_check_languages GLOBAL PROPERTY ENABLED_LANGUAGES)
set(_harness_check_driver "")
foreach(_harness_check_language IN ITEMS CXX C OBJCXX)
    if(NOT _harness_check_language IN_LIST _harness_check_languages)
        continue()
    endif()
    if(NOT _harness_check_driver)
        set(_harness_check_driver "${CMAKE_${_harness_check_language}_COMPILER}")
        set(_harness_check_driver_language ${_harness_check_language})
    endif()
    if(CMAKE_${_harness_check_language}_COMPILER_LINKER_ID AND
       NOT CMAKE_${_harness_check_language}_COMPILER_LINKER_ID STREQUAL "LLD")
        message(FATAL_ERROR "The harness links with lld of the compiler's release, ${HARNESS_LLD} "
                            "(harness/cmake/llvm22.cmake), but CMake found that ${_harness_check_language} links with "
                            "${CMAKE_${_harness_check_language}_COMPILER_LINKER} "
                            "(${CMAKE_${_harness_check_language}_COMPILER_LINKER_ID} "
                            "${CMAKE_${_harness_check_language}_COMPILER_LINKER_VERSION}). Remove the setting that "
                            "chooses it (CMAKE_LINKER_TYPE, -fuse-ld or --ld-path in the linker flags) or "
                            "configure a fresh build tree.")
    endif()
endforeach()
if(NOT _harness_check_driver)
    return()
endif()

string(TOUPPER "${CMAKE_BUILD_TYPE}" _harness_check_configuration)
set(_harness_check_flag_text "${CMAKE_EXE_LINKER_FLAGS}")
if(_harness_check_configuration)
    string(APPEND _harness_check_flag_text " ${CMAKE_EXE_LINKER_FLAGS_${_harness_check_configuration}}")
endif()
separate_arguments(_harness_check_flags UNIX_COMMAND "${_harness_check_flag_text}")
# CMAKE_LINKER_TYPE's flag, as CMake adds it to every link (CMake 3.29 and
# later; a TOOL-mode type names a program rather than a flag).
if(CMAKE_LINKER_TYPE AND
   DEFINED CMAKE_${_harness_check_driver_language}_USING_LINKER_${CMAKE_LINKER_TYPE} AND
   NOT CMAKE_${_harness_check_driver_language}_USING_LINKER_MODE STREQUAL "TOOL")
    separate_arguments(_harness_check_type_flags UNIX_COMMAND
                       "${CMAKE_${_harness_check_driver_language}_USING_LINKER_${CMAKE_LINKER_TYPE}}")
    list(PREPEND _harness_check_flags ${_harness_check_type_flags})
endif()
# The probe plans a link of a real source in the build tree, never the POSIX
# null device, which a native Windows host lacks (template_harness#30: clang
# there reported no such file). -### only plans the jobs, so nothing is
# compiled or linked.
set(_harness_check_source "${CMAKE_BINARY_DIR}/CMakeFiles/harness_linker_probe.cpp")
file(WRITE "${_harness_check_source}" "int main() { return 0; }\n")
execute_process(
    COMMAND "${_harness_check_driver}" ${_harness_check_flags} "-###" "${_harness_check_source}"
            -o "${CMAKE_BINARY_DIR}/CMakeFiles/harness_linker_probe"
    RESULT_VARIABLE _harness_check_result OUTPUT_VARIABLE _harness_check_output ERROR_VARIABLE _harness_check_jobs)
# Each planned job is a line ' "<program>" "<argument>" ...'; the compile
# comes first, then the link (a dsymutil job, which only -g adds, is not
# the link).
string(REGEX MATCHALL "\n \"[^\"]+\"" _harness_check_programs "\n${_harness_check_output}\n${_harness_check_jobs}")
set(_harness_check_linker "")
foreach(_harness_check_program IN LISTS _harness_check_programs)
    string(REGEX REPLACE "^\n \"([^\"]+)\"$" "\\1" _harness_check_program "${_harness_check_program}")
    get_filename_component(_harness_check_program_name "${_harness_check_program}" NAME)
    if(NOT _harness_check_program_name MATCHES "^dsymutil")
        set(_harness_check_linker "${_harness_check_program}")
    endif()
endforeach()
if(NOT _harness_check_result EQUAL 0 OR NOT _harness_check_linker)
    message(FATAL_ERROR "The harness could not ask ${_harness_check_driver} which linker its links run "
                        "(harness/cmake/llvm22-check-linker.cmake): ${_harness_check_jobs}")
endif()
# On Windows the driver prints a path with each backslash doubled (C escaping)
# and in either slash style or case; compare CMake paths, ignoring case there.
string(REPLACE "\\\\" "\\" _harness_check_linker_path "${_harness_check_linker}")
file(TO_CMAKE_PATH "${_harness_check_linker_path}" _harness_check_linker_path)
file(TO_CMAKE_PATH "${HARNESS_LLD}" _harness_check_lld_path)
if(CMAKE_HOST_WIN32)
    string(TOLOWER "${_harness_check_linker_path}" _harness_check_linker_path)
    string(TOLOWER "${_harness_check_lld_path}" _harness_check_lld_path)
endif()
if(NOT _harness_check_linker_path STREQUAL _harness_check_lld_path)
    message(FATAL_ERROR "The harness links with lld of the compiler's release, ${HARNESS_LLD} "
                        "(harness/cmake/llvm22.cmake), but this configure's links run ${_harness_check_linker}. Remove the "
                        "setting that chooses it (CMAKE_LINKER_TYPE, -fuse-ld or --ld-path in "
                        "CMAKE_EXE_LINKER_FLAGS) or configure a fresh build tree.")
endif()
message(STATUS "Linking with ${HARNESS_LLD}")
