# A Linux target other than the host's, for a cross build with the pinned
# LLVM, read before llvm.cmake (llvm-linux-arm64.cmake includes both). The
# Linux build host (template_harness runner/nuc) compiles linux-arm64 this way
# for the arm64 test host, which only runs what it receives.
#
# Three target-specific parts, each named by the target alone, so another
# target is one more line here and one more directory on the build host:
#   the triple      x64 -> x86_64-linux-gnu, arm64 -> aarch64-linux-gnu
#                   (CMAKE_<LANG>_COMPILER_TARGET: clang's --target)
#   the sysroot     Ubuntu 24.04 for the target with the toolkit's development
#                   packages (runner/nuc/target-sysroot.sh): HARNESS_LINUX_SYSROOT
#                   (cache or environment, or <HARNESS_ENV_PREFIX>_LINUX_SYSROOT),
#                   else $GF_TOOLCHAIN/targets/linux-<arch>/sysroot, the build
#                   host's toolchain volume (CMAKE_SYSROOT: clang's --sysroot)
#   the link        lld (llvm.cmake) with the sysroot's GCC 13 crt objects and
#                   libgcc, which clang finds under the sysroot, and the
#                   harness's static libc++ for the target (<prefix>_LLVM_RUNTIME,
#                   llvm-23.1.7-linux-<arch>-glibc, which llvm.cmake reads)
#
# The target: HARNESS_LINUX_TARGET (cache or environment, or
# <HARNESS_ENV_PREFIX>_LINUX_TARGET in the environment), x64 or arm64.
# Environment variables as well as cache entries, so try_compile's projects
# see the same target. pkg-config reads the sysroot's .pc files only, with
# their paths moved under the sysroot; programs (wayland-scanner, glib's
# generators, the products' build-time tools) are the host's.
set(_harness_linux_target "${HARNESS_LINUX_TARGET}")
if(NOT _harness_linux_target AND DEFINED ENV{HARNESS_LINUX_TARGET})
    set(_harness_linux_target "$ENV{HARNESS_LINUX_TARGET}")
endif()
if(NOT _harness_linux_target AND DEFINED ENV{HARNESS_ENV_PREFIX})
    set(_harness_linux_variable "$ENV{HARNESS_ENV_PREFIX}_LINUX_TARGET")
    if(DEFINED ENV{${_harness_linux_variable}})
        set(_harness_linux_target "$ENV{${_harness_linux_variable}}")
    endif()
endif()
string(TOLOWER "${_harness_linux_target}" _harness_linux_target)
if(_harness_linux_target STREQUAL "x64")
    set(_harness_linux_multiarch "x86_64-linux-gnu")
    set(_harness_linux_processor "x86_64")
elseif(_harness_linux_target STREQUAL "arm64")
    set(_harness_linux_multiarch "aarch64-linux-gnu")
    set(_harness_linux_processor "aarch64")
else()
    message(FATAL_ERROR "HARNESS_LINUX_TARGET is x64 or arm64, not '${_harness_linux_target}'")
endif()

set(_harness_linux_sysroot "${HARNESS_LINUX_SYSROOT}")
if(NOT _harness_linux_sysroot AND DEFINED ENV{HARNESS_LINUX_SYSROOT})
    set(_harness_linux_sysroot "$ENV{HARNESS_LINUX_SYSROOT}")
endif()
if(NOT _harness_linux_sysroot AND DEFINED ENV{HARNESS_ENV_PREFIX})
    set(_harness_linux_variable "$ENV{HARNESS_ENV_PREFIX}_LINUX_SYSROOT")
    if(DEFINED ENV{${_harness_linux_variable}})
        set(_harness_linux_sysroot "$ENV{${_harness_linux_variable}}")
    endif()
endif()
if(NOT _harness_linux_sysroot AND DEFINED ENV{GF_TOOLCHAIN}
   AND EXISTS "$ENV{GF_TOOLCHAIN}/targets/linux-${_harness_linux_target}/sysroot")
    set(_harness_linux_sysroot "$ENV{GF_TOOLCHAIN}/targets/linux-${_harness_linux_target}/sysroot")
endif()
if(NOT _harness_linux_sysroot OR NOT EXISTS "${_harness_linux_sysroot}/usr/lib/${_harness_linux_multiarch}/crt1.o")
    message(FATAL_ERROR "No linux-${_harness_linux_target} sysroot (${_harness_linux_sysroot}): set "
                        "HARNESS_LINUX_SYSROOT to one runner/nuc/target-sysroot.sh made")
endif()
file(REAL_PATH "${_harness_linux_sysroot}" _harness_linux_sysroot)

set(HARNESS_LINUX_TARGET "${_harness_linux_target}" CACHE STRING "The Linux target: x64 or arm64")
set(HARNESS_LINUX_SYSROOT "${_harness_linux_sysroot}" CACHE PATH "The Linux target's sysroot")
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_LINUX_TARGET HARNESS_LINUX_SYSROOT)
set(CMAKE_SYSTEM_NAME Linux)
set(CMAKE_SYSTEM_PROCESSOR "${_harness_linux_processor}")
set(CMAKE_C_COMPILER_TARGET "${_harness_linux_multiarch}")
set(CMAKE_CXX_COMPILER_TARGET "${_harness_linux_multiarch}")
set(CMAKE_ASM_COMPILER_TARGET "${_harness_linux_multiarch}")
set(CMAKE_SYSROOT "${_harness_linux_sysroot}")
set(CMAKE_LIBRARY_ARCHITECTURE "${_harness_linux_multiarch}")
# Programs are the host's. Libraries, headers and packages: the sysroot
# first, then the paths as given, since a product's own prefixes (its stx
# package, an installed SDK a consumer builds against) are outside the
# sysroot. The host has no target libraries of its own to find instead: its
# multiarch directory is another (CMAKE_LIBRARY_ARCHITECTURE), and lld
# refuses an object of the wrong machine.
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
set(ENV{PKG_CONFIG_SYSROOT_DIR} "${_harness_linux_sysroot}")
set(ENV{PKG_CONFIG_LIBDIR}
    "${_harness_linux_sysroot}/usr/lib/${_harness_linux_multiarch}/pkgconfig:${_harness_linux_sysroot}/usr/share/pkgconfig")
set(ENV{PKG_CONFIG_PATH} "")
