# The Windows syntax check

Coders don't compile, and the integrator builds on the M4's POSIX path only,
so code under `_WIN32` used to reach a compiler only when GitHub CI ran the
Windows job of a checkpoint pull request (gui_forms_tests #12: `_lock_file`
undeclared). `harness/win_syntax_check.py` closes most of that gap on the
M4 before each push: it runs the Windows compile lines through Homebrew's
llvm@22 `clang++ -fsyntax-only` for `x86_64-pc-windows-msvc` on STXlib's own
runtime headers, the target of GUI.Forms' `GUI_FORMS_MSVC_RUNTIME=OWN` build.
It downloads nothing but the CI's own `compile_commands.json` (`--fetch`,
read-only, through `gh`), and it links and runs nothing.

## What it needs

- Homebrew `llvm@22` 22.1.8 and `lld@22` (`/opt/homebrew/opt/llvm@22`;
  `--llvm` to change it). lld-link is looked up as GUI.Forms' toolchain and
  `tools/own_runtime.py` look it up: `--lld` (the program, or a prefix with
  `bin/lld-link`), the `GUI_FORMS_LLD_LINK` environment variable, beside
  clang, Homebrew's `lld@22` beside `llvm@22`, then PATH. CMake and
  Ninja for the `stxlib` mode, and `gh` signed in for `--fetch`.
- An STXlib checkout with `tools/windows_libcxx/__config_site`, the Windows
  libc++ build's `__config_site`. The script lays it over Homebrew's
  `include/c++/v1` in a folder of symbolic links (`<work>/libcxx-overlay`).
  The other libc++ headers are the same 22.1.8 files.
- For gui_forms and gui_forms_tests, a Mac GUI.Forms build for the generated
  `.inc` headers and the stx package's headers (`--generated
  <build>/generated`; the stx headers default to `<build>/stx-package/stx/include`).

Checkouts default to `--source` itself or its siblings named `stxlib` and
`gui_forms`; `--source` defaults to the current repository. Scratch files go
to `<source>/.build/win-syntax` (`--work`).

## Before each push

Run the line for each repository the batch touches, from the M4.

The summary has two lists:

- **Findings** are files compiled on their own CI compile line, with the
  flags the Windows build used, so a failure there is a real Windows failure.
- **Advisory** files are not counted. These are files the CI's lines don't
  name, compiled on a neighbour's line with their own target's flags added. A
  failure there may come from the flags rather than the code.

Exit status 0 means no findings; 1 means at least one finding, each printed
with its first error (full output under `<work>/logs`); 2 means a setup
problem in a file on its own line (an unresolvable precompile header), or no
compile commands at all.

If the input holds no compile line (for example a log whose build failed
before compiling anything, or a repository whose export hasn't landed yet),
the run stops with exit 2 and says "no compile commands for <repo>". It never
reports 0 files as clean.

```sh
H=<template_harness checkout>
# STXlib: configures it for the Windows target through GUI.Forms' toolchain
# and runs the exported compile commands. Its tests are off, as in GUI.Forms'
# Windows build (stx's subproject); -D STXLIB_TESTS=ON adds them, except the C
# reference models under tests/reference/ (they call pthreads).
python3 -B $H/harness/win_syntax_check.py stxlib --source <stxlib> --gui-forms <gui_forms>

# GUI.Forms: the commands of its newest Windows CI build.
python3 -B $H/harness/win_syntax_check.py ci-commands --fetch --source <gui_forms> \
    --stxlib <stxlib> --generated <Mac gui_forms build>/generated

# gui_forms_tests: the same, with --gui-forms at the commit gui_forms.lock pins;
# --test-cache (an unpacked test cache) gives advisory files their linked
# libraries' include folders and definitions.
python3 -B $H/harness/win_syntax_check.py ci-commands --fetch --source <gui_forms_tests> \
    --gui-forms <gui_forms> --stxlib <stxlib> --generated <Mac gui_forms build>/generated \
    [--test-cache <unpacked test cache>]
