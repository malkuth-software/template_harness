# Pass to the provider AND consumer: -DCMAKE_TOOLCHAIN_FILE=.../llvm22.cmake.
# CC/CXX names intentionally match ccache's content-checked compiler identity.
# On macOS and Linux the libc++ runtime prefix comes from <prefix>_LLVM_RUNTIME,
# where <prefix> is the environment's HARNESS_ENV_PREFIX (the project file's
# env_prefix: GUI_FORMS_LLVM_RUNTIME for GUI.Forms), else HARNESS_LLVM_RUNTIME.
# An environment variable, not a cache entry, so try_compile sees it too.
find_program(_harness_clang NAMES clang REQUIRED)
find_program(_harness_clangxx NAMES clang++ REQUIRED)
set(CMAKE_C_COMPILER "${_harness_clang}" CACHE FILEPATH "LLVM C driver")
set(CMAKE_CXX_COMPILER "${_harness_clangxx}" CACHE FILEPATH "LLVM C++ driver")
set(CMAKE_OBJCXX_COMPILER "${_harness_clangxx}" CACHE FILEPATH "LLVM Objective-C++ driver")

# The linker is LLVM's lld from the compiler's own release (owner,
# 2026-11-29: one pinned system, lld on every platform): ld64.lld on macOS,
# ld.lld on Linux and for MSYS2 CLANG64's *-windows-gnu, lld-link for
# *-windows-msvc, as GUI.Forms' cmake/llvm22.cmake does. It is named by
# path, never looked up on PATH: -fuse-ld=lld tells the driver the linker is
# lld (on macOS the driver then passes -platform_version with the deployment
# target and the SDK version), and --ld-path names the program and takes
# precedence over any -fuse-ld a later flag adds. The program keeps its own
# name (ld64.lld, ld.lld), never its link target, since lld picks its flavour
# by that name. It is looked for beside clang, also through clang's symbolic
# link (apt.llvm.org's lld-22 in /usr/lib/llvm-22/bin, Alpine's lld22 in
# /usr/lib/llvm22/bin), and on macOS in Homebrew's lld@22 keg, which Homebrew
# keeps beside llvm@22 since it split lld out (the same 22.1.8 source).
# HARNESS_LLD (cache or environment) names another; its release must be
# clang's. CMAKE_LINKER_TYPE (CMake 3.29 and later) says LLD too.
# llvm22-check-linker.cmake, run after project() as CMAKE_PROJECT_INCLUDE,
# refuses a configure whose links would run any other linker.
# harness/compiler_identity.py looks in the same places.
# The program's name follows the target (llvm22-lld-name.cmake): lld-link
# for *-windows-msvc, ld.lld for *-windows-gnu (MSYS2 CLANG64) and Linux,
# ld64.lld on macOS. The triple is the toolchain's CMAKE_<LANG>_COMPILER_TARGET,
# else, when Windows is the host or the target, what clang links for by
# default (-print-target-triple, which compiles nothing).
include("${CMAKE_CURRENT_LIST_DIR}/llvm22-lld-name.cmake")
set(_harness_target_triple "${CMAKE_C_COMPILER_TARGET}")
if(NOT _harness_target_triple)
    set(_harness_target_triple "${CMAKE_CXX_COMPILER_TARGET}")
