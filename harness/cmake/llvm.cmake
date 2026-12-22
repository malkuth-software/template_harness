# Pass to the provider AND consumer: -DCMAKE_TOOLCHAIN_FILE=.../llvm.cmake.
# CC/CXX names intentionally match ccache's content-checked compiler identity.
# On macOS and Linux the libc++ runtime prefix comes from <prefix>_LLVM_RUNTIME
# (a FreeBSD target uses its sysroot's own libc++, llvm-freebsd-target.cmake),
# where <prefix> is the environment's HARNESS_ENV_PREFIX (the project file's
# env_prefix: GUI_FORMS_LLVM_RUNTIME for GUI.Forms), else HARNESS_LLVM_RUNTIME.
# An environment variable, not a cache entry, so try_compile sees it too.
find_program(_harness_clang NAMES clang REQUIRED)
find_program(_harness_clangxx NAMES clang++ REQUIRED)
set(CMAKE_C_COMPILER "${_harness_clang}" CACHE FILEPATH "LLVM C driver")
set(CMAKE_CXX_COMPILER "${_harness_clangxx}" CACHE FILEPATH "LLVM C++ driver")
set(CMAKE_OBJCXX_COMPILER "${_harness_clangxx}" CACHE FILEPATH "LLVM Objective-C++ driver")

# The linker is LLVM's lld from the compiler's own release (owner,
# 2026-11-29: one pinned system, lld on every platform): ld64.lld on macOS,
# ld.lld on Linux and for MinGW-w64's *-windows-gnu, lld-link for
# *-windows-msvc, as GUI.Forms' cmake/llvm.cmake does. It is named by
# path, never looked up on PATH: -fuse-ld=lld tells the driver the linker is
# lld (on macOS the driver then passes -platform_version with the deployment
# target and the SDK version), and --ld-path names the program and takes
# precedence over any -fuse-ld a later flag adds. The program keeps its own
# name (ld64.lld, ld.lld), never its link target, since lld picks its flavour
# by that name. It is looked for beside clang, also through clang's symbolic
# link (the pinned release archive's ld.lld in /usr/lib/llvm-23/bin, Alpine's lld23 in
# /usr/lib/llvm23/bin), and on macOS in Homebrew's lld@23 keg, which Homebrew
# keeps beside llvm@23 since it split lld out (the same 23.1.7 source).
# HARNESS_LLD (cache or environment) names another; its release must be
# clang's. On macOS none of that applies: the linker is the patched
# ld64.lld harness/toolchain.lock pins (below). CMAKE_LINKER_TYPE (CMake 3.29 and later) says LLD too.
# llvm-check-linker.cmake, run after project() as CMAKE_PROJECT_INCLUDE,
# refuses a configure whose links would run any other linker.
# harness/compiler_identity.py looks in the same places.
# The program's name follows the target (llvm-lld-name.cmake): lld-link
# for *-windows-msvc, ld.lld for *-windows-gnu (MinGW-w64) and Linux,
# ld64.lld on macOS. The triple is the toolchain's CMAKE_<LANG>_COMPILER_TARGET,
# else, when Windows is the host or the target, what clang links for by
# default (-print-target-triple, which compiles nothing).
include("${CMAKE_CURRENT_LIST_DIR}/llvm-lld-name.cmake")
set(_harness_target_triple "${CMAKE_C_COMPILER_TARGET}")
if(NOT _harness_target_triple)
    set(_harness_target_triple "${CMAKE_CXX_COMPILER_TARGET}")
