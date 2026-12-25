# template_harness

The shared build harness for Malkuth products: the pinned toolchain, the
compiler caches, exact-tree reuse of CI results, the house-style checkers,
reusable GitHub workflows, the local checkpoint tool and the FranSushi
Claude Code plugins, written once and parameterised by a project file. An
application built on GUI.Forms starts from
[gui_forms_devkit](https://github.com/malkuth-software/gui_forms_devkit); a
program in the GUI.Forms family starts here.
[Start here](docs/start-here.md) says which, with the steps for each.

[![Example app](https://github.com/malkuth-software/template_harness/actions/workflows/example.yml/badge.svg)](https://github.com/malkuth-software/template_harness/actions/workflows/example.yml) [![Bootstrap](https://github.com/malkuth-software/template_harness/actions/workflows/bootstrap.yml/badge.svg)](https://github.com/malkuth-software/template_harness/actions/workflows/bootstrap.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**[Start here](docs/start-here.md)** ·
**[Get started](docs/getting-started.md)** ·
**[Documentation](docs/index.md)** ·
**[Example app](example_app/)** ·
**[Contributing](#contributing)** ·
**[Licence](#licence)**

## Get started

You need Python 3.11 or later, `git` and an authenticated `gh`.

- A program in the GUI.Forms family:
  `sh new_app.sh --name APP --workspace DIR [--create-repo] [--dry-run]`
  creates a repository that is already a harness instance.
- An existing product:
  `sh bootstrap.sh --workspace DIR --project NAME [--dry-run]` sets up a
  workspace, restores the toolchain and caches and runs a smoke build.

[Getting started](docs/getting-started.md) explains both, and
[Adopting the harness](docs/adopting.md) moves a product onto it.

## Documentation

The documentation site (MkDocs, built on Read the Docs) starts at
[`docs/index.md`](docs/index.md):

- [The harness](docs/harness.md): the project file, the pin, the toolchain
  and the caches.
- [CI templates and the CI budget](docs/ci.md): the reusable workflows.
- [Checkpoints and merging](docs/checkpoints.md): the local checkpoint
  tool.
- [FranSushi plugins](docs/plugins/index.md): the Claude Code plugin
  marketplace.
- [Repository layout](docs/layout.md), [Scripts and options](docs/reference.md)
  and [The harness contract](docs/contract.md).
- [`CHANGELOG.md`](CHANGELOG.md): the release notes; contract changes are
  under "Breaking changes".

## The GUI.Forms family

To build an application, start with the devkit. To read the documentation
or change the toolkit, start with GUI.Forms.

| Repository | What it is |
|---|---|
| [GUI.Forms](https://github.com/malkuth-software/gui_forms) | The toolkit: controls, hosts, the CPU renderer, the C ABI and the SDK. |
| [gui_forms_devkit](https://github.com/malkuth-software/gui_forms_devkit) | Where applications are built: the devkit harness and app template, Pocket Reference, the Gallery and the demonstrators. |
| [STXlib](https://github.com/malkuth-software/stxlib) | The boundary library between GUI.Forms and the host: platform services, algorithms and the allocator. |
| [stx](https://github.com/malkuth-software/stx) | Small self-contained C++20 packages: zlib, PNG, the CPU Skia derivative and others. |
| **template_harness** (this repository) | The shared build harness: the pinned toolchain, caches, checkers and reusable CI. |
| [gui_forms_tests](https://github.com/malkuth-software/gui_forms_tests) | GUI.Forms' tests, built against the test cache its CI publishes. |
| [PyGUIForms](https://github.com/malkuth-software/pyguiforms) | Python over the C ABI. |

## Contributing

Run the tests before you push:

```sh
python -B -m unittest discover -s harness -p "test_*.py"
python -B -m unittest discover -s checkpoint -p "test_*.py"
python -B -m unittest discover -s example_app -p "test_*.py"
```

[Scripts and options](docs/reference.md#tests) says what they cover.

## Licence

MIT; see [`LICENSE`](LICENSE). Everything under `templates/` is MIT-0
(`templates/LICENSE`), so generated apps owe the harness nothing.
