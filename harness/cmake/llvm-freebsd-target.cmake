# A FreeBSD target, for a cross build with the pinned LLVM on the Linux
# build host (template_harness runner/nuc) or the M4, read before llvm.cmake
# (llvm-freebsd-arm64.cmake and llvm-freebsd-x64.cmake include both). The
# NUC compiles freebsd-arm64 for the Raspberry Pi 4 test host and
# freebsd-x64 for the amd64 test-host VM; both run what they receive
# (STXlib appliance/C2_DESIGN.md, "Test host").
#
# Three target-specific parts, each named by the target alone:
#   the triple      x64 -> x86_64-unknown-freebsd15.2,
#                   arm64 -> aarch64-unknown-freebsd15.2
#                   (CMAKE_<LANG>_COMPILER_TARGET: clang's --target; the
#                   version names the release the sysroot is)
#   the sysroot     FreeBSD 15.2's base headers and libraries, pinned in
#                   harness/toolchain.lock [freebsd_sysroot."<arch>"] and
#                   unpacked by harness/freebsd_sysroot.py: HARNESS_FREEBSD_SYSROOT
#                   (cache or environment, or <HARNESS_ENV_PREFIX>_FREEBSD_SYSROOT),
#                   else $GF_TOOLCHAIN/targets/freebsd-<arch>/sysroot, the build
#                   host's toolchain volume (CMAKE_SYSROOT: clang's --sysroot)
#   the link        lld (llvm.cmake) with the base's crt objects, libc,
#                   libthr and its C++ runtime: libc++ over libcxxrt, the
#                   FreeBSD system's own (-stdlib=libc++ is clang's FreeBSD
#                   default), linked as shared libraries the target has in
#                   /lib and /usr/lib. llvm.cmake reads no <prefix>_LLVM_RUNTIME
#                   for FreeBSD.
#
# The target: HARNESS_FREEBSD_TARGET (cache or environment, or
# <HARNESS_ENV_PREFIX>_FREEBSD_TARGET in the environment), x64 or arm64.
# The base has no X11 and no pkg-config files: pkg-config sees the sysroot
# only (libdata/pkgconfig), so a product's optional packages are found
# absent rather than taken from the host.
set(_harness_freebsd_target "${HARNESS_FREEBSD_TARGET}")
if(NOT _harness_freebsd_target AND DEFINED ENV{HARNESS_FREEBSD_TARGET})
    set(_harness_freebsd_target "$ENV{HARNESS_FREEBSD_TARGET}")
endif()
if(NOT _harness_freebsd_target AND DEFINED ENV{HARNESS_ENV_PREFIX})
    set(_harness_freebsd_variable "$ENV{HARNESS_ENV_PREFIX}_FREEBSD_TARGET")
    if(DEFINED ENV{${_harness_freebsd_variable}})
        set(_harness_freebsd_target "$ENV{${_harness_freebsd_variable}}")
    endif()
endif()
string(TOLOWER "${_harness_freebsd_target}" _harness_freebsd_target)
set(_harness_freebsd_release "15.2")
if(_harness_freebsd_target STREQUAL "x64")
    set(_harness_freebsd_processor "amd64")
    set(_harness_freebsd_triple "x86_64-unknown-freebsd${_harness_freebsd_release}")
elseif(_harness_freebsd_target STREQUAL "arm64")
    set(_harness_freebsd_processor "aarch64")
    set(_harness_freebsd_triple "aarch64-unknown-freebsd${_harness_freebsd_release}")
else()
    message(FATAL_ERROR "HARNESS_FREEBSD_TARGET is x64 or arm64, not '${_harness_freebsd_target}'")
endif()

set(_harness_freebsd_sysroot "${HARNESS_FREEBSD_SYSROOT}")
if(NOT _harness_freebsd_sysroot AND DEFINED ENV{HARNESS_FREEBSD_SYSROOT})
    set(_harness_freebsd_sysroot "$ENV{HARNESS_FREEBSD_SYSROOT}")
endif()
if(NOT _harness_freebsd_sysroot AND DEFINED ENV{HARNESS_ENV_PREFIX})
    set(_harness_freebsd_variable "$ENV{HARNESS_ENV_PREFIX}_FREEBSD_SYSROOT")
    if(DEFINED ENV{${_harness_freebsd_variable}})
        set(_harness_freebsd_sysroot "$ENV{${_harness_freebsd_variable}}")
    endif()
endif()
if(NOT _harness_freebsd_sysroot AND DEFINED ENV{GF_TOOLCHAIN}
   AND EXISTS "$ENV{GF_TOOLCHAIN}/targets/freebsd-${_harness_freebsd_target}/sysroot")
    set(_harness_freebsd_sysroot "$ENV{GF_TOOLCHAIN}/targets/freebsd-${_harness_freebsd_target}/sysroot")
endif()
foreach(_harness_freebsd_required IN ITEMS usr/lib/crt1.o usr/lib/libc++.so usr/lib/libcxxrt.so
                                           usr/include/c++/v1/__config usr/include/sys/param.h)
    if(NOT _harness_freebsd_sysroot OR NOT EXISTS "${_harness_freebsd_sysroot}/${_harness_freebsd_required}")
        message(FATAL_ERROR "No freebsd-${_harness_freebsd_target} sysroot with ${_harness_freebsd_required} "
                            "(${_harness_freebsd_sysroot}): set HARNESS_FREEBSD_SYSROOT to one "
                            "harness/freebsd_sysroot.py unpacked")
    endif()
endforeach()
file(REAL_PATH "${_harness_freebsd_sysroot}" _harness_freebsd_sysroot)

set(HARNESS_FREEBSD_TARGET "${_harness_freebsd_target}" CACHE STRING "The FreeBSD target: x64 or arm64")
set(HARNESS_FREEBSD_SYSROOT "${_harness_freebsd_sysroot}" CACHE PATH "The FreeBSD target's sysroot")
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_FREEBSD_TARGET HARNESS_FREEBSD_SYSROOT)
set(CMAKE_SYSTEM_NAME FreeBSD)
set(CMAKE_SYSTEM_VERSION "${_harness_freebsd_release}")
set(CMAKE_SYSTEM_PROCESSOR "${_harness_freebsd_processor}")
set(CMAKE_C_COMPILER_TARGET "${_harness_freebsd_triple}")
set(CMAKE_CXX_COMPILER_TARGET "${_harness_freebsd_triple}")
set(CMAKE_ASM_COMPILER_TARGET "${_harness_freebsd_triple}")
set(CMAKE_SYSROOT "${_harness_freebsd_sysroot}")
set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE BOTH)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE BOTH)
set(ENV{PKG_CONFIG_SYSROOT_DIR} "${_harness_freebsd_sysroot}")
set(ENV{PKG_CONFIG_LIBDIR}
    "${_harness_freebsd_sysroot}/usr/libdata/pkgconfig:${_harness_freebsd_sysroot}/usr/local/libdata/pkgconfig")
set(ENV{PKG_CONFIG_PATH} "")
