# SushiRice

Build slots and machine protection, for machines that fall over when too
much building runs at once. One cross-platform, standard-library Python
tool: macOS first, Linux, Windows best effort.

- **`slot -- <cmd>`** runs a build once a slot is free and live headroom
  allows (load per core, memory pressure, running compiler count). For the
  life of the build a watchdog acts on that build's own process tree only:
  it pauses the newest compiler jobs under pressure, resumes them when
  pressure clears, and ends the build after sustained pressure.
- **`report`** analyses reuse after a build: objects rebuilt against
  sources changed, the longest edges, the ccache hit rate, duration
  against a moving baseline.
- **`trees`** counts git worktrees and configured CMake build trees and
  flags duplicates.
- A **monitor** tells the orchestrator session when something is wrong; a
  **hook** reminds you when a build is not slot-wrapped or a command is
  about to make a fresh worktree or build tree while reusable ones exist.

There is no daemon: protection exists only while a build runs through
`slot`.

Source: `claude/plugins/sushirice/` (README, `scripts/sushirice.py`,
`monitors/`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushirice@fransushi
```

`new_app` enables it and writes `.sushi/sushirice.json`.

## Start it

Wrap builds in `slot`. Run the script as
`python3 <plugin>/scripts/sushirice.py`, or alias `sushirice` to that:

```sh
sushirice slot [--priority critical] [--timeout S] [--dry-run] -- cmake --build build
sushirice guard                     # diagnostic only: what the watchdog would do now; never signals
sushirice report [--build-dir build] [--json]
sushirice trees [--root DIR ...] [--json] [--gate]
sushirice status [--json]
```

The exit status is the command's own, or 75 after `--timeout`. A command
inside a slot sees `SUSHIRICE_SLOT_HELD=1`, so a nested `slot` runs at once.

## Configure

`~/.sushi/sushirice.json` (per machine), then
`<project>/.sushi/sushirice.json`; `$SUSHIRICE_CONFIG` replaces both. The
main keys: `max_slots` (2), `reserved_critical_slots` (1),
`foreign_slot_dirs` (other tools' lock directories that count against the
slots), `headroom`, `watchdog_mode` (`enforce`, `dry-run` or `off`),
`watchdog` (intervals, limits, `terminate_after_s` 600), `monitor_roles`
(`["orchestrator"]`), `hook_mode` and `hook_trees_mode` (`remind`, `deny`
or `off`).

On Windows the watchdog is off (there is no `SIGSTOP`); slots and headroom
still apply.
