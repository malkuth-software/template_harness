# Start here

Two repositories start a GUI.Forms program. Which one depends on what the
program is:

| The program | Starts from | Commands | What it gets |
|---|---|---|---|
| An application built on GUI.Forms | [gui_forms_devkit](https://github.com/malkuth-software/gui_forms_devkit) | `new-app`, then `build.py` | A local repository that builds against the prebuilt GUI.Forms SDK and compiles none of GUI.Forms. Nothing is pushed. |
| A program in the GUI.Forms family, built and released beside GUI.Forms' own repositories | template_harness (this repository) | `new_app`, then `bootstrap` | A harness instance: a project file in this repository, an application repository, notes and coordination files, pushed under `--remote-base`, and a local workspace. |

The difference is what each command needs. The devkit's `new-app` writes into
one local directory. `new_app` here commits to template_harness `main` and
pushes to the `notes` and `projects` repositories of the organization
`--remote-base` names, so it works only for an organization that holds
copies of all three.

## An application: the devkit

Commands are for macOS and Linux. On Windows, run the bootstrap as
`powershell -File gui_forms_devkit\harness\bootstrap.ps1 ...` and use `python`
for `python3`.

1. **Install the tools.** Git, Python 3.11 or later, CMake 3.25 or later,
   Ninja and ccache. macOS and Linux also need LLVM 23.1.7 (`clang`) on
   `PATH`; on Linux the app template's `harness.toml` lists the packages
   under `[linux_packages.consumer]`. On Windows, Git for Windows' Git Bash
   runs the bootstrap, and the build restores the pinned LLVM, CMake, Ninja
   and ccache archives itself. When `gh` is installed, it must be
   signed in or `GH_TOKEN` must be set: the build then resolves GUI.Forms and
   downloads the SDK through `gh`, with no fallback. The devkit's
   [Installing](https://github.com/malkuth-software/gui_forms_devkit/blob/main/docs/installing.md)
   page lists each platform's tools.
2. **Get the devkit.**

   ```sh
   git clone https://github.com/malkuth-software/gui_forms_devkit
   ```

3. **See what `new-app` would write.** `--dry-run` prints what it would
   write and changes nothing.

   ```sh
   sh gui_forms_devkit/harness/bootstrap.sh new-app hello_forms --dry-run
   ```

4. **Make the app.** `new-app` renders the app template into `./hello_forms`,
   pins GUI.Forms in `devkit.toml` by major and floor, pins the devkit in
   `harness.lock` at the checkout's commit, clones the devkit into `.devkit/`,
   then runs `git init` and makes the first commit. It adds no remote. The
   default licence is `none`, which writes no `LICENSE`. Make apps from a
   devkit commit that is on GitHub, because `harness.lock` names it.

   ```sh
   sh gui_forms_devkit/harness/bootstrap.sh new-app hello_forms --license mit
   ```

5. **Build and test.** `build.py` resolves the pin to one green GUI.Forms
   build (recorded in `.ci/gui_forms-resolved.json`), downloads and checks its
   SDK into `.sdk/gui-forms-sdk`, sets up the toolchain and C++ runtime,
   writes `.ci/local-build-env.sh`, configures into `.build/native-<platform>`,
   builds and runs the tests. The build guard stops a configure that would
   compile GUI.Forms.

   ```sh
   cd hello_forms
   python3 build.py --jobs 4
   ```

6. **Run it.** The commands below open the app's window.
   `hello_forms --close-when-ready` opens the window and closes it once it is
   ready; the app's start test runs it that way.

   ```sh
   open .build/native-macos-arm64/hello_forms.app     # macOS
   .build/native-linux-x64/hello_forms                # Linux (arm64: native-linux-arm64)
   ```

   ```powershell
   .build\native-windows-x64\hello_forms.exe
   ```

7. **Check it.** The static checks run at the profile `devkit.toml`'s
   `[checks]` names (`consumer` unless the app chose `--strict`); the app's
   Python tests run on their own.

   ```sh
   python3 build.py check
   python3 -B -m unittest discover -s . -p "test_*.py"
   ```

8. **Publish it.** The app has no remote. With `gh`:

   ```sh
   gh repo create OWNER/hello_forms --private --source . --push
   ```

9. **Add CI.** `new-app` writes no workflow. A job checks the app out,
   restores `.ccache` with `actions/cache` keyed by `harness.lock`, and runs
   `python3 build.py --jobs 4` with `GH_TOKEN` set. On hosted runners, Linux
   jobs add LLVM 23.1.7 and the `[linux_packages.consumer]` packages, macOS
   jobs add LLVM 23.1.7 and Xcode 16.4 in `DEVELOPER_DIR`, and Windows jobs add
   nothing. GUI.Forms'
   [Add CI to an app](https://gui-forms.readthedocs.io/en/latest/build-on/ci-for-an-app.html)
   gives the workflow and the per-platform steps.

To move to a newer GUI.Forms build, run `python3 build.py --resolve` (or
`--floor`, or `--revision <sha>`). To move the devkit pin, run
`python3 .devkit/harness/harness/lock.py bump --to main`, then build again.

## A program in the GUI.Forms family: template_harness

This path needs Python 3.11 or later, `git` and a signed-in `gh`.

1. **Get the harness.**

   ```sh
   gh repo clone malkuth-software/template_harness
   ```

2. **Dry run, then run `new_app`.** The dry run prints every step,
   repository and path and changes nothing.

   ```sh
   sh template_harness/new_app.sh --name paint_box --workspace ~/work/paint_box_ws --create-repo --dry-run
   sh template_harness/new_app.sh --name paint_box --workspace ~/work/paint_box_ws --create-repo
   ```

   Each of its eight steps is idempotent. It runs the bootstrap with
   `--in-house` to set up the workspace and restore the toolchain and caches;
   the smoke build compiles, so it runs only with `--smoke`.
   [Getting started](getting-started.md) lists the steps and the generated
   files.
3. **Build.** The app builds GUI.Forms from the source SDK that
   `gui_forms.lock` pins and installs it in a cache, which later builds with
   the same archive and toolchain reuse. From the workspace root:

   ```sh
   . .ci/local-build-env.sh
   python3 paint_box/ci_build.py --jobs 4 --allow-network-inputs
   ```

4. **Open Claude Code** in `<workspace>/paint_box` and accept the folder
   trust prompt. The FranSushi plugins load from `../template_harness/claude`
   at the pin.

A product that already has a project file in `projects/` sets up a workspace
with the bootstrap instead:

```sh
sh template_harness/bootstrap.sh --workspace ~/work/paint_box_ws --project paint_box --dry-run
sh template_harness/bootstrap.sh --workspace ~/work/paint_box_ws --project paint_box
```

## For agents

**The instructions an agent reads.** In a devkit app, an agent reads the
app's `AGENTS.md`, which `new-app` renders from the devkit's
`harness/templates/consumer/AGENTS.md`; the app's `CLAUDE.md` imports it. It
points at `.devkit/HOUSE_STYLE.md`, at `LinkPage`'s sources in
`.sdk/gui-forms-sdk/share/GUIForms/reference/link_page/`, and lists the
`build.py` commands. A devkit app has no `.claude/`, `.sushi/` or
`.github/` from the template. A family program reads template_harness's
`templates/app/AGENTS.md` and `CLAUDE.md`, and its `.claude/settings.json`
enables the FranSushi plugins.

**Looking at a running program.** An agent inspects a GUI.Forms program over
MCP, never by driving the screen. A program serves MCP when launched with
`--mcp-shared` (the model's first act shows the user a 10-second countdown
before it takes control) or `--mcp-fcfs` (the first act takes control at
once), or with `GUI_FORMS_MCP=shared` or
`GUI_FORMS_MCP=fcfs` in the environment; `--mcp` alone prints the MCP help
and exits. The app template's `main` accepts no argument but
`--close-when-ready`, so a devkit app takes the environment variable:

```sh
GUI_FORMS_MCP=shared .build/native-linux-x64/hello_forms
```

A program that parses its own arguments calls
`gui_forms::automation::take_mcp_arguments(argc, argv)` first, and then the
flags work too. An MCP client that starts a stdio server connects through the
relay `gui-forms-attach`, which GUI.Forms installs in the SDK's `bin/`; with
no `--program` it attaches to the one program running. GUI.Forms'
[Talk to a running program](https://gui-forms.readthedocs.io/en/latest/user/talk-to-a-program.html)
covers the socket, the command folder and the relay, and
[GUI.Forms MCP server](https://gui-forms.readthedocs.io/en/latest/user/mcp.html)
what a client gets.

## On the web

The devkit has no web path: neither `new-app`'s template nor `build.py` has a
web target, and neither does `new_app` here. A web build compiles GUI.Forms
from source with Emscripten, with the program built against that source tree
and a site target, as Plan Paint is. GUI.Forms'
[compile anywhere: the web](https://gui-forms.readthedocs.io/en/latest/building/compile-anywhere.html#the-web)
describes the target.

## See also

- [Getting started](getting-started.md): `new_app` and the bootstrap in full.
- [Adopting the harness](adopting.md): moving an existing product onto the
  harness.
- The devkit's
  [Using it with a product](https://github.com/malkuth-software/gui_forms_devkit/blob/main/docs/using-with-a-product.md):
  making, building and keeping a devkit app current.
