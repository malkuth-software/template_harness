# A glibc Linux target, for a cross build with the pinned LLVM on a Mac or on
# a Linux machine (GUI.Forms' cmake/llvm-linux.cmake reads it before its own
# llvm.cmake). A build
# that names this file takes nothing from its host: two hosts with the same
# sysroot, runtime and compiler give the compiler the same input.
#
#   the triple      x64 -> x86_64-unknown-linux-gnu,
#                   arm64 -> aarch64-unknown-linux-gnu
#                   (CMAKE_<LANG>_COMPILER_TARGET: clang's --target)
#   the sysroot     the C library, its headers, gcc's crt objects and the
#                   desktop libraries with their pkg-config files:
#                   HARNESS_LINUX_SYSROOT (cache or environment, or
#                   <HARNESS_ENV_PREFIX>_LINUX_SYSROOT), which
#                   harness/linux_sysroot.py copies from an installed system
#   the C++ runtime llvm.cmake's: <prefix>_LLVM_RUNTIME, built for the target
#
# The target: HARNESS_LINUX_TARGET (cache or environment, or
# <HARNESS_ENV_PREFIX>_LINUX_TARGET), x64 or arm64.
function(_harness_linux_setting name result)
    set(value "${HARNESS_${name}}")
    if(NOT value AND DEFINED ENV{HARNESS_${name}})
        set(value "$ENV{HARNESS_${name}}")
    endif()
    if(NOT value AND DEFINED ENV{HARNESS_ENV_PREFIX})
        set(variable "$ENV{HARNESS_ENV_PREFIX}_${name}")
        if(DEFINED ENV{${variable}})
            set(value "$ENV{${variable}}")
        endif()
    endif()
    set(${result} "${value}" PARENT_SCOPE)
endfunction()
_harness_linux_setting(LINUX_TARGET _harness_linux_target)
_harness_linux_setting(LINUX_SYSROOT _harness_linux_sysroot)
string(TOLOWER "${_harness_linux_target}" _harness_linux_target)
if(_harness_linux_target STREQUAL "x64")
    set(_harness_linux_processor "x86_64")
elseif(_harness_linux_target STREQUAL "arm64")
    set(_harness_linux_processor "aarch64")
else()
    message(FATAL_ERROR "HARNESS_LINUX_TARGET is x64 or arm64, not '${_harness_linux_target}'")
endif()
set(_harness_linux_triple "${_harness_linux_processor}-unknown-linux-gnu")
set(_harness_linux_libraries "usr/lib/${_harness_linux_processor}-linux-gnu")
foreach(_harness_linux_required IN ITEMS "${_harness_linux_libraries}/crt1.o" "${_harness_linux_libraries}/libc.so"
                                         usr/include/stdio.h)
    if(NOT _harness_linux_sysroot OR NOT EXISTS "${_harness_linux_sysroot}/${_harness_linux_required}")
        message(FATAL_ERROR "No linux-${_harness_linux_target} sysroot with ${_harness_linux_required} "
                            "(${_harness_linux_sysroot}): set HARNESS_LINUX_SYSROOT to one harness/linux_sysroot.py made")
    endif()
endforeach()
file(REAL_PATH "${_harness_linux_sysroot}" _harness_linux_sysroot)

set(HARNESS_LINUX_TARGET "${_harness_linux_target}" CACHE STRING "The Linux target: x64 or arm64")
set(HARNESS_LINUX_SYSROOT "${_harness_linux_sysroot}" CACHE PATH "The Linux target's sysroot")
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_LINUX_TARGET HARNESS_LINUX_SYSROOT)
set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR "${_harness_linux_processor}")
set(CMAKE_LIBRARY_ARCHITECTURE "${_harness_linux_processor}-linux-gnu")
foreach(_harness_linux_language C CXX ASM)
    set(CMAKE_${_harness_linux_language}_COMPILER_TARGET "${_harness_linux_triple}")
endforeach()
set(CMAKE_SYSROOT "${_harness_linux_sysroot}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
# The packages a build makes for itself (the stx package) are outside the sysroot.
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
set(ENV{PKG_CONFIG_SYSROOT_DIR} "${_harness_linux_sysroot}")
set(ENV{PKG_CONFIG_LIBDIR}
    "${_harness_linux_sysroot}/${_harness_linux_libraries}/pkgconfig:${_harness_linux_sysroot}/usr/share/pkgconfig")
set(ENV{PKG_CONFIG_PATH} "")
