# The Windows target architecture of a harness build, read before llvm22.cmake
# (llvm22-windows-arm64.cmake includes both). GUI.Forms builds two Windows
# targets on STXlib's own runtime (owner, 2026-12-05):
#   x64   -> x86_64-pc-windows-msvc,  CMAKE_SYSTEM_PROCESSOR AMD64
#   arm64 -> aarch64-pc-windows-msvc, CMAKE_SYSTEM_PROCESSOR ARM64
# No -march: windows-arm64 builds what our other arm64 targets build, clang's
# default armv8-a (owner, 2026-12-05, D3).
#
# The architecture: the HARNESS_WINDOWS_ARCH cache entry, else the
# environment's HARNESS_WINDOWS_ARCH or <HARNESS_ENV_PREFIX>_WINDOWS_ARCH,
# else the host's native machine (HARNESS_WINDOWS_NATIVE_ARCH, which
# windows_toolchain.py restore writes), else x64. Environment variables, not
# only cache entries, so that try_compile's projects see the same target.
#
# CMAKE_SYSTEM_PROCESSOR is set explicitly: on an arm64 host cmake.exe from
# the CLANG64 tree is an x64 program under emulation and would report AMD64,
# and the products branch on it (hardening, import-library machine, Skia's
# trap instruction). CMake keeps a toolchain's processor only when the
# toolchain also sets CMAKE_SYSTEM_NAME; otherwise it replaces it with the
# host's (CMakeDetermineSystem.cmake, "Build for the host platform and
# architecture by default"). So CMAKE_SYSTEM_NAME is set for every build but
# the x64 build on an x64 Windows host (left exactly as before), and setting
# it would mark the build as cross compiling, so a native arm64 build sets
# CMAKE_CROSSCOMPILING FALSE itself (and the host's system version) and still
# runs what it builds (the form compiler, the tests).
set(_harness_windows_arch "${HARNESS_WINDOWS_ARCH}")
if(NOT _harness_windows_arch AND DEFINED ENV{HARNESS_WINDOWS_ARCH})
    set(_harness_windows_arch "$ENV{HARNESS_WINDOWS_ARCH}")
endif()
if(NOT _harness_windows_arch AND DEFINED ENV{HARNESS_ENV_PREFIX})
    set(_harness_windows_arch_variable "$ENV{HARNESS_ENV_PREFIX}_WINDOWS_ARCH")
    if(DEFINED ENV{${_harness_windows_arch_variable}})
        set(_harness_windows_arch "$ENV{${_harness_windows_arch_variable}}")
    endif()
endif()
set(_harness_windows_native "$ENV{HARNESS_WINDOWS_NATIVE_ARCH}")
if(NOT _harness_windows_native)
    set(_harness_windows_native "x64")
endif()
if(NOT _harness_windows_arch)
    set(_harness_windows_arch "${_harness_windows_native}")
endif()
string(TOLOWER "${_harness_windows_arch}" _harness_windows_arch)
if(_harness_windows_arch STREQUAL "x64")
    set(_harness_windows_triple "x86_64-pc-windows-msvc")
    set(_harness_windows_processor "AMD64")
elseif(_harness_windows_arch STREQUAL "arm64")
    set(_harness_windows_triple "aarch64-pc-windows-msvc")
    set(_harness_windows_processor "ARM64")
else()
    message(FATAL_ERROR "HARNESS_WINDOWS_ARCH is x64 or arm64, not ${_harness_windows_arch}")
endif()
set(HARNESS_WINDOWS_ARCH "${_harness_windows_arch}" CACHE STRING "The Windows target: x64 or arm64")
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_WINDOWS_ARCH)
set(CMAKE_C_COMPILER_TARGET "${_harness_windows_triple}")
set(CMAKE_CXX_COMPILER_TARGET "${_harness_windows_triple}")
set(CMAKE_SYSTEM_PROCESSOR "${_harness_windows_processor}")
if(NOT CMAKE_HOST_WIN32 OR NOT _harness_windows_arch STREQUAL _harness_windows_native)
    set(CMAKE_SYSTEM_NAME Windows)
elseif(NOT _harness_windows_arch STREQUAL "x64")
    set(CMAKE_SYSTEM_NAME Windows)
    set(CMAKE_CROSSCOMPILING FALSE)
    if(NOT DEFINED CMAKE_SYSTEM_VERSION)
        set(CMAKE_SYSTEM_VERSION "${CMAKE_HOST_SYSTEM_VERSION}")
    endif()
endif()