endif()
if(NOT _harness_target_triple AND (CMAKE_HOST_WIN32 OR CMAKE_SYSTEM_NAME STREQUAL "Windows"))
    execute_process(COMMAND "${_harness_clang}" -print-target-triple OUTPUT_VARIABLE _harness_target_triple
                    OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
endif()
harness_lld_name(_harness_lld_name "${CMAKE_HOST_SYSTEM_NAME}" "${_harness_target_triple}")
get_property(_harness_in_try_compile GLOBAL PROPERTY IN_TRY_COMPILE)
if(NOT HARNESS_LLD AND DEFINED ENV{HARNESS_LLD})
    file(TO_CMAKE_PATH "$ENV{HARNESS_LLD}" HARNESS_LLD)
endif()
if(NOT HARNESS_LLD)
    get_filename_component(_harness_llvm_bin "${_harness_clang}" DIRECTORY)
    file(REAL_PATH "${_harness_clang}" _harness_clang_real)
    get_filename_component(_harness_llvm_bin_real "${_harness_clang_real}" DIRECTORY)
    set(_harness_lld_hints "${_harness_llvm_bin}" "${_harness_llvm_bin_real}")
    if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Darwin")
        # <prefix>/opt/llvm@22/bin -> <prefix>/opt/lld@22/bin, and
        # <prefix>/Cellar/llvm@22/<version>/bin -> the same. Taken apart by
        # name (cmake_path), not through "..", which the file system would
        # resolve after following opt/llvm@22's symbolic link.
        cmake_path(GET _harness_llvm_bin PARENT_PATH _harness_lld_keg)
        cmake_path(GET _harness_lld_keg PARENT_PATH _harness_lld_keg)
        list(APPEND _harness_lld_hints "${_harness_lld_keg}/lld@22/bin")
        set(_harness_lld_keg "${_harness_llvm_bin_real}")
        foreach(_harness_level RANGE 1 4)
            cmake_path(GET _harness_lld_keg PARENT_PATH _harness_lld_keg)
        endforeach()
        list(APPEND _harness_lld_hints "${_harness_lld_keg}/opt/lld@22/bin")
    endif()
    find_program(_harness_lld_found NAMES ${_harness_lld_name} HINTS ${_harness_lld_hints} NO_DEFAULT_PATH NO_CACHE)
    if(NOT _harness_lld_found)
        message(FATAL_ERROR "No ${_harness_lld_name} beside ${_harness_clang}: the harness links with lld from the "
                            "compiler's LLVM release (Debian and Ubuntu: lld-22 from apt.llvm.org; Alpine: lld22; "
                            "Homebrew: lld@22), or set HARNESS_LLD to it")
    endif()
    get_filename_component(HARNESS_LLD "${_harness_lld_found}" ABSOLUTE)
endif()
harness_lld_name_matches(_harness_lld_name_ok "${HARNESS_LLD}" "${_harness_lld_name}")
if(NOT _harness_lld_name_ok)
    message(FATAL_ERROR "HARNESS_LLD is ${HARNESS_LLD}; for this target (${_harness_target_triple}, on "
                        "${CMAKE_HOST_SYSTEM_NAME}) the linker is lld's ${_harness_lld_name}")
endif()
# The release check runs once per configure, not in each try_compile, which
# receives HARNESS_LLD already checked (CMAKE_TRY_COMPILE_PLATFORM_VARIABLES).
if(NOT _harness_in_try_compile)
    execute_process(COMMAND "${_harness_clang}" --version OUTPUT_VARIABLE _harness_clang_version_text
                    ERROR_QUIET COMMAND_ERROR_IS_FATAL ANY)
    string(REGEX MATCH "clang version ([0-9]+\\.[0-9]+\\.[0-9]+)" _harness_matched "${_harness_clang_version_text}")
    set(_harness_clang_release "${CMAKE_MATCH_1}")
    execute_process(COMMAND "${HARNESS_LLD}" --version OUTPUT_VARIABLE _harness_lld_version_text
                    ERROR_VARIABLE _harness_lld_version_error RESULT_VARIABLE _harness_lld_version_result)
    string(REGEX MATCH "LLD ([0-9]+\\.[0-9]+\\.[0-9]+)" _harness_matched "${_harness_lld_version_text}")
    set(_harness_lld_release "${CMAKE_MATCH_1}")
    if(NOT _harness_lld_version_result EQUAL 0 OR NOT _harness_lld_release
       OR NOT _harness_lld_release STREQUAL _harness_clang_release)
        message(FATAL_ERROR "${HARNESS_LLD} is LLD '${_harness_lld_release}', not the compiler's release "
                            "'${_harness_clang_release}' (${_harness_clang}): the harness links with lld from the "
                            "compiler's own LLVM release. ${_harness_lld_version_text}${_harness_lld_version_error}")
    endif()
endif()
set(HARNESS_LLD "${HARNESS_LLD}" CACHE FILEPATH "lld of the compiler's LLVM release (harness/cmake/llvm22.cmake)" FORCE)
set(CMAKE_LINKER "${HARNESS_LLD}" CACHE FILEPATH "LLVM linker (harness/cmake/llvm22.cmake)" FORCE)
if(CMAKE_VERSION VERSION_GREATER_EQUAL 3.29)
    set(CMAKE_LINKER_TYPE LLD)
endif()
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_LLD)
set(_harness_use_lld "-fuse-ld=lld \"--ld-path=${HARNESS_LLD}\"")
if(NOT DEFINED CMAKE_PROJECT_INCLUDE)
    set(CMAKE_PROJECT_INCLUDE "${CMAKE_CURRENT_LIST_DIR}/llvm22-check-linker.cmake")
