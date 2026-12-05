# harness_macos_sdk(<out> <override> <folder>...): the macOS SDK the harness
# builds against (llvm22.cmake). <override>, when not empty, is taken as it
# is, once it holds an SDKSettings file. Otherwise the newest MacOSX15.x.sdk
# in the folders (a versioned folder before the unversioned MacOSX15.sdk,
# which counts as 15.0); none found stops the configure, naming the folders
# searched. It never falls back to another major version.
# tests/macos_sdk_test.cmake checks it with cmake -P over made-up folders.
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