endif()
if(NOT _harness_target_triple AND (CMAKE_HOST_WIN32 OR CMAKE_SYSTEM_NAME STREQUAL "Windows"))
    execute_process(COMMAND "${_harness_clang}" -print-target-triple OUTPUT_VARIABLE _harness_target_triple
                    OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
endif()
get_property(_harness_in_try_compile GLOBAL PROPERTY IN_TRY_COMPILE)
set(_harness_lld_preset "${HARNESS_LLD}")
if(NOT _harness_lld_preset AND DEFINED ENV{HARNESS_LLD})
    set(_harness_lld_preset "$ENV{HARNESS_LLD}")
endif()
# The release check runs once per configure, not in each try_compile, which
# receives HARNESS_LLD already checked (CMAKE_TRY_COMPILE_PLATFORM_VARIABLES).
if(_harness_in_try_compile)
    set(_harness_lld_check_release FALSE)
else()
    set(_harness_lld_check_release TRUE)
endif()
# macOS links run the patched ld64.lld harness/toolchain.lock pins (LLVM
# 23.1.7 with llvm/llvm-project PR #225055; docs/patched-linker.md), fetched
# and checked by harness/pinned_lld.py, never Homebrew's lld@23. Once per
# configure; each try_compile receives the checked HARNESS_LLD. A local
# build goes in HARNESS_LLD_OVERRIDE (cache or environment), not HARNESS_LLD.
harness_lld_name(_harness_lld_name "${CMAKE_HOST_SYSTEM_NAME}" "${_harness_target_triple}")
if(_harness_lld_name STREQUAL "ld64.lld" AND NOT _harness_in_try_compile)
    if(DEFINED ENV{HARNESS_LLD})
        message(FATAL_ERROR "HARNESS_LLD is set in the environment ($ENV{HARNESS_LLD}); macOS links run the "
                            "pinned, patched ld64.lld (docs/patched-linker.md). Set HARNESS_LLD_OVERRIDE to a "
                            "local build of it instead")
    endif()
    set(_harness_lld_override "${HARNESS_LLD_OVERRIDE}")
    if(NOT _harness_lld_override AND DEFINED ENV{HARNESS_LLD_OVERRIDE})
        set(_harness_lld_override "$ENV{HARNESS_LLD_OVERRIDE}")
    endif()
    find_program(_harness_python NAMES python3 python REQUIRED)
    harness_pinned_lld(_harness_lld_preset "${_harness_python}"
                       "${CMAKE_CURRENT_LIST_DIR}/../pinned_lld.py" "${_harness_lld_override}")
endif()
harness_find_lld(HARNESS_LLD "${_harness_clang}" "${CMAKE_HOST_SYSTEM_NAME}" "${_harness_target_triple}"
                 "${_harness_lld_preset}" ${_harness_lld_check_release})
set(HARNESS_LLD "${HARNESS_LLD}" CACHE FILEPATH "lld of the compiler's LLVM release (harness/cmake/llvm.cmake)" FORCE)
set(CMAKE_LINKER "${HARNESS_LLD}" CACHE FILEPATH "LLVM linker (harness/cmake/llvm.cmake)" FORCE)
if(CMAKE_VERSION VERSION_GREATER_EQUAL 3.29)
    set(CMAKE_LINKER_TYPE LLD)
endif()
list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_LLD)
set(_harness_use_lld "-fuse-ld=lld \"--ld-path=${HARNESS_LLD}\"")
if(NOT DEFINED CMAKE_PROJECT_INCLUDE)
    set(CMAKE_PROJECT_INCLUDE "${CMAKE_CURRENT_LIST_DIR}/llvm-check-linker.cmake")
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Haiku")
    # A Haiku target (llvm-haiku-x64.cmake): the C++ runtime is the
    # system's own, libstdc++ from Haiku's gcc package, which libbe and the
    # other kits are built against; no harness runtime is read. Shared, as
    # Haiku links it.
    # Haiku links every program as a shared object (clang's Haiku driver
    # passes -shared for an executable), so every object, an executable's
    # too, is compiled -fPIC (and a position-independent target's -fPIE is
    # -fPIC there: template_harness harness/cmake/llvm-haiku-rules.cmake).
    set(CMAKE_C_FLAGS_INIT "-fPIC")
    set(CMAKE_CXX_FLAGS_INIT "-fPIC -stdlib=libstdc++")
    set(_harness_link "${_harness_use_lld}")
    set(HARNESS_STATIC_CXX_RUNTIME OFF CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm.cmake)" FORCE)
    set(CMAKE_EXE_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_SHARED_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_MODULE_LINKER_FLAGS_INIT "${_harness_link}")