endif()

if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Darwin")
    execute_process(COMMAND xcrun --show-sdk-path OUTPUT_VARIABLE _harness_sdk
                    OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
    set(CMAKE_OSX_SYSROOT "${_harness_sdk}" CACHE PATH "Selected Xcode SDK")
    set(CMAKE_OSX_ARCHITECTURES arm64 CACHE STRING "Supported Apple architecture")
    set(CMAKE_OSX_DEPLOYMENT_TARGET 14.0 CACHE STRING "Minimum supported macOS")
    if(DEFINED ENV{HARNESS_ENV_PREFIX})
        set(_harness_runtime_variable "$ENV{HARNESS_ENV_PREFIX}_LLVM_RUNTIME")
    else()
        set(_harness_runtime_variable HARNESS_LLVM_RUNTIME)
    endif()
    if(NOT DEFINED ENV{${_harness_runtime_variable}})
        message(FATAL_ERROR "Set ${_harness_runtime_variable} to the LLVM 22.1.8 macOS 14 runtime prefix")
    endif()
    file(TO_CMAKE_PATH "$ENV{${_harness_runtime_variable}}" _harness_runtime)
    set(_harness_cxx "-stdlib=libc++ -nostdinc++ -isystem \"${_harness_runtime}/include/c++/v1\"")
    set(CMAKE_CXX_FLAGS_INIT "${_harness_cxx}")
    set(CMAKE_OBJCXX_FLAGS_INIT "${_harness_cxx}")
    # ld64.lld writes the ad-hoc code signature arm64 macOS requires of every
    # executable and dylib by default; -adhoc_codesign says so explicitly.
    #
    # One module per program: when the runtime tree carries the static
    # archives (build_macos_runtimes.py builds them, hermetic), libc++,
    # libc++abi and libunwind are linked statically, as on Linux and Windows,
    # and a program depends only on system libraries. A tree with dylibs only
    # is linked through them and the rpath. HARNESS_STATIC_CXX_RUNTIME says
    # which, for checks that refuse a shared C++ runtime.
    if(EXISTS "${_harness_runtime}/lib/libc++.a" AND EXISTS "${_harness_runtime}/lib/libc++abi.a"
       AND EXISTS "${_harness_runtime}/lib/libunwind.a")
        set(_harness_link "${_harness_use_lld} -Wl,-adhoc_codesign -nostdlib++")
        set(CMAKE_CXX_STANDARD_LIBRARIES_INIT
            "\"${_harness_runtime}/lib/libc++.a\" \"${_harness_runtime}/lib/libc++abi.a\" \"${_harness_runtime}/lib/libunwind.a\"")
        set(CMAKE_OBJCXX_STANDARD_LIBRARIES_INIT "${CMAKE_CXX_STANDARD_LIBRARIES_INIT}")
        set(HARNESS_STATIC_CXX_RUNTIME ON CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm22.cmake)" FORCE)
    else()
        set(_harness_link "${_harness_use_lld} -Wl,-adhoc_codesign -L\"${_harness_runtime}/lib\" -Wl,-rpath,\"${_harness_runtime}/lib\" -lunwind")
        set(HARNESS_STATIC_CXX_RUNTIME OFF CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm22.cmake)" FORCE)
    endif()
    set(CMAKE_EXE_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_SHARED_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_MODULE_LINKER_FLAGS_INIT "${_harness_link}")
elseif(CMAKE_HOST_SYSTEM_NAME STREQUAL "Linux")
    # The C++ runtime is the harness's own on every Linux, glibc or musl:
    # build_linux_runtimes.py builds libc++, libc++abi and libunwind from the
    # pinned LLVM as position-independent, hermetic static archives, so a
    # shared library (a C ABI library) can carry them and exports none of
    # their symbols. A distribution's archives are refused: they need not be
    # position independent (Alpine's libc++abi.a is not) and differ between
    # distributions. The distribution's clang is only the bootstrap compiler.
    if(DEFINED ENV{HARNESS_ENV_PREFIX})
        set(_harness_runtime_variable "$ENV{HARNESS_ENV_PREFIX}_LLVM_RUNTIME")
    else()
        set(_harness_runtime_variable HARNESS_LLVM_RUNTIME)
    endif()
    if(NOT DEFINED ENV{${_harness_runtime_variable}})
        message(FATAL_ERROR "Set ${_harness_runtime_variable} to the LLVM 22.1.8 Linux runtime prefix "
                            "(harness/build_linux_runtimes.py)")
    endif()
    file(TO_CMAKE_PATH "$ENV{${_harness_runtime_variable}}" _harness_runtime)
    foreach(_harness_required IN ITEMS lib/libc++.a lib/libc++abi.a lib/libunwind.a include/c++/v1/__config_site
                                       runtime-manifest.json)
        if(NOT EXISTS "${_harness_runtime}/${_harness_required}")
            message(FATAL_ERROR "${_harness_runtime_variable} (${_harness_runtime}) lacks ${_harness_required}; "
                                "build it with harness/build_linux_runtimes.py")
        endif()
    endforeach()
    set(_harness_cxx "-stdlib=libc++ -nostdinc++ -isystem \"${_harness_runtime}/include/c++/v1\"")
    set(CMAKE_CXX_FLAGS_INIT "${_harness_cxx}")
    # -nostdlib++ also drops the -lm the driver adds for C++; libc++ needs it.
    set(_harness_link "${_harness_use_lld} -nostdlib++")
    set(CMAKE_CXX_STANDARD_LIBRARIES_INIT
        "\"${_harness_runtime}/lib/libc++.a\" \"${_harness_runtime}/lib/libc++abi.a\" \"${_harness_runtime}/lib/libunwind.a\" -lm")
    set(HARNESS_STATIC_CXX_RUNTIME ON CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm22.cmake)" FORCE)
    set(CMAKE_EXE_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_SHARED_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_MODULE_LINKER_FLAGS_INIT "${_harness_link}")
endif()
# A link variable given on the command line (or cached by a tree configured
# before lld was pinned) replaces the _INIT flags above: it gets the lld
# flags appended once, until it names --ld-path. llvm22-check-linker.cmake
# refuses a tree whose --ld-path names another program.
foreach(_harness_variable CMAKE_EXE_LINKER_FLAGS CMAKE_SHARED_LINKER_FLAGS CMAKE_MODULE_LINKER_FLAGS)
    if(DEFINED CACHE{${_harness_variable}} AND NOT "$CACHE{${_harness_variable}}" MATCHES "--ld-path=")
        set(${_harness_variable} "$CACHE{${_harness_variable}} ${_harness_use_lld}" CACHE STRING
            "Flags with the pinned lld (harness/cmake/llvm22.cmake)" FORCE)
    endif()
endforeach()
