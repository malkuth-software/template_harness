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
# Frame records: the Windows arm64 ABI keeps the x29 frame-record chain for
# fast stack walks, but clang omits frame pointers on Windows arm64 (as on
# x64, it counts on the unwind data). Built that way, RtlCaptureStackBackTrace
# returned only ntdll's RtlUserThreadStart on windows-11-arm (STXlib's
# images_tests, run 47604473048), so a fail-fast trace showed none of the
# program's frames. Every consumer of this toolchain keeps them. Appended
# after llvm22.cmake, which sets the flags on macOS and Linux hosts.
if(_harness_windows_arch STREQUAL "arm64")
    string(APPEND CMAKE_C_FLAGS_INIT " -fno-omit-frame-pointer")
    string(APPEND CMAKE_CXX_FLAGS_INIT " -fno-omit-frame-pointer")
endif()
