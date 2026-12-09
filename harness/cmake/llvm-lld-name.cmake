# The lld rules of harness/cmake/llvm.cmake and llvm-check-linker.cmake,
# as functions that take the host system explicitly, so
# harness/test_lld_name.py runs each of them under cmake -P for every host
# and target shape with stand-in programs.
#
# lld picks its flavour by the program's name, so the name follows the target
# triple the driver links for:
#   *-windows-msvc            lld-link (the COFF linker, MSVC's command line)
#   *-windows-gnu, *-mingw*   ld.lld (a MinGW-w64 clang's GNU driver: lld's MinGW mode)
#   any other on a macOS host ld64.lld
#   any other                 ld.lld (Linux and the other ELF targets)
#
# Paths are compared as programs, not as text (harness_lld_program_key): a
# path clang -### prints has each backslash doubled; any path may use either
# slash on Windows; a Windows program may be named with or without .exe (the
# MinGW-w64 driver plans "…/ld.lld" for --ld-path=…/ld.lld.exe); and Windows
# file names ignore case.
include_guard(GLOBAL)

# Sets `variable` to the lld program name for `triple` (may be empty) on the
# host system `host` (CMAKE_HOST_SYSTEM_NAME).
function(harness_lld_name variable host triple)
    string(TOLOWER "${triple}" lowered)
    if(lowered MATCHES "-windows-msvc")
        set(name lld-link)
    elseif(lowered MATCHES "-windows-gnu|-mingw")
        set(name ld.lld)
    elseif(host STREQUAL "Darwin")
        set(name ld64.lld)
    else()
        set(name ld.lld)
    endif()
    set(${variable} "${name}" PARENT_SCOPE)
endfunction()

# Sets `variable` to the form of program path `path` that two paths of the
# same program share on `host`: C escaping undone (\\ -> \), CMake slashes,
# a trailing .exe dropped, and lower case on Windows.
function(harness_lld_program_key variable path host)
    string(REPLACE "\\\\" "\\" key "${path}")
    file(TO_CMAKE_PATH "${key}" key)
    string(REGEX REPLACE "\\.[eE][xX][eE]$" "" key "${key}")
    if(host STREQUAL "Windows")
        string(TOLOWER "${key}" key)
    endif()
    set(${variable} "${key}" PARENT_SCOPE)
endfunction()

# Sets `variable` to TRUE when `path`'s file name is lld's `name` on `host`.
function(harness_lld_name_matches variable path name host)
    harness_lld_program_key(key "${path}" "${host}")
    get_filename_component(given "${key}" NAME)
    if(host STREQUAL "Windows")
        string(TOLOWER "${name}" name)
    endif()
    if(given STREQUAL name)
        set(${variable} TRUE PARENT_SCOPE)
    else()
        set(${variable} FALSE PARENT_SCOPE)
    endif()
endfunction()

# Sets `variable` to TRUE when paths `first` and `second` name one program on
# `host`.
function(harness_lld_same_program variable first second host)
    harness_lld_program_key(first_key "${first}" "${host}")
    harness_lld_program_key(second_key "${second}" "${host}")
    if(first_key STREQUAL second_key)
        set(${variable} TRUE PARENT_SCOPE)
    else()
        set(${variable} FALSE PARENT_SCOPE)
    endif()
endfunction()

# Sets `variable` to the lld llvm.cmake links with, or stops the configure
# naming what is wrong. `clang` is the C driver, `host` the host system,
# `triple` the target (may be empty), `preset` a HARNESS_LLD already given
# (cache or environment, may be empty), and `check_release` whether to run
# both programs' --version (not inside try_compile). Without a preset, lld is
# looked for beside clang, through clang's symbolic link and, on macOS, in
# Homebrew's lld@23 keg; never on PATH.
function(harness_find_lld variable clang host triple preset check_release)
    harness_lld_name(name "${host}" "${triple}")
    if(preset)
        file(TO_CMAKE_PATH "${preset}" lld)
    else()
        get_filename_component(llvm_bin "${clang}" DIRECTORY)
        file(REAL_PATH "${clang}" clang_real)
        get_filename_component(llvm_bin_real "${clang_real}" DIRECTORY)
        set(hints "${llvm_bin}" "${llvm_bin_real}")
        if(host STREQUAL "Darwin")
            # <prefix>/opt/llvm@23/bin -> <prefix>/opt/lld@23/bin, and
            # <prefix>/Cellar/llvm@23/<version>/bin -> the same. Taken apart by
            # name (cmake_path), not through "..", which the file system would
            # resolve after following opt/llvm@23's symbolic link.
            cmake_path(GET llvm_bin PARENT_PATH keg)
            cmake_path(GET keg PARENT_PATH keg)
            list(APPEND hints "${keg}/lld@23/bin")
            set(keg "${llvm_bin_real}")
            foreach(level RANGE 1 4)
                cmake_path(GET keg PARENT_PATH keg)
            endforeach()
            list(APPEND hints "${keg}/opt/lld@23/bin")
        endif()
        # find_program adds .exe itself on a Windows host; naming it too
        # keeps the rule the same wherever it runs.
        set(names ${name})
        if(host STREQUAL "Windows")
            list(APPEND names ${name}.exe)
        endif()
        find_program(found NAMES ${names} HINTS ${hints} NO_DEFAULT_PATH NO_CACHE)
        if(NOT found)
            message(FATAL_ERROR "No ${name} beside ${clang}: the harness links with lld from the compiler's LLVM "
                                "release (Linux: ld.lld in the release archive harness/linux_llvm.py installs; Alpine: lld23; Homebrew: "
                                "lld@23; Windows: LLVM's own release archive), or set HARNESS_LLD to it")
        endif()
        get_filename_component(lld "${found}" ABSOLUTE)
    endif()
    harness_lld_name_matches(name_ok "${lld}" "${name}" "${host}")
    if(NOT name_ok)
        message(FATAL_ERROR "HARNESS_LLD is ${lld}; for this target (${triple}, on ${host}) the linker is lld's "
                            "${name}")
    endif()
    if(check_release)
        execute_process(COMMAND "${clang}" --version OUTPUT_VARIABLE clang_text ERROR_VARIABLE clang_error
                        RESULT_VARIABLE clang_result)
        string(REGEX MATCH "clang version ([0-9]+\\.[0-9]+\\.[0-9]+)" matched "${clang_text}")
        set(clang_release "${CMAKE_MATCH_1}")
        if(NOT clang_result EQUAL 0 OR NOT clang_release)
            message(FATAL_ERROR "${clang} --version names no clang release: ${clang_text}${clang_error}")
        endif()
        execute_process(COMMAND "${lld}" --version OUTPUT_VARIABLE lld_text ERROR_VARIABLE lld_error
                        RESULT_VARIABLE lld_result)
        string(REGEX MATCH "LLD ([0-9]+\\.[0-9]+\\.[0-9]+)" matched "${lld_text}")
        set(lld_release "${CMAKE_MATCH_1}")
        if(NOT lld_result EQUAL 0 OR NOT lld_release OR NOT lld_release STREQUAL clang_release)
            message(FATAL_ERROR "${lld} is LLD '${lld_release}', not the compiler's release '${clang_release}' "
                                "(${clang}): the harness links with lld from the compiler's own LLVM release. "
                                "${lld_text}${lld_error}")
        endif()
    endif()
    set(${variable} "${lld}" PARENT_SCOPE)