```

Use the STXlib checkout at the commit the batch's stx pin takes; the CI
compiles against that STXlib's C and Windows API headers.

By default the files run are the sources changed against `--base` (default
`origin/main`; committed, staged, unstaged and untracked), the sources that
include a changed header by `#include` name, directly or through other headers,
and every source whose text contains `_WIN32` or whose path names Windows.
`--all` runs every entry. A changed source that the CI's commands don't name,
such as a file added since that run, takes the flags of the named file nearest
it in the tree. The summary marks it `[flags of …]`.

### Advisory files and their flags

A changed source or a `_WIN32` source that has no CI line of its own is
compiled on the nearest named file's line, a C file only on a C line. A
file in a folder none of the named files share (`fuzz/`, say) takes the first
line of its language. The
check adds what its own target contributes:

- from the source tree's CMake: `target_include_directories`,
  `target_compile_definitions`, `target_compile_options`,
  `target_link_libraries`, and the source's own `set_source_files_properties`
  options and definitions. `GUI_FORMS_SOURCE_DIR` and `GUI_FORMS_BINARY_DIR`
  expand to `--gui-forms` and the Mac build.
- from `--gui-forms`'s CMake: the PUBLIC and INTERFACE include folders and
  definitions of the GUI.Forms libraries the target links, followed through
  their PUBLIC links and aliases. Examples: gui_forms_lab's `lab/include`, the
  text engine's `src/render/text/shaping`, and the demo's
  `lab_controls/include`;
- with `--test-cache`: the linked libraries' usage requirements as
  `GUIFormsTestCache.cmake` records them, followed through their links.

A Windows-only library (gui_forms_host_windows) is only in a Windows test
cache, so a Mac cache leaves those advisory files short of its include
folders.

Files the Windows build does not compile are skipped with a note, not run:

- with `--log`, a file with no Ninja progress line in that log. This covers
  targets the Windows test cache doesn't have, X11 and macOS host tests,
  module consumers, cast-pass fixtures, and example inputs;
- otherwise, a file no CMake target lists;
- a C file with no C line to borrow from.

### Include order

