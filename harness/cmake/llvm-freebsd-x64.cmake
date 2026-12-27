# The freebsd-x64 target, x86_64-unknown-freebsd15.2, cross-compiled on the
# Linux build host or the M4 for the amd64 test-host VM on the NUC. Pass as
# -DCMAKE_TOOLCHAIN_FILE=.../llvm-freebsd-x64.cmake with the sysroot
# harness/freebsd_sysroot.py unpacks (llvm-freebsd-target.cmake says where
# it is looked for). The programs a build runs come from a native tree.
set(HARNESS_FREEBSD_TARGET "x64" CACHE STRING "The FreeBSD target: x64 or arm64")
include("${CMAKE_CURRENT_LIST_DIR}/llvm-freebsd-target.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/llvm.cmake")
