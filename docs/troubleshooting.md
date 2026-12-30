# Troubleshooting

Problems met in practice, with what the harness says and what to do. The
message text is quoted from the tool that prints it.

## Setup

**"bootstrap: no Python 3.11 or later found; set HARNESS_PYTHON to one"**
(also from `new_app.sh`). The entries need 3.11 or later for `tomllib`.
Install one, or point `HARNESS_PYTHON` at it. The Windows toolchain restore
needs 3.14.

**"No project file: set HARNESS_PROJECT or put harness.toml ..."** A
harness tool ran without a project. Set `HARNESS_PROJECT` to
`<harness>/projects/<name>.toml` and `HARNESS_WORKSPACE` to the workspace
root for the workspace you are building. A build-host wrapper must set them
per workspace.

**"project <name> has no <field>"** The tool needs an optional project-file
field your file leaves out (for example `ci.cache_asset_prefix` for the
cache restore, or the `[state_machines]` table for
`check_state_machines.py`). Add the field, or don't run that tool.
[Adopting the harness](adopting.md), section 2, says which tools read
which fields.

**The bootstrap warns that entries are not ignored.** A product at the
workspace root (`source_dir = "."`) holds `template_harness/`, `notes/`,
`notes-*/`, `projects/`, `.build/`, `.ccache/`, `.ci/`, `.toolchain/` and
`.bootstrap/` inside its checkout. List them in its `.gitignore`.

**`lock.py checkout` refuses.** The target directory has uncommitted
changes. Commit or move them; `checkout` never discards work.

**The bootstrap printed a command instead of running it.** On Linux the
Ubuntu packages need `sudo`, and without a clang 23.1 (the pinned release is 23.1.7) on `PATH` the C++
runtime cannot be built yet. Run what it printed, then run the bootstrap
again; it updates and never resets.

## Configure and link

**"No ld.lld beside .../clang: the harness links with lld from the ..."**
(Linux; macOS uses the pinned linker, below). `harness/cmake/llvm.cmake`
requires lld of clang's own release. Install it beside clang: on Ubuntu,
`harness/linux_llvm.py install` installs the pinned release archive, which
holds both. To use another lld of the same release, set
`HARNESS_LLD` to it.

**"The harness links macOS programs with the patched ld64.lld that
harness/toolchain.lock pins, and could not provide it ..."**: the rest of
the message is `harness/pinned_lld.py`'s. A lock holding placeholders means
the linker is not published yet. A download failure names what `gh` and
the plain HTTPS download each said (no network, or no such release; the
release is public, so no login is needed). A checksum mismatch is never
worked around.
See [The patched macOS linker](patched-linker.md).

**"DUPLICATE <binary>: offset 0x..."** from `check_unwind_unique.py`: that
binary's `__unwind_info` lists a function twice, so exceptions thrown
through it may terminate. Check that the link ran the pinned ld64.lld.

**"The harness links with lld of the compiler's release, ..."** from
`llvm-check-linker.cmake`. Something in the project (a `-fuse-ld` flag,
a `CMAKE_LINKER` setting, a dependency's linker option) would make a link
run another linker. Remove it; the toolchain file already sets the linker.

**"Set <PREFIX>_LLVM_RUNTIME to the LLVM 23.1.7 Linux runtime prefix ..."**
(or the macOS 14 runtime prefix). On Linux the toolchain file refuses to
configure without the static runtime archives. Load `.ci/local-build-env.sh`,
which names the restored runtime, or build it:
`python3 template_harness/harness/restore_local.py runtime --platform linux-x64`.
The variable is read at every configure, and Ninja configures again whenever
a CMake file changes, so set it for every `cmake --build` of the tree, not
only for the first configure.

**"The harness builds macOS against the macOS 15 SDK and found no MacOSX15*.sdk ..."**
from `llvm.cmake`. Install the Command Line Tools for macOS 15 (they keep
`MacOSX15.x.sdk` beside newer SDKs) or an Xcode that carries it. To build
against another SDK on purpose, set `HARNESS_MACOS_SDK` to its folder; a
cache filled with another SDK misses on every system header.

**libclang finds no system headers on macOS.** Set
`SDKROOT="$(python3 template_harness/harness/macos_sdk.py)"` (the SDK the build uses) in the build environment; the AST
reader needs it.

## Caches

**The compiler cache misses on a fresh machine.** Check, in order:

- the workspace layout: a cache hits only for a product built in the
  documented layout, with `CCACHE_BASEDIR` at the workspace
  ([Getting started](getting-started.md#the-workspace-layout));
- the build environment: load `.ci/local-build-env.sh` or `.ps1`. The
  bootstrap names anything left that will still miss (another compiler
  build, another macOS SDK);
- line endings: a product without its own `.gitattributes` checks files out
  per the machine's `core.autocrlf`, and ccache hashes the bytes. Set
  `* text=auto eol=lf`;
- the locale: ccache hashes `LANG` and related variables unless the
  sloppiness says otherwise; the build environment sets CI's.

**Edits on a build host do not rebuild.** A host synced by modification
time can keep stale objects when the editing machine's clock is behind.
Sync by content (`rsync --checksum`), never by time, and never `--delete`
build trees, the compiler cache, `.ci/` or fetched sources on the host.

## Checkpoints

**"<tree> is not marked as the integration tree ..."** Every command but
`init` refuses an unmarked tree. Run `checkpoint.py init` in the
integration workspace; never point the tool at a worker's clone.

**The fold stops on a topic.** It names the files and resets the tree. If
the topics are a stack, fold only the top branch. If two topics append to
the same file, join them in a spare clone and fold the joined branch.

**"Nothing to fold: every topic is already on origin/main"** Each branch is
already contained in the base; `after-merge` lists such branches.

**`push` refuses.** The last `verify` did not pass on exactly the current
tree and head. Run `verify` again after any fold or regeneration.

**Auto-merge cannot be turned on.** The repository has no branch protection
with required checks. Merge by hand once every job is green.

## CI

**A run takes longer than 30 minutes, or a test longer than one minute.**
Split the job, cluster the tests or cache what is rebuilt; never raise the
limit ([The CI budget](ci.md#the-ci-budget)).

**A job failed and might be a flake.** Diagnose it from the log first. A
rerun is evidence only for a failure already shown to be outside the
change.

**A `uses:` line and `harness.lock` disagree.** Every
`uses: malkuth-software/template_harness/...@<commit>` must equal the lock.
Bump them in the same commit.

## Plugins

**The FranSushi plugins do not load in a project.** Claude Code reads a
project's marketplaces only after you trust the folder. Open Claude in the
project and accept the trust prompt. Check that `../template_harness/claude`
exists beside the project.

**SushiBuild: `begin` exits 4.** Another run is active in this project
(begun, not summarised, within its time limits). Wait for it, use another
workspace, or pass `--takeover` to end the other run.

**SushiBuild escalates "can't fix locally".** A diagnostic names a path that
does not exist on this machine. Add a `path_map` entry for the build
host's paths.

**SushiCI escalates `HEAD-MOVED`.** Someone pushed to the PR's branch while
it watched. Do not push to a watched branch; prepare a new batch.

**SushiCI's fixer reports `unclear`.** An older installed SushiBuild denied
the fixer's edit in the batch. SushiCI needs template_harness's SushiBuild
beside it.

**A plugin's hook blocked a command.** Each plugin's README discloses its
hooks; the hook's message names the rule. Wasabi's `status` and `check`
commands explain its decisions.
