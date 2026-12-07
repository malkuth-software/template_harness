# harness_macos_sdk(<out> <override> <folder>...): the macOS SDK the harness
# builds against (llvm22.cmake). <override>, when not empty, is taken as it
# is, once it holds an SDKSettings file. Otherwise the newest MacOSX15.x.sdk
# in the folders (a versioned folder before the unversioned MacOSX15.sdk,
# which counts as 15.0); none found stops the configure, naming the folders
# searched. It never falls back to another major version.
# harness/test_macos_sdk.py checks it with cmake -P over made-up folders.
function(harness_macos_sdk out override)
    if(override)
        if(NOT EXISTS "${override}/SDKSettings.json" AND NOT EXISTS "${override}/SDKSettings.plist")
            message(FATAL_ERROR "HARNESS_MACOS_SDK=${override} is not a macOS SDK folder (no SDKSettings)")
        endif()
        set(${out} "${override}" PARENT_SCOPE)
        return()
    endif()
    set(chosen "")
    set(chosen_version "")
    foreach(folder IN LISTS ARGN)
        file(GLOB candidates LIST_DIRECTORIES true "${folder}/MacOSX15*.sdk")
        foreach(candidate IN LISTS candidates)
            get_filename_component(name "${candidate}" NAME)
            if(NOT name MATCHES "^MacOSX(15(\\.[0-9]+)*)\\.sdk$")
                continue()
            endif()
            set(version "${CMAKE_MATCH_1}")
            if(version STREQUAL "15")
                set(version "15.0")
            endif()
            if(NOT chosen OR version VERSION_GREATER chosen_version)
                set(chosen "${candidate}")
                set(chosen_version "${version}")
            endif()
        endforeach()
    endforeach()
    if(NOT chosen)
        string(REPLACE ";" ", " searched "${ARGN}")
        message(FATAL_ERROR "The harness builds macOS against the macOS 15 SDK and found no MacOSX15*.sdk in "
                            "${searched}. Install the Command Line Tools for macOS 15 (or an Xcode carrying the "
                            "15 SDK), or set HARNESS_MACOS_SDK to an SDK folder to choose another deliberately.")
    endif()
    set(${out} "${chosen}" PARENT_SCOPE)
endfunction()

# harness_macos_sdk_pin(<sdk> <description>): builds against <sdk> from now on,
# in an existing build tree too. CMAKE_OSX_SYSROOT is set in the cache (forced,
# with <description> as its help), and the SDK is recorded there as
# HARNESS_MACOS_SDK_RESOLVED. When the record is another SDK, or there is none,
# every cached path inside another SDK (a find_library or find_path result
# such as AppKit's, CoreText's, OpenGL's or liblzma's, kept from a configure
# against the newest SDK) is dropped, so the lookups run again against <sdk>;
# a cached path outside any SDK is kept. Needs a cache: llvm22.cmake calls it,
# never a cmake -P script. harness/test_macos_sdk.py checks it over a
# configure of a project of no language.
function(harness_macos_sdk_pin sdk description)
    get_property(previous CACHE HARNESS_MACOS_SDK_RESOLVED PROPERTY VALUE)
    if(NOT previous STREQUAL sdk)
        string(LENGTH "${sdk}/" inside_length)
        set(dropped "")
        get_cmake_property(entries CACHE_VARIABLES)
        foreach(entry IN LISTS entries)
            if(entry STREQUAL "CMAKE_OSX_SYSROOT" OR entry MATCHES "^HARNESS_MACOS_SDK")
                continue()
            endif()
            get_property(type CACHE "${entry}" PROPERTY TYPE)
            if(NOT type MATCHES "^(FILEPATH|PATH|UNINITIALIZED)$")
                continue()
            endif()
            get_property(value CACHE "${entry}" PROPERTY VALUE)
            if(NOT value MATCHES "\\.sdk(/|$)" OR value STREQUAL sdk)
                continue()
            endif()
            string(SUBSTRING "${value}" 0 ${inside_length} head)
            if(head STREQUAL "${sdk}/")
                continue()
            endif()
            unset(${entry} CACHE)
            list(APPEND dropped "${entry}")
        endforeach()
        if(previous AND dropped)
            string(REPLACE ";" ", " named "${dropped}")
            message(STATUS "macOS SDK changed from ${previous} to ${sdk}: looking up ${named} again")
        endif()
    endif()
    set(HARNESS_MACOS_SDK_RESOLVED "${sdk}" CACHE INTERNAL "The macOS SDK this build tree was configured against")
    set(CMAKE_OSX_SYSROOT "${sdk}" CACHE PATH "${description}" FORCE)
endfunction()