elseif(CMAKE_SYSTEM_NAME STREQUAL "FreeBSD")
    # A FreeBSD target (llvm-freebsd-target.cmake), from any host: the C++
    # runtime is the FreeBSD system's own, libc++ over libcxxrt in the
    # sysroot, which every FreeBSD has in /usr/lib and /lib; no harness
    # runtime is read. Shared, as the base links it.
    set(CMAKE_CXX_FLAGS_INIT "-stdlib=libc++")
    set(_harness_link "${_harness_use_lld}")
    set(HARNESS_STATIC_CXX_RUNTIME OFF CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm.cmake)" FORCE)
    set(CMAKE_EXE_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_SHARED_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_MODULE_LINKER_FLAGS_INIT "${_harness_link}")
elseif(CMAKE_HOST_SYSTEM_NAME STREQUAL "Darwin")
    # The SDK is pinned to macOS 15 (owner ruling, 2026-12-04): the newest
    # SDK (26 on a current Xcode) gives apps the macOS 26 window design.
    # llvm-macos-sdk.cmake takes the newest MacOSX15.x.sdk in the Command
    # Line Tools' SDKs folder or the selected Xcode's macOS platform (a
    # versioned folder before the unversioned MacOSX15.sdk); xcrun --sdk does
    # not see the Command Line Tools' extra SDKs. Missing, configure stops: it
    # never falls back to the newest SDK. HARNESS_MACOS_SDK (cache or
    # environment) names another SDK folder, for a deliberate change; the
    # minimum OS stays 14.0 whatever the SDK.
    set(_harness_sdk_override "${HARNESS_MACOS_SDK}")
    if(NOT _harness_sdk_override AND DEFINED ENV{HARNESS_MACOS_SDK})
        set(_harness_sdk_override "$ENV{HARNESS_MACOS_SDK}")
    endif()
    set(_harness_sdk_folders "/Library/Developer/CommandLineTools/SDKs")
    execute_process(COMMAND xcode-select -p OUTPUT_VARIABLE _harness_developer
                    OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET RESULT_VARIABLE _harness_developer_status)
    if(_harness_developer_status EQUAL 0 AND _harness_developer)
        list(APPEND _harness_sdk_folders "${_harness_developer}/Platforms/MacOSX.platform/Developer/SDKs")
    endif()
    include("${CMAKE_CURRENT_LIST_DIR}/llvm-macos-sdk.cmake")
    harness_macos_sdk(_harness_sdk "${_harness_sdk_override}" ${_harness_sdk_folders})
    # In a build tree configured against another SDK, the cached library and
    # framework paths of that SDK are dropped and looked up again.
    harness_macos_sdk_pin("${_harness_sdk}" "macOS SDK (harness/cmake/llvm.cmake: macOS 15 unless HARNESS_MACOS_SDK)")
    list(APPEND CMAKE_TRY_COMPILE_PLATFORM_VARIABLES HARNESS_MACOS_SDK)
    set(CMAKE_OSX_ARCHITECTURES arm64 CACHE STRING "Supported Apple architecture")
    set(CMAKE_OSX_DEPLOYMENT_TARGET 14.0 CACHE STRING "Minimum supported macOS")
    if(DEFINED ENV{HARNESS_ENV_PREFIX})
        set(_harness_runtime_variable "$ENV{HARNESS_ENV_PREFIX}_LLVM_RUNTIME")
    else()
        set(_harness_runtime_variable HARNESS_LLVM_RUNTIME)
    endif()
    if(NOT DEFINED ENV{${_harness_runtime_variable}})
        message(FATAL_ERROR "Set ${_harness_runtime_variable} to the LLVM 23.1.7 macOS 14 runtime prefix")
    endif()
    file(TO_CMAKE_PATH "$ENV{${_harness_runtime_variable}}" _harness_runtime)
    set(_harness_cxx "-stdlib=libc++ -nostdinc++ -isystem \"${_harness_runtime}/include/c++/v1\"")
    set(CMAKE_CXX_FLAGS_INIT "${_harness_cxx}")
    # Clang decides which Objective-C message stubs to emit from the linker's
    # version, which it probes from the system ld (Xcode's ld-prime) because a
    # compile never names the linker. Xcode 26's ld (1266 and later) turns on
    # class-method stubs, objc_msgSendClass$<selector>$<class>, which ld64.lld
    # 23.1.7 does not synthesize: every class message (+[NSString ...]) is then
    # undefined at the link. The Objective-C languages turn them off; the
    # selector stubs (objc_msgSend$<selector>), which lld synthesizes, stay.
    # Not on C or C++ compiles, where clang reports the option unused.
    set(CMAKE_OBJC_FLAGS_INIT "-fno-objc-msgsend-class-selector-stubs")
    set(CMAKE_OBJCXX_FLAGS_INIT "${_harness_cxx} -fno-objc-msgsend-class-selector-stubs")
    # ld64.lld writes the ad-hoc code signature arm64 macOS requires of every
    # executable and dylib by default; -adhoc_codesign says so explicitly.
    #
    # One module per program: when the runtime tree carries the static
    # archives (build_macos_runtimes.py builds them, hermetic), libc++,
    # libc++abi and libunwind are linked statically, as on Linux and Windows,
    # and a program depends only on system libraries. A tree with dylibs only
    # is linked through them and the rpath. HARNESS_STATIC_CXX_RUNTIME says
    # which, for checks that refuse a shared C++ runtime.
    if(EXISTS "${_harness_runtime}/lib/libc++.a" AND EXISTS "${_harness_runtime}/lib/libc++abi.a"
       AND EXISTS "${_harness_runtime}/lib/libunwind.a")
        set(_harness_link "${_harness_use_lld} -Wl,-adhoc_codesign -nostdlib++")
        set(CMAKE_CXX_STANDARD_LIBRARIES_INIT
            "\"${_harness_runtime}/lib/libc++.a\" \"${_harness_runtime}/lib/libc++abi.a\" \"${_harness_runtime}/lib/libunwind.a\"")
        set(CMAKE_OBJCXX_STANDARD_LIBRARIES_INIT "${CMAKE_CXX_STANDARD_LIBRARIES_INIT}")
        set(HARNESS_STATIC_CXX_RUNTIME ON CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm.cmake)" FORCE)
    else()
        set(_harness_link "${_harness_use_lld} -Wl,-adhoc_codesign -L\"${_harness_runtime}/lib\" -Wl,-rpath,\"${_harness_runtime}/lib\" -lunwind")
        set(HARNESS_STATIC_CXX_RUNTIME OFF CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm.cmake)" FORCE)
    endif()
    set(CMAKE_EXE_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_SHARED_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_MODULE_LINKER_FLAGS_INIT "${_harness_link}")