Include order: `<stxlib>/include` comes before the stx package's include
folder on every line, so the batch's STXlib headers win over the copy packaged
at the CI's pin. When an advisory file's include folder holds another copy of
`stxlib/` or `gui_forms/` headers (a test cache's package or prefix), the
folder is replaced by the checkout's, not appended.

### Where the commands come from

| Mode | Flags from |
|---|---|
| `stxlib` | CMake, on the M4: a cross wrapper (`CMAKE_SYSTEM_NAME Windows`, AMD64, llvm@22 and lld@22 as cache entries, so every try_compile sees them) includes GUI.Forms' `cmake/llvm22-windows-msvc.cmake` with `GUI_FORMS_MSVC_RUNTIME=OWN`, `GUI_FORMS_LIBCXX_PREFIX=<overlay>`, `CMAKE_EXPORT_COMPILE_COMMANDS=ON`, `CMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY` and `FETCHCONTENT_FULLY_DISCONNECTED=ON`. `-D NAME=VALUE` adds cache entries |
| `ci-commands --fetch` | the newest unexpired `gui-forms-compile-commands-windows-x64` (gui_forms) or `gui-forms-tests-compile-commands-windows-x64` (gui_forms_tests) artifact (`--branch B` to restrict it to one branch's runs). The Windows jobs export and upload them, kept 7 days |
| `ci-commands --compile-commands FILE` | that file |
| `ci-commands --log FILE` | the compile lines of a CI log. Ninja prints a failed edge's command, so this works for a run that failed before the export existed, for example `gh run view <run> --repo malkuth-software/gui_forms_tests --log-failed > win.log` |

The CI's paths map to local folders: `.ci/own-runtime/stxlib` to `--stxlib`;
`.ci/own-runtime/libcxx` to the overlay; the restored LLVM's `lib/clang/22/include` to
llvm@22's resource folder; `stx-package/stx/include` to `--stx-include`; the
build tree's `generated` folder (gui_forms' build, or a test cache's `build/`)
to `--generated`; the rest of that build tree (`gui_forms_forms/`,
`gui_forms_controls/`, `gui_forms_themes/`, which `gui_forms_add_form` and its
siblings fill) to the parent of `--generated`; a test cache's `source/` to
`--gui-forms`; and `<drive>:/a/<repo>/<repo>/<repo>` to that repository's
checkout. A CI path that matches no rule is kept as it was, and the summary
lists it. `--map 'REGEX=LOCAL'` adds a rule that is tried first.

miniaudio is fetched, not tracked: CI compiles against
`gui_forms/third_party/miniaudio`. When the checkout has no such folder, the
script uses the Mac build's FetchContent copy
(`<build>/_deps/gui_forms_miniaudio-src`) if its `miniaudio.h` matches the
SHA-256 that `cmake/Audio.cmake` pins. It never downloads one.

A file on its own line that fails only because a generated or fetched header
is missing is not a finding. When clang reports `'X' file not found`, no
checkout tracks a file named X, and the line names an include folder that is
not on this machine, the file is counted once under "Setup notes":
`generated or fetched header missing: X (N files)`. Build gui_forms on the Mac
first, or pass `--map`. Such notes make the run exit 2 (incomplete) unless
there are real findings, which exit 1.

In every mode the compiler becomes llvm@22's `clang++` (or `clang` for C) and
ccache is dropped. The script removes `-o`, `-c`, `-MD`, `-MT`, `-MF`, a
precompiled header and a C++20 module map, then adds `-fsyntax-only` and
`-Wno-unused-command-line-argument`. Every other flag stays, the CI's
`-Wall -Wextra -Werror` and its `-Werror=` set among them, so a warning that
fails CI fails here too.

### Precompiled headers

CMake's precompiled headers are in the CI's lines too (gui_forms_tests shares
`tests/support/test_precompiled.hpp` among groups of test programs):
`-Xclang -include-pch -Xclang <build>/CMakeFiles/<target>.dir/cmake_pch.hxx.pch`
and `-Xclang -include -Xclang …/cmake_pch.hxx`. The check drops the binary and
never makes one. It keeps the force-include, because a file may rely on what
the header brings in, and points it at `<work>/pch/<target>/cmake_pch.hxx`,
written as CMake writes it: `/* generated by CMake */`, CMake's Clang prologue
`#pragma clang system_header`, and the target's `#include` lines in order with
local absolute paths, inside `#ifdef __cplusplus`.

The target's list comes from the source tree's CMake files, read without
configuring: `target_precompile_headers(<target> …)` and `REUSE_FROM`, with
`set()` variables and the source folders expanded and
`$<COMPILE_LANGUAGE:…>`/`$<BUILD_INTERFACE:…>` evaluated. A list given through
a variable target, such as gui_forms_tests' configure-time grouping, applies to
every target without a literal list, as long as all such lists agree.

Each file takes its own target's header. That is the one its own compile line
names, which may be a reused one. A file that borrows a neighbour's line (with
`--log`, or one added since the export) takes the target that Ninja's progress
line gives it (`Building CXX object CMakeFiles/<target>.dir/<file>.obj`), or
else the single CMake target whose sources list it. When a list can't be
resolved, the file isn't compiled: the summary names the target and the run
exits 2. That happens with an unknown target, an unset variable, another
generator expression, lists that disagree, or a header that isn't there.

## What it doesn't cover

- **Linking:** undefined symbols, missing import-library exports, and
  duplicate definitions.
- **Running tests:** behaviour, timeouts, and anything the Windows host does
  at run time.
- **STXlib's own MinGW-w64 CI leg:** STXlib's repository CI builds the
  `x86_64-w64-windows-gnu` target with MinGW headers. STXlib's C library
  guard (`stxlib_crt_common.h`) rejects that triple, and the GUI.Forms OWN
  build compiles STXlib's sources through stx anyway.
- **Code generated on Windows:** the generated headers and the stx package's
  headers come from the Mac build. A header that a Windows build generates
  differently is not checked.
- **Exact `_MSC_VER`:** the check uses clang's default for the target. The CI
  passes no `-fms-compatibility-version` either, and our headers only test
  that `_MSC_VER` is defined.
- **Precompiled-header grouping:** gui_forms_tests groups targets at
  configure time. A borrowed line's file gets the shared header under its own
  target even when CI left that target out of every group, so a missing
  include it covers could pass here.
- **Stale commands:** `ci-commands` uses a CI run's flags. A CMake change since
  that run, such as a new target, define or include folder, isn't seen until
  CI exports again. A new file borrows its neighbour's flags.
