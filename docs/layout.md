# Repository layout

What each part of this repository holds. [Home](index.md) groups the same
parts by what they provide, and [Scripts and options](reference.md) gives
each script's usage.

| Path | What it holds |
|---|---|
| `harness/` | The generic tools, parameterised by the project file: toolchain restore, caches, reuse and promotion, the CI build helpers, change selection, the checkers and the bootstrap. Each tool keeps its tests (`harness/test_*.py`). |
| `harness/project.py` | Reads the project file; every product-specific name comes from it. |
| `harness/cmake/llvm.cmake` | The CMake toolchain file for LLVM 23.1.7. On macOS and Linux it links with lld of clang's own release, found by path, and `llvm-check-linker.cmake` stops a configure whose links would run any other linker; on Windows lld comes from the pinned LLVM archive (`harness/windows_toolchain.json`). |
| `harness/lock.py` | The pin: a product's `harness.lock` names one harness commit (`show`, `checkout DIR`, `bump [--to REF]`). |
| `projects/` | Project files. `projects/gui_forms.toml` reproduces GUI.Forms' names exactly, so its cache and reuse history stays valid. |
| `bootstrap.(sh\|ps1)` | Clone or update the product and its notes (and, `--in-house`, the projects repository), restore the toolchain, the compiler cache and the C++ runtime (`harness/restore_local.py`), write CI's build environment to `.ci/local-build-env.*`, run the smoke build: `sh bootstrap.sh --workspace DIR --project NAME [--dry-run]` (`harness/bootstrap.py` has the options). Settings: `[bootstrap]`. `.github/workflows/bootstrap.yml` proves it end to end on every host (`harness/bootstrap_proof.py`). |
| `new_app.(sh\|ps1)`, `harness/new_app.py`, `templates/` | One command to a harnessed GUI.Forms app: `sh new_app.sh --name APP --workspace DIR [--create-repo] [--dry-run]` adds `projects/APP.toml` here, creates the app repository from `templates/app/` pinned to that commit, the notes branch and the projects tracks and seats, bootstraps the workspace and runs a first verify. Every step is idempotent; `docs/new_app.md` is the guide. `templates/` is MIT-0 (`templates/LICENSE`), so generated apps owe the harness nothing. |
| `harness/lockstep.py` | The local lockstep GUI.Forms: one clone per machine, built once per commit into an installed prefix that every product's local build uses (`init`, `advance`, `build`, `prefix`, `status`); see "Local lockstep builds" in `docs/adopting.md`. |
| `harness/tapeout.py`, `tapeout_store.py`, `tapeout_app.py` | GUI.Forms built once for a target, stored and inherited by every in-house application build on every host: the command, the entries and the store (a directory reached with ssh and rsync) and the application half |
| `harness/macos_package.py`, `macos_worker.py`, `macos_release.py` | A macOS release in two halves: the finished application with its manifest and its packager's calls, written on any host; the signature, zip and installer package, made of them by Apple's tools on a GitHub runner; and the command that sends the one and collects the other |
| `checkpoint/` | The local checkpoint tool (`checkpoint/checkpoint.py`): `init` marks a dedicated integration tree, `fold` squashes each worker branch into one commit on `origin/main`, `regenerate` records a branch of regenerated files built on the folded head, `verify` runs the project's verification and records it against the tree, `push` opens one auto-merging PR from a verified tree, `after-merge` lists the folded branches main now contains. Settings: the project file's `[checkpoint]` table. |
| `.github/workflows/harness-*.yml` | Reusable workflows (`on: workflow_call`) a product calls at its pinned commit: `harness-native.yml` (one host's build: the pinned Windows tools, the project's Linux packages or Homebrew's `llvm@23` and the pinned, patched `ld64.lld`, the C++ runtime, the compiler cache, then the product's build command), `harness-house-style.yml`, `harness-state-machines.yml` and `harness-macos-package.yml` (a macOS release's packages). GitHub runs reusable workflows only from `.github/workflows/`. |
| `.github/workflows/` (the rest) | The harness's own CI: `example.yml` (the Python tests, then the reusable workflows over `example_app/`), `bootstrap.yml` (the bootstrap proof), `plugins.yml` (`claude plugin validate`) and `docs.yml` (`mkdocs build --strict`, only when the docs change). |
| `.github/actions/harness-checkout` | A composite action that checks the `harness.lock` commit out beside a product in CI and verifies it. |
| `claude/` | The `fransushi` plugin marketplace apps enable from their `.claude/settings.json`: the eight FranSushi plugins (sushibuild, sushici, sushicomms, sushidelivery, sushirice, sushistyle, sushiwrap, wasabi), developed here with their tests (`harness/test_fransushi.py` runs them), and `claude/rules/house.json`, the single house rule pack, each rule citing its HOUSE_STYLE section. See `claude/README.md`. |
| `example_app/` | A small GUI.Forms window app (a label, a text box, a button and a list) built with `find_package(GUIForms)` against the GUI.Forms source SDK. `gui_forms.lock` pins the release and its source archive's digest; `fetch_sdk.py` downloads and verifies the archive into a cache outside the source tree and builds and installs GUI.Forms from it for a target with the harness toolchain, reusing the install while the archive, target and toolchain match; `ci_build.py` builds and tests the app; `projects/example_app.toml` is its project file. |
| `docs/` | The documentation site's pages, and the long-form guides: `docs/contract.md` (what consumers run or import, and how it may change), `docs/adopting.md` (how a product becomes a harness instance, with a checklist), `docs/new_app.md`, `docs/workflow.md` (the local checkpoint workflow, the build-host wrapper, the agent setup, and pitfalls met in practice) and `docs/ic_declarations.md`. `mkdocs.yml` and `.readthedocs.yaml` configure the site. |
| `CHANGELOG.md` | The release notes; contract changes are recorded under "Breaking changes". |

## Building this site

The site is MkDocs, built on Read the Docs from `.readthedocs.yaml`; its
sources are in `docs/`, starting at `docs/index.md`. Build it locally with:

```sh
pip install -r docs/requirements.txt && mkdocs build --strict
```
