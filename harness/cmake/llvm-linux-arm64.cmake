# The linux-arm64 target, aarch64-linux-gnu, cross-compiled on an x64 Linux
# host. Pass as -DCMAKE_TOOLCHAIN_FILE=.../llvm-linux-arm64.cmake, with the
# arm64 runtime in <prefix>_LLVM_RUNTIME (llvm-23.1.7-linux-aarch64-glibc) and
# the sysroot from runner/nuc/target-sysroot.sh (llvm-linux-target.cmake says
# where it is looked for). The programs a build runs come from a native tree
# (a product's host-tools setting), and the build host packs what it built for
# the arm64 test host to run.
set(HARNESS_LINUX_TARGET "arm64" CACHE STRING "The Linux target: x64 or arm64")
include("${CMAKE_CURRENT_LIST_DIR}/llvm-linux-target.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/llvm.cmake")
