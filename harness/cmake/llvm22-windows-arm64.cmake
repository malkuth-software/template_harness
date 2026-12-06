# The windows-arm64 target, aarch64-pc-windows-msvc, for a harness build
# (owner, 2026-12-05). Pass as -DCMAKE_TOOLCHAIN_FILE=.../llvm22-windows-arm64.cmake.
# On an arm64 host it is a native build with the pinned native LLVM
# (windows_llvm_native.json, first on PATH after windows_toolchain.py
# restore); on an x64 host it cross-compiles with the CLANG64 clang, and the
# programs a build runs come from a native tree (a product's host-tools
# setting). A product's own Windows toolchain file (GUI.Forms'
# cmake/llvm22-windows-msvc.cmake, GUI_FORMS_WINDOWS_ARCH) does the same for
# its own runtime.
set(HARNESS_WINDOWS_ARCH "arm64" CACHE STRING "The Windows target: x64 or arm64")
include("${CMAKE_CURRENT_LIST_DIR}/llvm22-windows-target.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/llvm22.cmake")
