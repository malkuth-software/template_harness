# Which lld program a link runs, by the target (harness/cmake/llvm22.cmake).
# lld picks its flavour by the program's name, so the name follows the target
# triple the driver links for:
#   *-windows-msvc            lld-link (the COFF linker, MSVC's command line)
#   *-windows-gnu, *-mingw*   ld.lld (MSYS2 CLANG64's GNU driver: lld's MinGW mode)
#   any other on a macOS host ld64.lld
#   any other                 ld.lld (Linux and the other ELF targets)
# A Windows program file carries .exe, which the comparison ignores.
include_guard(GLOBAL)

# Sets `variable` to the lld program name for `triple` (may be empty) on the
# host system `host` (CMAKE_HOST_SYSTEM_NAME).
function(harness_lld_name variable host triple)
    string(TOLOWER "${triple}" lowered)
    if(lowered MATCHES "-windows-msvc")
        set(name lld-link)
    elseif(lowered MATCHES "-windows-gnu|-mingw")
        set(name ld.lld)
    elseif(host STREQUAL "Darwin")
        set(name ld64.lld)
    else()
        set(name ld.lld)
    endif()
    set(${variable} "${name}" PARENT_SCOPE)
endfunction()

# Sets `variable` to TRUE when the program at `path` is named `name`, a
# trailing .exe (in any case) aside, else FALSE.
function(harness_lld_name_matches variable path name)
    get_filename_component(given "${path}" NAME)
    string(REGEX REPLACE "\\.[eE][xX][eE]$" "" given "${given}")
    if(given STREQUAL name)
        set(${variable} TRUE PARENT_SCOPE)
    else()
        set(${variable} FALSE PARENT_SCOPE)
    endif()
endfunction()
