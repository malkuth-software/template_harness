# Read after CMake's compiler and platform rules for a Haiku target
# (CMAKE_USER_MAKE_RULES_OVERRIDE, set by llvm-haiku-target.cmake). Haiku
# links every program as a shared object: clang's Haiku driver passes
# -shared for an executable, and the loader runs it at any address. Code
# compiled -fPIE refers to the program's own default-visibility symbols
# directly, which a shared link refuses (R_X86_64_PC32 against a
# preemptible symbol), so a position-independent executable is compiled
# -fPIC, as a shared library is.
foreach(_harness_haiku_language IN ITEMS C CXX ASM)
    set(CMAKE_${_harness_haiku_language}_COMPILE_OPTIONS_PIE "-fPIC")
    set(CMAKE_${_harness_haiku_language}_LINK_OPTIONS_PIE "")
endforeach()
