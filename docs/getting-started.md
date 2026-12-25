# Getting started

There are two ways in. To start a program in the GUI.Forms family, use
`new_app`: it writes the project file, the application repository, the notes
and the coordination files, and sets up the workspace. To work on a product
that is already a harness instance, use the bootstrap. An application built
on GUI.Forms starts from gui_forms_devkit instead
([Start here](start-here.md)).

Both need Python 3.11 or later and `git`. The shell entries (`new_app.sh`,
`bootstrap.sh`) find a usable Python themselves: `$HARNESS_PYTHON` when set,
else `python3`, `python` or `py -3` on `PATH`. On Windows, the `.ps1`
entries run the `.sh` entries with Git Bash.

## A new application: `new_app`

```sh
gh repo clone malkuth-software/template_harness
sh template_harness/new_app.sh --name paint_box --workspace ~/work/paint_box_ws --create-repo --dry-run
sh template_harness/new_app.sh --name paint_box --workspace ~/work/paint_box_ws --create-repo
```

Always run `--dry-run` first. It prints every step, every repository and
every path the run would touch, and changes nothing (it reads remotes with
`git ls-remote`). Source: `harness/new_app.py`.

### What it does

Each step is idempotent: a re-run finds its work done, says so, and pushes
nothing.

1. **Checks the name.** `--name` is snake case (`paint_box`), may not start
   with `gui`, and may not overlap another project's names. Every other
   name is derived from it: type `PaintBox`, build tree
   `.build/native-<platform>/paint-box`, environment variables
   `PAINT_BOX_*`, artifacts `paint-box-*`, caches
   `paint-box-cache-<platform>.tar.gz`.
2. **Commits the project file to template_harness.** `projects/paint_box.toml`
   and `harness/test_project_names_paint_box.py`, from `templates/harness/`,
   one commit on `main`, pushed. That commit becomes the app's harness pin.
   Your own checkout is not touched.
3. **Creates the app repository** (private, with `--create-repo`, through
   `gh`) from `templates/app/`, rendered with the names and the pin.
4. **Adds the notes branch** `paint_box` to the notes repository: a brief
   and a decisions skeleton.
5. **Adds tracks, a desk and seats** to the projects repository.
6. **Sets up the workspace** by running the bootstrap with `--in-house`
   (below). The toolchain and cache restore runs unless `--no-restore`. The
   smoke build compiles, so it runs only with `--smoke`.
7. **Runs a first verify:** `claude plugin validate` on the pinned harness's
   `claude/` marketplace (the CLI from `--claude`, else
   `CLAUDE_CODE_EXECPATH`, else `claude` on `PATH`; skipped when none is
   found), then the house-style and lifetime checkers over the app's
   sources. With `--build-host HOST --build-host-workspace DIR` it runs the
   bootstrap smoke on the build host over ssh; otherwise it prints that
   command.
8. **Prints where to open Claude** and a starter prompt for the
   orchestrator seat.

Steps 2 to 5 push to repositories under `--remote-base` (default
`https://github.com/malkuth-software`). Outside that organisation, point
`--remote-base` at your own, which must already hold a fork or copy of
template_harness and the `notes` and `projects` repositories.

### The generated application

| Path | What it is |
|---|---|
| `src/`, `tests/`, `CMakeLists.txt` | A small greeter form, renamed to the app |
| `ci_build.py`, `fetch_sdk.py`, `gui_forms.lock` | The build against the pinned GUI.Forms source SDK |
| `harness.lock` | The harness pin |
| `.github/workflows/ci.yml` | House style, the state-machine gate and four native builds through the harness's reusable workflows, all at the pin |
| `.claude/settings.json` | The `fransushi` marketplace (a directory source, `../template_harness/claude`) and the plugins enabled |
| `.claude/agents/<app>-{coder,integrator,tedium}.md` | Project agent definitions |
| `CLAUDE.md`, `AGENTS.md` | Guardrails, the checkpoint workflow, the commands and the roles |
| `.sushi/*.json` | The plugins' project configuration |
| `LICENSE` | `--license proprietary` (default), `mit`, `polyform-noncommercial` or `none`; holder `--licensor`, default your git `user.name` |
| `THIRD_PARTY_NOTICES.md` | What any distribution must carry for GUI.Forms and its components |

