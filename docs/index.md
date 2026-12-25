# template_harness

template_harness is a shared build harness for C++ products. It holds the
parts every product would otherwise copy and let drift: a pinned LLVM
toolchain, compiler caches that hit across machines, reuse of CI results for
an identical tree, house-style checkers, reusable GitHub workflows, a local
checkpoint tool for folding several workers' branches into one pull request,
and a Claude Code plugin marketplace (FranSushi) for multi-agent work.

Each product describes itself in one project file (`projects/<name>.toml`)
and pins one harness commit in its own `harness.lock`. Every tool reads its
names (build trees, artifacts, caches, environment variables) from that
project file, so one copy of the harness serves several products.

These pages explain how to adopt and use the harness. They are not GUI.Forms
API documentation.

## Who it is for

[Start here](start-here.md) says whether a program starts from this
repository or from gui_forms_devkit, and gives the steps for each.

- **A developer starting a program in the GUI.Forms family.** One
  command, `new_app`, creates a repository that is already a harness
  instance, with CI, the plugins and a workspace. Start with
  [Getting started](getting-started.md). An application built on GUI.Forms
  starts from gui_forms_devkit instead.
- **A developer moving an existing product onto the harness.** Read
  [The harness](harness.md), then the step-by-step
  [Adopting the harness](adopting.md) guide and its checklist.
- **A coordinator running several Claude Code workers on one product.**
  Read [Checkpoints and merging](checkpoints.md) and the
  [FranSushi plugins](plugins/index.md).
- **Anyone writing CI for a harness product.** Read
  [CI templates and the CI budget](ci.md).

## What it provides

| Part | Where | Page |
|---|---|---|
| The pinned toolchain: LLVM 23.1.7 with ccache on Windows, macOS and Linux; lld of the same release on every platform | `harness/cmake/llvm.cmake`, `harness/compiler_identity.py`, `harness/windows_toolchain.py`, `harness/build_*_runtimes.py` | [The harness](harness.md) |
| The pin: one harness commit per product | `harness/lock.py`, `.github/actions/harness-checkout` | [The harness](harness.md) |
| Setting up a workspace from nothing | `bootstrap.sh`, `bootstrap.ps1`, `harness/bootstrap.py`, `harness/restore_local.py` | [Getting started](getting-started.md) |
| A new application in one command | `new_app.sh`, `new_app.ps1`, `harness/new_app.py`, `templates/` | [Getting started](getting-started.md) |
| Caches and exact-tree reuse in CI | `harness/ci_*.py`, `harness/publish_cache.py`, `harness/cache_manifest.py` | [The harness](harness.md) |
| Reusable GitHub workflows | `.github/workflows/harness-*.yml` | [CI templates](ci.md) |
| Checkers: house style, lifetime rules, state machines and three reviews | `harness/check_*.py` | [Reference](reference.md) |
| Local checkpoints: fold, verify, push one PR | `checkpoint/checkpoint.py` | [Checkpoints](checkpoints.md) |
| The FranSushi plugin marketplace and the house rule pack | `claude/` | [FranSushi plugins](plugins/index.md) |

The harness does not provide a product's own build driver, packaging or
release workflow.

## Requirements

- Python 3.11 or later (the tools use `tomllib`). CI uses 3.12; the Windows
  toolchain restore uses 3.14.
- `git`, and an authenticated `gh` for anything that reads GitHub releases,
  runs or artifacts, or creates repositories.
- A CMake and Ninja build that works with the harness toolchain, on a
  machine allowed to compile. A laptop that must not compile can still edit,
  run the checkers that need no build, and hand builds to a build host.

## Licence

The harness is MIT (`LICENSE`). Everything under `templates/` is MIT-0
(`templates/LICENSE`), so code that `new_app` generates owes the harness
nothing. The FranSushi plugins are MIT.