elseif(CMAKE_HOST_SYSTEM_NAME STREQUAL "Linux")
    # The C++ runtime is the harness's own on every Linux, glibc or musl:
    # build_linux_runtimes.py builds libc++, libc++abi and libunwind from the
    # pinned LLVM as position-independent, hermetic static archives, so a
    # shared library (a C ABI library) can carry them and exports none of
    # their symbols. A distribution's archives are refused: they need not be
    # position independent (Alpine's libc++abi.a is not) and differ between
    # distributions. The distribution's clang is only the bootstrap compiler.
    if(DEFINED ENV{HARNESS_ENV_PREFIX})
        set(_harness_runtime_variable "$ENV{HARNESS_ENV_PREFIX}_LLVM_RUNTIME")
    else()
        set(_harness_runtime_variable HARNESS_LLVM_RUNTIME)
    endif()
    if(NOT DEFINED ENV{${_harness_runtime_variable}})
        message(FATAL_ERROR "Set ${_harness_runtime_variable} to the LLVM 23.1.7 Linux runtime prefix "
                            "(harness/build_linux_runtimes.py)")
    endif()
    file(TO_CMAKE_PATH "$ENV{${_harness_runtime_variable}}" _harness_runtime)
    foreach(_harness_required IN ITEMS lib/libc++.a lib/libc++abi.a lib/libunwind.a include/c++/v1/__config_site
                                       runtime-manifest.json)
        if(NOT EXISTS "${_harness_runtime}/${_harness_required}")
            message(FATAL_ERROR "${_harness_runtime_variable} (${_harness_runtime}) lacks ${_harness_required}; "
                                "build it with harness/build_linux_runtimes.py")
        endif()
    endforeach()
    set(_harness_cxx "-stdlib=libc++ -nostdinc++ -isystem \"${_harness_runtime}/include/c++/v1\"")
    set(CMAKE_CXX_FLAGS_INIT "${_harness_cxx}")
    # -nostdlib++ also drops the -lm the driver adds for C++; libc++ needs it.
    set(_harness_link "${_harness_use_lld} -nostdlib++")
    set(CMAKE_CXX_STANDARD_LIBRARIES_INIT
        "\"${_harness_runtime}/lib/libc++.a\" \"${_harness_runtime}/lib/libc++abi.a\" \"${_harness_runtime}/lib/libunwind.a\" -lm")
    set(HARNESS_STATIC_CXX_RUNTIME ON CACHE BOOL "The C++ runtime is linked statically (harness/cmake/llvm.cmake)" FORCE)
    set(CMAKE_EXE_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_SHARED_LINKER_FLAGS_INIT "${_harness_link}")
    set(CMAKE_MODULE_LINKER_FLAGS_INIT "${_harness_link}")
