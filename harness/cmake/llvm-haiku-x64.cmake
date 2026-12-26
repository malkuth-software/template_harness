# The haiku-x64 target, x86_64-unknown-haiku (Haiku R1/beta6), cross-compiled
# on the Linux build host with the pinned LLVM against a sysroot copied from
# a Haiku installation: /boot/system/develop/{headers,lib,tools/lib} and
# /boot/system/lib, kept at the same paths under the sysroot, the layout
# clang's Haiku driver reads (clang/lib/Driver/ToolChains/Haiku.cpp).
#
#   the triple      x86_64-unknown-haiku (CMAKE_<LANG>_COMPILER_TARGET)
#   the sysroot     HARNESS_HAIKU_SYSROOT (cache or environment, or
#                   <HARNESS_ENV_PREFIX>_HAIKU_SYSROOT), else
#                   $GF_TOOLCHAIN/targets/haiku-x64/sysroot
#   the link        lld with Haiku's crt objects (crti, start_dyn,
#                   init_term_dyn, gcc's crtbeginS), libroot and the
#                   system's C++ runtime: libstdc++ from Haiku's gcc
#                   package (the C++ ABI of libbe and every Application
#                   Kit library, so a program that opens a window cannot
#                   carry a second C++ runtime), shared, as Haiku links it.
#                   llvm.cmake reads no <prefix>_LLVM_RUNTIME for Haiku.
#
# Pass as -DCMAKE_TOOLCHAIN_FILE=.../llvm-haiku-x64.cmake. The programs a
# build runs come from a native tree.
include("${CMAKE_CURRENT_LIST_DIR}/llvm-haiku-target.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/llvm.cmake")
