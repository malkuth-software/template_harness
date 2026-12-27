# The harness contract

Products build with this repository's tools instead of copies: GUI.Forms
first, then SwiftEdit and others. The tools, commands and
names below are therefore a public contract, in the same way as a library's
headers. `harness/test_contract.py` imports each named function and
constant and checks that each script, command and project-file field still
exists, so a silent break fails this repository's tests before it reaches a
product.

## The contract

| Tool | What products use |
|---|---|
| `harness/project.py` | The project file (TOML, `schema = 1`), found through `HARNESS_PROJECT` or `harness.toml` at the workspace root (`HARNESS_WORKSPACE`, else the current directory). Commands: `show`, `linux-packages <profile>`, `variable <NAME>`. Imported: `current()` and `load(path)`. `source_dir = "."` puts the product at the workspace root (`Project.at_workspace_root()`). `ci.cache_asset_prefix`, `ci.pinned_cache_revisions`, `tests.areas_file` and the `[state_machines]` table are optional: a tool that needs one raises `project.MissingField` ("project <name> has no <field>"). `ci.native_job` is a job-name prefix or a template with `{platform}` (`Project.native_job_matches(job_name, platform)`). |
| `harness/ci_build_steps.py` | Imported by a product's build driver: `configure_tree(toolkit, configure)`, `sanitizer_options(host, lsan_suppressions, debug_info='lines')`, and `SANITIZER_LINK_FLAGS` (a string of linker flags; GUI.Forms' `ci_build.SANITIZER_LINK_FLAGS` before the move). |
| `harness/windows_toolchain.py` and `harness/windows_toolchain.json` | `restore`: on a Windows host, puts the tools `windows_toolchain.json` pins for the host's architecture (`hosts.<x64|arm64>.<llvm|cmake|ninja|ccache>`: `name`, `url`, `sha256`, `bytes`) on `PATH` (`GITHUB_PATH`), extracted under `<workspace>/.toolchain/windows-<arch>-<digest>/`, and sets `HARNESS_WINDOWS_NATIVE_ARCH` and `<env_prefix>_WINDOWS_LLVM_BIN`; `key`: prints `key=` and `path=` for the Actions cache of that extraction. |
| `.github/actions/windows-tools` | A composite action: input `path` (the harness checkout, default `template_harness`); the cache and the restore above, then output `compiler-sha256`. |
| `harness/compiler_identity.py` | Run as a script: identifies and verifies the LLVM release compiler and, on macOS and Linux, lld of the same release when installed (outputs `identity`, `version`, `linker` (`23.1.7` for the lld found on Linux, `23.1.7-pinned` for the pinned linker on macOS, or `none`), `environment`). |
| `harness/install_linux_ci_packages.sh` | `<profile> <archive directory>`: installs one of the project file's Ubuntu package profiles. |
| `harness/macos_runtime_manifest.py` | Run with a runtime prefix (`--write PREFIX` records its manifest); imported: `verify(prefix)`, `write(prefix)`, `declared(prefix)`, `declared_sdk(prefix)`, `DECLARED_STAMP`, `DECLARED_SDK_PREFIX`. A declaration-built payload (`DECLARED_STAMP` beside it) records `stxlib-declarations:<STXlib commit>` as its SDK. |
| `harness/build_macos_runtimes.py` | Run as a script: builds the minimum-compatible macOS runtimes on a Mac, under the Mac-host recipe (`runtime_recipe.MAC_HOST_RECIPE`), for the Mac-host proofs only; it is never pinned or packed, and builds no sanitized variant. |
| `harness/macos_cross.py` | **Provisional**. `stxlib --into DIR`, `prepare --runtime DIR [--github-env]`, `tsan --runtime DIR [--github-env] [--jobs N]`, `job [--ctest TREE]... [--pack PATH]...`, `link`, `pack --out FILE [--list FILE] [PATH...]`, `run --job FILE`; imported: `toolchain_options()`, `record_ctest(tree)`, `add_steps(steps, paths)`, `fixed_path(path)`, `ROOT_LINK`. The macOS build on the Linux build host and its run on a Mac; `prepare` sets `GUI_FORMS_MACOS_TARGET`, `STXLIB_SOURCE`, `STXMAC_RUNTIMES_PREFIX`, `STXMAC_LLVM_BIN`, `GUI_FORMS_LLVM_RUNTIME`, `GUI_FORMS_HOST_LLVM_RUNTIME`, `HARNESS_MACOS_ROOT` and `HARNESS_MAC_JOB`; `tsan` builds the ThreadSanitizer variant beside `DIR`, adds it to the job's pack and sets `GUI_FORMS_TSAN_LLVM_RUNTIME`. |
| `harness/build_declared_macos_runtimes.py` | Run as a script (`--stxlib DIR --prefix DIR --work DIR`, optional `--llvm-bin DIR`, `--key TEXT`, `--jobs N`, `--sanitizer thread --runtimes DIR`): builds the macOS 14 arm64 runtimes on Linux from STXlib's generated declarations, linked by the gf1 ld64.lld for linux-x64, or the ThreadSanitizer variant of the plain runtime at `--runtimes`. |
| `harness/linux_runtime_manifest.py` | Run with a runtime prefix, or `--directory-name` for the host's runtime directory name; imported: `verify(prefix)`, `c_library()`, `runtime_directory_name(library, machine)`. |
| `harness/build_linux_runtimes.py` | Run as a script (`--work`, `--prefix`, optional `--libc glibc|musl`, `--jobs`): builds the static position-independent Linux runtimes. |
| `harness/audit_macos_minimum.py` | Run with directories to audit. `--compiler-plugin NAME` (repeatable) names a compiler plugin, whose C++ runtime must equal the loading `--compiler`'s instead of being bundled; a named plugin may be absent. Imported: `audit(path, compiler_runtime=None)`. |
| `harness/ci_cache.py` | `evict` (drop the compiler-cache entries a job did not use) and `prune` (delete superseded cache generations). |
| `harness/check_house_style.py` | Run with the directories to check. |
| `harness/check_lifetime_rules.py` | Run with the directories to check. |
| `harness/cmake/llvm.cmake` | The CMake toolchain file for LLVM 23. On macOS and Linux it reads the runtime prefix from `<HARNESS_ENV_PREFIX>_LLVM_RUNTIME`, else `HARNESS_LLVM_RUNTIME`; on Linux it requires the static archives there. On macOS and Linux it links with lld of clang's release by path (`ld64.lld`, `ld.lld`, or `lld-link` for `*-windows-msvc`, by `llvm-lld-name.cmake`; beside clang or through clang's symbolic link; `HARNESS_LLD` overrides. On a macOS host the lld is instead the patched `ld64.lld` `harness/toolchain.lock` pins, provided by `harness/pinned_lld.py` (configure fails without it; `HARNESS_LLD` in the environment is refused, `HARNESS_LLD_OVERRIDE` names a local build)) and makes `llvm-check-linker.cmake` the `CMAKE_PROJECT_INCLUDE`. |
| `harness/pinned_lld.py` | **Provisional**. `path [--override FILE]` prints the verified patched ld64.lld (downloading it once, through `gh` or plain HTTPS from the public release, into `<workspace>/.toolchain/lld/<sha256>/`), `ci-outputs` prints `sha256=` and `directory=`; `--lock`, `--cache`, `--gh`, `--url`; environment `HARNESS_LLD_OVERRIDE`, `HARNESS_LLD_UNPINNED`, `HARNESS_TOOLCHAIN_CACHE`; exit 0 done, 1 fetch or verification failure, 2 usage. `harness/toolchain.lock` `[lld]` is its input (`docs/patched-linker.md`). |
| `harness/runtime_recipe.py` | **Provisional**. `digest [--directory NAME]` prints the recipe digest of a runtime (this host's by default), `directory [--directory NAME] [--sanitizer thread]` this host's (or NAME's) runtime directory name or its variant's; imported: `macos_options()`, `DECLARED_VARIANT_OPTIONS`, `linux_options(library)`, `recipe(directory)`, `digest(directory)`, `macos_declarations()`, `require_compiler()`, `RECIPE_REVISION`, `MACOS_DIRECTORY`, `MAC_HOST_RECIPE`. The macOS runtime's digest is the declaration-built recipe's (`toolchain.lock` `[macos_declarations]`); `MAC_HOST_RECIPE` names `build_macos_runtimes.py`'s. The macOS sanitized variants are declaration-built too. |
| `harness/pinned_runtime.py` | **Provisional**. `status`, `install --prefix DIR`, `ci [--workspace-prefix P]` (prints `pinned=`, `directory=`, `recipe=`, `key=`, `path=`) and `pack --prefix DIR --output DIR --tag TAG [--repository R]`; `--lock`, `--cache`, `--gh`, `--url`, `--directory`; exit 0 done, 1 fetch or verification failure, 2 usage, 3 (`status`, `install`) no runtime pinned. `harness/toolchain.lock` `[runtime."<directory>"]` is its input (`docs/runtime-release.md`). |
| `harness/check_unwind_unique.py` | **Provisional**. `[--objdump PROGRAM] PATH...`; checks every linked Mach-O under the paths; output `DUPLICATE <binary>: offset ...` and `SUMMARY`; exit 0 none, 1 a duplicate, 2 usage or llvm-objdump failure. |
| `harness/cmake/llvm-check-linker.cmake` | Included after `project()`: stops the configure, naming the linker, when a link would run anything but `HARNESS_LLD`. |
| `harness/cmake/llvm-lld-name.cmake` | Read by `llvm.cmake` and `llvm-check-linker.cmake`: the lld rules as functions taking the host (`harness_lld_name`, `harness_find_lld`, `harness_check_planned_linker`, path comparison by `harness_lld_same_program`). The program follows the target triple (`ld64.lld` on macOS, `ld.lld` on Linux and for `*-windows-gnu`, `lld-link` for `*-windows-msvc`); paths compare as programs (unescaped backslashes, either slash, `.exe` and case ignored on Windows). |
| The workspace layout | The workspace root holds the product checkout `<source_dir>/` beside its build trees `.build/native-<platform>/<build_name>/` (`-sanitize` for the sanitized tree), and is `CCACHE_BASEDIR`, with `CCACHE_DIR=<workspace>/.ccache` and `CCACHE_COMPILERCHECK=content`. A compiler cache hits only for a product built in this layout; `project.Project.build_tree(platform, sanitize)` names the trees. With `source_dir = "."` the product's checkout is the workspace root itself, holding `template_harness/`, `.build/`, `.ccache/` and `.ci/`, which it must ignore. |
| `checkpoint/checkpoint.py` | **Provisional**: may change without a breaking entry until it is marked stable here. `init [--from URL]`, `fold <clone>:<branch> ... [--title [N=]TEXT]`, `regenerate <clone>:<branch>`, `verify`, `push [--dry-run]`, `after-merge`; settings in the project file's `[checkpoint]` table; `tree = "."` is the workspace root, which `init` clones into in place. |
| `harness/lock.py` and a product's `harness.lock` | The pin (owner decision 2): `[harness] repository = "owner/name"`, `commit = "<40 hex>"` on one line each. Commands: `show`, `checkout DIR` (the exact commit, detached; refuses a dirty DIR), `bump [--to REF]` (also sets the `ref` of each `extraKnownMarketplaces` entry for the lock's repository in `.claude/settings.json` beside the lock); options `--lock PATH`, `--github-base URL`. |
| `new_app.sh`, `new_app.ps1`, `harness/new_app.py`, `templates/` | **Provisional**, as above. `new_app.sh --name APP --workspace DIR [--title T] [--namespace N] [--dry-run] [--create-repo] [--remote-base URL] [--harness DIR] [--no-restore] [--smoke] [--skip-workspace] [--build-host H --build-host-workspace DIR] [--claude PATH] [--license L] [--licensor NAME] [--build-wrapper CMD] [--workers-dir DIR] [--projects-dir DIR] [--notes-dir DIR]`; `docs/new_app.md`. |
| `claude/` | **Provisional**, as above. The `fransushi` marketplace (`claude/.claude-plugin/marketplace.json`) that apps declare at their `harness.lock` commit, with the plugins developed in `claude/plugins/`, and the house rule pack `claude/rules/house.json` (`rule_packs` path for SushiStyle). |
| `.github/actions/harness-checkout` | A composite action: inputs `product-path` (holding `harness.lock`) and `path` (default `template_harness`); outputs `repository` and `commit`. It checks the locked commit out beside the product and verifies it; with `product-path: .` the harness lands inside a root-layout product at `template_harness/`. |
| `bootstrap.sh`, `bootstrap.ps1`, `harness/bootstrap.py`, `harness/restore_local.py` | **Provisional**, as above. `bootstrap.sh --workspace DIR --project NAME [--in-house] [--dry-run] [--platform P] [--no-restore] [--no-smoke] [--project-file PATH] [--github-base URL]`; settings in the project file's `[bootstrap]` table. With `source_dir = "."` the product is cloned into `DIR` itself and the bootstrap warns about any of its entries the checkout does not ignore. |
| `harness/lockstep.py` | **Provisional**, as above. `init [--github-base URL]`, `advance --to REF [--from REMOTE] [--github-base URL]` (both place template_harness beside the clone at its `harness.lock` commit), `build [--target T]`, `prefix [--target T] [--json]`, `status`, all with `--root` (else `HARNESS_LOCKSTEP_ROOT`); product builds read `prefix` or the record `cache/lockstep/current-<target>.json` (schema 1, fields in `docs/adopting.md`). |
| `harness/clang_ast.py` | **Provisional**, as above. Imported: `read_unit(unit, keep, reader="")` returns the kept top-level `Node` trees of one `UnitCommand` (`unit_command(entry)` from a compile-database entry); `walk`, `stripped`, `SourceText`; `reader_in_use()`; `ReadError`. `HARNESS_AST_READER` is `libclang`, `json` or unset (libclang when its bindings load, else json). |
| `harness/ic_declarations.py` | **Provisional**, as above. `generate`, `check` or `list`, each with `--config P.toml [--root DIR]`; exit 0 current, 1 findings, 2 error; output lines `WROTE`, `STALE`, `UNUSED`, `ERROR`, `SUMMARY`; the project file, the declaration and the outputs in `docs/ic_declarations.md`. |
| `harness/ic_record_run.py` | **Provisional**, as above. `record [--spec FILE] [--only ID]` or `show`, each with `--config P.toml [--root DIR]`; needs the project file's `model_checks`; exit 0 every run ended as expected, 1 one did not, 2 usage error; output lines `ok`, `BAD`, `AS EXPECTED`, `NOT AS EXPECTED`; the spec and the record in `docs/ic_declarations.md` section 9. |

The names a project file produces are part of the contract too: a product's
caches, receipts, artifacts and toolchain releases carry them.
`harness/test_project_names.py` holds GUI.Forms' names byte for byte.

GUI.Forms keeps its own contract for what stays there, such as
`tools/package_programs.py`'s `WINDOWS_SYSTEM_DLLS` and
`WINDOWS_FORBIDDEN_RUNTIME_DLL` (products import them;
`package_programs.py` imports nothing from the harness, so they import
without one, while `tools/ci_build.py` needs it), its `tools/ci_build.py` driver, and
`tools/sanitizer/lsan.supp`, the LeakSanitizer suppressions a product
passes to `sanitizer_options`: they name the system libraries GUI.Forms'
hosts load and must never name a GUI.Forms frame, so they stay with
GUI.Forms and its first-party check.

## Changing the contract

Renaming, moving or reshaping anything above (a script, a command, a
function's parameters, a constant's name or type, or a project-file field)
is a breaking change: record it under "Breaking changes" in
`CHANGELOG.md`, naming the old and new form, and update this page and
`harness/test_contract.py` in the same change. A project-file change that
breaks existing files also raises `schema`. Adding a tool or a field is not
breaking, but it still goes on this page and into the test.

Behaviour inside these tools (which packages a profile installs, how a
cache is evicted) may change without an entry, as long as the documented
call still works.