endif()
# LLVM 23's post-register-allocation machine sinking can move a copy into a
# landing pad, over the exception pointer, and the catch then crashes
# (llvm/llvm-project#224802, fixed in LLVM 24 and in our gf2 package). A
# compiler without the fix compiles C++ without that pass; flags given on
# the command line, or cached by an older tree, get the switch once. Windows'
# C++ ABI has no landing pads.
if(NOT _harness_in_try_compile AND NOT CMAKE_SYSTEM_NAME STREQUAL "Windows" AND NOT CMAKE_HOST_WIN32)
    execute_process(COMMAND "${_harness_clangxx}" --version OUTPUT_VARIABLE _harness_clang_version ERROR_QUIET)
    if(_harness_clang_version MATCHES "clang version 23\\." AND NOT _harness_clang_version MATCHES "^gf([2-9]|[1-9][0-9]+) ")
        foreach(_harness_variable IN ITEMS CMAKE_CXX_FLAGS CMAKE_OBJCXX_FLAGS)
            string(APPEND ${_harness_variable}_INIT " -mllvm -disable-postra-machine-sink")
            if(DEFINED CACHE{${_harness_variable}} AND NOT "$CACHE{${_harness_variable}}" MATCHES "-disable-postra-machine-sink")
                set(${_harness_variable} "$CACHE{${_harness_variable}} -mllvm -disable-postra-machine-sink" CACHE STRING
                    "Flags without post-RA machine sinking (llvm.cmake)" FORCE)
            endif()
        endforeach()
    endif()
endif()
# A link variable given on the command line (or cached by a tree configured
# before lld was pinned) replaces the _INIT flags above: it gets the lld
# flags appended once, until it names --ld-path. llvm-check-linker.cmake
# refuses a tree whose --ld-path names another program.
foreach(_harness_variable CMAKE_EXE_LINKER_FLAGS CMAKE_SHARED_LINKER_FLAGS CMAKE_MODULE_LINKER_FLAGS)
    if(DEFINED CACHE{${_harness_variable}} AND NOT "$CACHE{${_harness_variable}}" MATCHES "--ld-path=")
        set(${_harness_variable} "$CACHE{${_harness_variable}} ${_harness_use_lld}" CACHE STRING
            "Flags with the pinned lld (harness/cmake/llvm.cmake)" FORCE)
    endif()
endforeach()
