# SushiCI

Hand a pull request's CI to a small model and get one answer back, the way
SushiBuild does for a build. The caller prepares a batch directory and
starts the `sushi-ci` supervisor (Haiku) once. The supervisor reads each
job's typical duration from recent runs, holds every job to a timeout
derived from it, and checks job by job at intervals it picks. When a job
fails it waits for every job of that head to finish, then classifies every
failed job's log in one round. Known small classes are fixed in that round
(a stale generated file is regenerated; a one-file source fix goes to
SushiBuild's `sushi-fixer`), the project's gate runs, and the fix is
committed and pushed. It ends when every PR is green or escalated, with one
`SUSHICI RESULT` block.

It never merges, enables auto-merge, reruns, cancels or force-pushes. Its
hook denies those to the supervisor wherever it runs.

Source: `claude/plugins/sushici/` (README, `agents/sushi-ci.md`,
`skills/sushici/SKILL.md`, `scripts/sushici.py`, `examples/`).

## Install

Both plugins must be enabled in the caller's session: `sushibuild` (for
`sushi-fixer` and its hook) and `sushici` (for the agent and its hook).

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushibuild@fransushi
/plugin install sushici@fransushi
```

`new_app` does not enable SushiCI in generated apps; the integrator loads it
for its own use. SushiCI always calls the `sushibuild.py` of the
template_harness checkout beside it, never an installed copy.

## Start it

**1. Prepare the batch** (one Bash call per PR):

```sh
python3 <plugin>/scripts/sushici.py --project <batch dir> prepare \
    --pr <owner/repo#N> --clone <local clone of that repo> \
    [--push <extra branch>]... [--config <batch config>.json]
```

It makes a detached worktree of the PR head at `<batch>/pr<N>/<repo>`,
plus any sibling checkouts the config names, takes the PR's lock, and
prints a `start` block with the `agent` fields, the `caller_allow`
permission rules and the `result` command.

**2. Start the supervisor** with the Agent tool, once, using the `agent`
fields of the `start` block:

- `subagent_type`: `sushici:sushi-ci`
- `description`: `SushiCI: <batch name>`
- `prompt`: the printed `prompt` (it names the batch and tells the
  supervisor to pass `--project <batch>` on every call)
- `model`: leave it out
- `run_in_background: true`

You get one completion result: the notification that carries the
`=== SUSHICI RESULT ===` block. The supervisor's rounds never reach you.
Do not push to the PR's branch while it runs; it escalates `HEAD-MOVED` if
you do.

!!! note "Foreground in SushiCI 0.2.0"
    SushiCI 0.2.0 starts the supervisor in the foreground, and its skill and
    `start` block say so; SushiCI 0.3.0 replaces that with the background
    start shown above. Whichever version you have, follow the `agent` fields
    that `prepare` prints.

**Permissions.** A subagent runs with its caller's permissions, so the
caller's settings should allow exactly the `caller_allow` rules `prepare`
prints, and never a merge, rerun, cancel or push rule. The plugin's hook
denies everything else to the supervisor whatever the caller allows.

## The result

- `outcome: green`: every PR is green; `jobs:` lists each job's time,
  longest first, flagged over 30 and over 50 minutes (the
  [CI budget](../ci.md#the-ci-budget)).
- `outcome: escalated`: every failed job of the head, each with its class,
  verdict and key log lines; jobs a round fixed are marked `fixed in <sha>`.

If the final message is not a well-formed block, run the printed `result`
command (`sushici.py --project <batch> result`).

## Configure

`~/.sushi/sushici.json`, overlaid by `<batch>/.sushi/sushici.json`;
`$SUSHICI_CONFIG` replaces both. A `"repos": {"owner/repo": {...}}` section
overrides keys for one repository. The main keys:

| Key | Default | Meaning |
|---|---|---|
| `gate_command` | none | Runs through `sh` in the PR tree after a fix; placeholders `{tree}`, `{pr_dir}`, `{batch}`, `{key}`, `{repo}`, `{owner}`, `{number}`. Without one, every fix escalates |
| `gate_ok_regex` | none | Text the gate must also print |
| `regen_allow`, `regen_map` | see README | Which regenerate commands may run, and replacements for the command CI printed |
| `protected_paths` | workflows, tests, baselines, thresholds, locks | A fix touching one escalates |
| `max_fixes` | 3 | Fixes per PR; the same class failing again after its fix escalates at once |
| `max_wall_hours` | 4 | The whole watch |
| `timeout_factor`, `timeout_slack_minutes` | 1.5, 10 | A job's timeout from its longest recent successful run |
| `flag_minutes` | `[30, 50]` | Job times flagged in the result |
| `siblings` | `[]` | Checkouts placed beside the PR tree, such as template_harness |

`examples/gui_forms.json` is one complete batch config.

## Known failure classes

Fixable: `stale-generated` (a committed generated file is out of date) and
`cert-err33-c` (an unchecked `fprintf`/`fputs` to `stderr`). Named but never
fixed: `timeout`, `runner-lost`, `compile-error`, `test-failure`,
`gate-finding`, `cancelled`, `run-failure`, `overdue`, `unknown`.

## The script

`scripts/sushici.py` (Python 3.9+, standard library only; GitHub through
`gh api`). Every call takes `--project <batch>`. Subcommands: `prepare`,
`start`, `playbook`, `begin`, `durations`, `status`, `wait`, `triage`,
`classify`, `log`, `regen`, `fixlock`, `fixunlock`, `gate`, `push`,
`escalate`, `summary`, `result`. The supervisor runs them; a caller runs
`prepare` and, if needed, `result`.