endfunction()

# Stops the configure unless the link `driver` plans for `flags` (a list) runs
# `lld` on `host`. The plan is clang -### of a real source written in
# `scratch` (never the POSIX null device, which a native Windows host lacks):
# it runs nothing. Each planned job is a line ' "<program>" "<argument>" ...';
# the compile comes first, then the link (a dsymutil job, which only -g adds,
# is not the link).
function(harness_check_planned_linker driver flags lld host scratch)
    set(source "${scratch}/harness_linker_probe.cpp")
    file(WRITE "${source}" "int main() { return 0; }\n")
    execute_process(COMMAND "${driver}" ${flags} "-###" "${source}" -o "${scratch}/harness_linker_probe"
                    RESULT_VARIABLE result OUTPUT_VARIABLE output ERROR_VARIABLE jobs)
    string(REGEX MATCHALL "\n \"[^\"]+\"" programs "\n${output}\n${jobs}")
    set(linker "")
    foreach(program IN LISTS programs)
        string(REGEX REPLACE "^\n \"([^\"]+)\"$" "\\1" program "${program}")
        harness_lld_program_key(program_key "${program}" "${host}")
        get_filename_component(program_name "${program_key}" NAME)
        if(NOT program_name MATCHES "^dsymutil")
            set(linker "${program}")
        endif()
    endforeach()
    if(NOT result EQUAL 0 OR NOT linker)
        message(FATAL_ERROR "The harness could not ask ${driver} which linker its links run "
                            "(harness/cmake/llvm-check-linker.cmake): ${output}${jobs}")
    endif()
    harness_lld_same_program(same "${linker}" "${lld}" "${host}")
    if(NOT same)
        message(FATAL_ERROR "The harness links with lld of the compiler's release, ${lld} "
                            "(harness/cmake/llvm.cmake), but this configure's links run ${linker}. Remove the "
                            "setting that chooses it (CMAKE_LINKER_TYPE, -fuse-ld or --ld-path in "
                            "CMAKE_EXE_LINKER_FLAGS) or configure a fresh build tree. The planned jobs: "
                            "${output}${jobs}")
    endif()
endfunction()

# Sets `variable` to the patched ld64.lld harness/toolchain.lock pins (macOS
# links; docs/patched-linker.md), or stops the configure with
# harness/pinned_lld.py's message. `python` runs `script` (pinned_lld.py),
# which downloads the asset once (gh, else plain HTTPS), checks its SHA-256 and caches it;
# HARNESS_LLD_OVERRIDE (`override`, from the cache or the environment) names
# a local build instead, which must match the pin unless
# HARNESS_LLD_UNPINNED=1. There is no fallback to any other lld.
function(harness_pinned_lld variable python script override)
    set(command "${python}" "${script}" path)
    if(override)
        list(APPEND command --override "${override}")
    endif()
    execute_process(COMMAND ${command} RESULT_VARIABLE result OUTPUT_VARIABLE output ERROR_VARIABLE errors
                    OUTPUT_STRIP_TRAILING_WHITESPACE)
    if(NOT result EQUAL 0 OR NOT output)
        string(STRIP "${errors}" errors)
        message(FATAL_ERROR "The harness links macOS programs with the patched ld64.lld that "
                            "harness/toolchain.lock pins, and could not provide it (harness/pinned_lld.py, "
                            "docs/patched-linker.md): ${errors}")
    endif()
    if(errors)
        string(STRIP "${errors}" errors)
        message(WARNING "${errors}")
    endif()
    file(TO_CMAKE_PATH "${output}" output)
    set(${variable} "${output}" PARENT_SCOPE)
endfunction()
