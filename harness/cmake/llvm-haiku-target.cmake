# The Haiku target, for a cross build with the pinned LLVM on the Linux build
# host, read before llvm.cmake (llvm-haiku-x64.cmake includes both; GUI.Forms'
# cmake/llvm-haiku.cmake reads it before its own llvm.cmake). What it sets
# and why: llvm-haiku-x64.cmake.
set(_harness_haiku_sysroot "${HARNESS_HAIKU_SYSROOT}")
if(NOT _harness_haiku_sysroot AND DEFINED ENV{HARNESS_HAIKU_SYSROOT})
    set(_harness_haiku_sysroot "$ENV{HARNESS_HAIKU_SYSROOT}")
endif()
if(NOT _harness_haiku_sysroot AND DEFINED ENV{HARNESS_ENV_PREFIX})
    set(_harness_haiku_variable "$ENV{HARNESS_ENV_PREFIX}_HAIKU_SYSROOT")
    if(DEFINED ENV{${_harness_haiku_variable}})
        set(_harness_haiku_sysroot "$ENV{${_harness_haiku_variable}}")
    endif()
endif()
if(NOT _harness_haiku_sysroot AND DEFINED ENV{GF_TOOLCHAIN} AND EXISTS "$ENV{GF_TOOLCHAIN}/targets/haiku-x64/sysroot")
    set(_harness_haiku_sysroot "$ENV{GF_TOOLCHAIN}/targets/haiku-x64/sysroot")
endif()
foreach(_harness_haiku_required IN ITEMS boot/system/develop/lib/start_dyn.o boot/system/develop/lib/libroot.so
                                         boot/system/develop/lib/libbe.so boot/system/lib/libstdc++.so
                                         boot/system/develop/headers/os/BeBuild.h)
    if(NOT _harness_haiku_sysroot OR NOT EXISTS "${_harness_haiku_sysroot}/${_harness_haiku_required}")
        message(FATAL_ERROR "No haiku-x64 sysroot with ${_harness_haiku_required} (${_harness_haiku_sysroot}): "
                            "set HARNESS_HAIKU_SYSROOT to one copied from a Haiku installation")
    endif()
endforeach()
file(REAL_PATH "${_harness_haiku_sysroot}" _harness_haiku_sysroot)
set(HARNESS_HAIKU_SYSROOT "${_harness_haiku_sysroot}" CACHE PATH "The Haiku target's sysroot")
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_HAIKU_SYSROOT)
set(CMAKE_SYSTEM_NAME Haiku)
set(CMAKE_SYSTEM_PROCESSOR x86_64)
set(CMAKE_C_COMPILER_TARGET x86_64-unknown-haiku)
set(CMAKE_CXX_COMPILER_TARGET x86_64-unknown-haiku)
set(CMAKE_ASM_COMPILER_TARGET x86_64-unknown-haiku)
set(CMAKE_SYSROOT "${_harness_haiku_sysroot}")
set(CMAKE_USER_MAKE_RULES_OVERRIDE "${CMAKE_CURRENT_LIST_DIR}/llvm-haiku-rules.cmake")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
# The packages a build makes for itself (the stx package) are outside the
# sysroot.
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
set(ENV{PKG_CONFIG_SYSROOT_DIR} "${_harness_haiku_sysroot}")
set(ENV{PKG_CONFIG_LIBDIR} "${_harness_haiku_sysroot}/boot/system/develop/lib/pkgconfig")
set(ENV{PKG_CONFIG_PATH} "")
# CMake's Haiku platform module names no linker types; llvm.cmake asks for
# LLD (CMAKE_LINKER_TYPE), which is clang's -fuse-ld=lld here as on Linux.
set(CMAKE_C_USING_LINKER_LLD "-fuse-ld=lld")
set(CMAKE_CXX_USING_LINKER_LLD "-fuse-ld=lld")
set(CMAKE_ASM_USING_LINKER_LLD "-fuse-ld=lld")
