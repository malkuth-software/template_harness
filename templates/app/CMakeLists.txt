cmake_minimum_required(VERSION 3.25)
project({{App}} VERSION 0.1.0 LANGUAGES CXX)

# GUI.Forms comes from an installed SDK: fetch_sdk.py unpacks the release
# pinned in gui_forms.lock and prints its prefix, which goes in
# CMAKE_PREFIX_PATH. Configure with the toolchain file the SDK was built with
# (the harness's harness/cmake/llvm.cmake).
#
# Controls is the renderer-free toolkit the form's test links. Application is
# the native host, present when the SDK was built with one; it already holds
# the retained engine, so no program here links both (the SDK's one linking
# rule).
find_package(GUIForms 0.2 CONFIG REQUIRED COMPONENTS Controls OPTIONAL_COMPONENTS Application)

enable_testing()

# The form's behaviour, without a native window.
add_executable(greeter_tests src/greeter.cpp tests/greeter_tests.cpp)
target_compile_features(greeter_tests PRIVATE cxx_std_20)
target_include_directories(greeter_tests PRIVATE src)
target_link_libraries(greeter_tests PRIVATE GUIForms::Controls)
# Keep the selected SDK ahead of any other GUI.Forms installation in the
# compiler's normal include search path.
set_target_properties(greeter_tests PROPERTIES NO_SYSTEM_FROM_IMPORTED TRUE)
add_test(NAME greeter_tests COMMAND greeter_tests)
set_tests_properties(greeter_tests PROPERTIES TIMEOUT 30)

if(TARGET GUIForms::Application)
    add_executable({{app}} src/greeter.cpp src/main.cpp)
    target_compile_features({{app}} PRIVATE cxx_std_20)
    target_include_directories({{app}} PRIVATE src)
    target_link_libraries({{app}} PRIVATE GUIForms::Application)
    set_target_properties({{app}} PROPERTIES NO_SYSTEM_FROM_IMPORTED TRUE)

    # The app's identity (GUI.Forms application identity): from the one
    # icon file, the Windows ICON, VERSIONINFO and manifest resources, the
    # macOS .icns and Info.plist keys, the Linux .desktop file and icon
    # sizes, and the icon its windows show. Registers the test
    # {{app}}_application_identity, which checks them where the build makes
    # them. The theme, forms, default settings and translations stay baked
    # in as GUI.Forms bakes them; only these identity resources are editable
    # in the executable. An SDK older than the function (gui_forms.lock's
    # release before it) builds the app without it.
    if(COMMAND gui_forms_application_identity)
        gui_forms_application_identity({{app}}
            NAME "{{title}}" ID {{identifier}} VERSION ${PROJECT_VERSION} VENDOR "{{vendor}}"
            ICON assets/app-icon.svg)
    endif()

    # Controls draw only the bundled faces, so the SDK's font directory goes
    # where the host looks: Contents/Resources/fonts in a macOS bundle, and
    # fonts/ beside the executable on Windows and Linux.
    if(APPLE)
        set_target_properties({{app}} PROPERTIES MACOSX_BUNDLE TRUE)
        set({{app}}_fonts "$<TARGET_BUNDLE_CONTENT_DIR:{{app}}>/Resources/fonts")
    else()
        set({{app}}_fonts "$<TARGET_FILE_DIR:{{app}}>/fonts")
    endif()
    add_custom_command(TARGET {{app}} POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_directory "${GUIForms_FONT_DIR}" "${{{app}}_fonts}")

    # An installed Windows SDK keeps its DLLs in bin/; stage the ones the
    # program actually uses beside it.
    if(WIN32)
        add_custom_command(TARGET {{app}} POST_BUILD
            COMMAND ${CMAKE_COMMAND} -E copy_if_different
                $<TARGET_RUNTIME_DLLS:{{app}}> $<TARGET_FILE_DIR:{{app}}>
            COMMAND_EXPAND_LISTS)
    endif()

    # Opens the native window and closes it once ready. It needs a display:
    # CI runs it under xvfb-run on Linux.
    add_test(NAME {{app}}_starts COMMAND {{app}} --close-when-ready)
    set_tests_properties({{app}}_starts PROPERTIES TIMEOUT 60)
endif()