[new_app in detail](new_app.md) covers the repositories, the pins and the
tests of `new_app` itself.

### Opening it in Claude Code

Open Claude Code in `<workspace>/<app>` and accept the folder trust prompt.
Claude Code reads a project's marketplaces only after the folder is trusted;
the plugins then load from the sibling checkout `../template_harness/claude`,
which is at the pinned commit.

## An existing product: the bootstrap

The bootstrap sets up a workspace for a product that already has a project
file in `projects/`:

```sh
sh template_harness/bootstrap.sh --workspace ~/work/paint_box_ws --project paint_box --dry-run
sh template_harness/bootstrap.sh --workspace ~/work/paint_box_ws --project paint_box
```

From PowerShell, run `bootstrap.ps1` with the same options. Source:
`harness/bootstrap.py`.

In order, it:

1. clones the product into `<workspace>/<source_dir>` (or into the
   workspace itself for a product with `source_dir = "."`). When the
   product has a `harness.lock`, it checks that harness commit out at
   `<workspace>/template_harness` and runs the remaining steps from it;
2. clones the notes repository into `<workspace>/notes`, with the product's
   notes branch as the worktree `<workspace>/notes-<branch>`;
3. with `--in-house` only, clones the private projects repository into
   `<workspace>/projects`;
4. restores the toolchain, the newest usable compiler cache and the C++
   runtime (`harness/restore_local.py`), then writes CI's build environment
   to `.ci/local-build-env.sh` and `.ci/local-build-env.ps1`;
5. runs the project's smoke command from the workspace, in that
   environment.

Some steps are printed, not run: on Linux the Ubuntu package installation
(it needs `sudo`), and on Linux and macOS the C++ runtime build when the
cache brought no runtime and no clang 23.1 (the pinned release is 23.1.7) is on `PATH` yet. Run what it
prints and run the bootstrap again.

Re-running it updates; it never resets. Load the build environment before
building by hand:

```sh
. .ci/local-build-env.sh          # POSIX shell
. .ci/local-build-env.ps1         # PowerShell
```

| Option | Effect |
|---|---|
| `--workspace DIR` | The workspace root (required) |
| `--project NAME` | `projects/NAME.toml` in this repository |
| `--project-file PATH` | A project file elsewhere, instead of `--project` |
| `--in-house` | Also clone the private projects repository |
| `--dry-run` | Print every step; change nothing |
| `--platform P` | `windows-x64`, `linux-x64`, `linux-arm64` or `macos-arm64` (default: this host) |
| `--no-restore` | Skip the toolchain, cache and runtime restore |
| `--no-smoke` | Skip the smoke build |
| `--github-base URL` | The base URL of the repositories (tests) |

## The workspace layout

The compiler cache hits only for a product built in this layout, so it is
part of the contract:

```text
<workspace>/<source_dir>                              the product checkout
<workspace>/template_harness                          the harness, at the harness.lock commit
<workspace>/.build/native-<platform>/<build_name>     the build tree (-sanitize for the sanitized one)
<workspace>/.ccache                                   CCACHE_DIR; CCACHE_BASEDIR is the workspace
<workspace>/.ci                                       CI state and the local build environment
<workspace>/notes, notes-<branch>                     the notes and the product's notes worktree
```

A product can instead be the workspace root (`source_dir = "."`). Then the
harness, the build trees, `.ci/`, `.toolchain/`, `.bootstrap/` and the notes
all sit inside its checkout, and its `.gitignore` must list them; the
bootstrap warns about any it does not ignore. Choose the layout once: moving
between layouts changes every cache path.

## Next steps

- [The harness](harness.md): the pin, the toolchain and the caches.
- [CI templates and the CI budget](ci.md).
- [Checkpoints and merging](checkpoints.md), the default way work reaches
  GitHub.
- [FranSushi plugins](plugins/index.md).
