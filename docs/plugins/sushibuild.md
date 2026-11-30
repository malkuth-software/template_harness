# SushiBuild

Hand a build to a small model and get one answer back. A session that has
finished a batch of code calls the `sushi-build` agent (Haiku) with the
build command. It runs the build, reads the errors and judges each one
**small** (a local slip in one file) or **big**. Each small error goes to
the `sushi-fixer` agent (Sonnet), which may read and edit only that one
file, enforced by a hook. The fixup is logged and the build runs again.
Anything big, or a cap reached, ends the run. Either way it returns one
`SUSHIBUILD RESULT` block.

Source: `claude/plugins/sushibuild/` (README, `agents/`, `skills/sushibuild/SKILL.md`,
`scripts/sushibuild.py`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushibuild@fransushi
```

`new_app` enables it in every generated app. [Installing](index.md#installing-from-the-marketplace)
covers the project-settings form.

## Start it

Use the Agent tool once, in the background, from the session whose role
allows building (for example the integrator), following the `sushibuild`
skill:

- `subagent_type`: `sushibuild:sushi-build`
- `description`: `SushiBuild: <short what>`
- `prompt`: the exact build command, plus anything the triage agent must
  know (the files changed, files not to touch). Add "This build is long:
  use detach." for a build over about 8 minutes. If `.sushi/sushibuild.json`
  sets `build_command`, "Use the configured build command." is enough.
- `model`: leave it out, unless the project sets `triage_model`; then pass
  that alias.
- `run_in_background: true`.

You get one completion result: the notification that carries the
`=== SUSHIBUILD RESULT ===` block. Nothing reaches you in between. Do not
edit code while it runs; the fixer may be editing a file you would touch.
To watch it, open the task's transcript (`/tasks` in the CLI, the subagent
view in the desktop app).

## The result

| `outcome` | Meaning |
|---|---|
| `success` | The build passed. `fixups:` lists every edit the fixer made; full diffs are in `.sushi/state/sushibuild/fixups.jsonl` |
| `escalated` | An error was judged big (linker, cross-file, template cascade, design question). `reason:` and `log excerpt:` say why; the full log is at `log:` |
| `capped` | A cap was hit (fix count, wall time, the same error twice). Treat as escalated |
| `failed` | No build command, or the tooling broke |

If the reply holds no well-formed block, run
`python3 <plugin>/scripts/sushibuild.py result`, which checks the saved block
and prints its fields.

## Configure

`~/.sushi/sushibuild.json` (per machine), then `<project>/.sushi/sushibuild.json`;
`$SUSHIBUILD_CONFIG` replaces both. The main keys:

| Key | Default | Meaning |
|---|---|---|
| `build_command` | none | What runs when the caller names none, through `sh` in `build_cwd`. On a machine that must not compile, make it your build-host wrapper |
| `build_cwd` | project root | Where the build runs |
| `build_timeout_s` | 1800 | One build's limit |
| `max_fixes` | 8 | Fix units per run |
| `max_wall_minutes` | 45 | The whole run's limit |
| `max_small_files` | 3 | More files than this makes the run big |
| `path_map` | `[]` | `{"remote": prefix, "local": prefix}` entries for builds that print the build host's paths |
| `triage_model`, `fixer_model` | none | Model aliases to swap the decision or fixer model |

One run at a time per project: a second `begin` is refused while one is
active. For two builds at once, use two workspaces.

## The script

`scripts/sushibuild.py` (Python 3.9+, standard library only) does the
bookkeeping the agents call: `begin`, `run [--detach]`, `wait [--max S]`,
`classify`, `lock`, `log`, `unlock`, `status`, `summary`, `result`. You do
not normally run it yourself.

## Limits

- Nesting uses all three subagent layers (orchestrator, worker,
  sushi-build, sushi-fixer). A worker already at depth 3 has no Agent
  tool.
- One Bash call lasts at most 10 minutes; long builds run detached and are
  polled.
- In `claude -p` or the Agent SDK with fork mode off, nested subagents do
  not wait for each other, so the fixer could race the next build. Run it
  from an interactive session or with fork mode on.
