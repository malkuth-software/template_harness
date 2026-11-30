# SushiComms

Typed handoff and question tickets between workers (seats). The
orchestrator, the coordinating session, assigns roles; each role has
responsibilities and channels, and seats file handoffs, returns and
questions as validated tickets through one small program. Every ticket
lives in one JSON store, which hooks keep seats from reading or editing
directly.

Source: `claude/plugins/sushicomms/` (README, `scripts/sushicomms.py`,
`skills/file-ticket`, `skills/orchestrate-roles`, `monitors/`, `examples/roles.json`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushicomms@fransushi
```

`new_app` enables it and writes `.sushi/sushicomms.json` and the role
registry `.sushi/sushicomms/roles.json`.

## Start it

Each seat starts with its identity in the environment: `SUSHI_ROLE`
(`orchestrator`, `coder`, `integrator`, `standby`, `researcher`, or any role
in the registry) and `SUSHI_SEAT` (for example `w4`). A subagent seat runs
the program with its own prefix, because it inherits its parent's
variables.

The orchestrator creates and checks the registry once:

```sh
SUSHI_ROLE=orchestrator python3 <plugin>/scripts/sushicomms.py registry init
SUSHI_ROLE=orchestrator python3 <plugin>/scripts/sushicomms.py registry validate
```

Then seats use the skills (`file-ticket` for workers, `orchestrate-roles`
for the orchestrator) or the program directly. With
`S='python3 <plugin>/scripts/sushicomms.py'`:

```sh
$S ticket file --type block-reserve --to coder --to-seat w4 --block 1 --batch b1 --intent "ListView"   # orchestrator
$S handoff --branch claude/x --block 1 --intent ... --touched ... --tests ... --risks ...              # coder
$S ticket claim T0003-w4                                                                              # integrator
$S ticket update T0003-w4 --status batched --detail "integration batch 13"                            # integrator
$S ticket list --open
$S export-queue [--all] [--out FILE]      # open handoffs as INTEGRATION_QUEUE.md entries
$S import-queue INTEGRATION_QUEUE.md      # a dry run; --apply (orchestrator) creates the tickets
```

Ticket types: `handoff` (coder to integrator), `return` (integrator to the
orchestrator, who routes it to the coder), `question` (to the orchestrator,
with numbered options), `done`, `block-reserve`, `notify`. Ids are
`T<number>-<seat>`.

## What it adds to a session

- **The `dropbox` monitor**, in the orchestrator's session only, prints one
  line when a batch-complete rule is met (all reserved blocks of a batch
  handed off, or N of M).
- **Store guard:** any command or tool that names the ticket store is
  refused, except the program itself.
- **Identity check:** a ticket command run under a role other than the
  seat's own is refused.
- **Role rule reminders**, once per session per rule (for example, a coder
  starting a build), and a reminder when a non-orchestrator seat starts an
  agent.

## Configure

`~/.sushi/sushicomms.json`, overlaid by `<project>/.sushi/sushicomms.json`:
`state_file` (the store; it can live in a synced coordination repository,
which the orchestrator commits), `registry_file`, `monitor`,
`monitor_interval_s`. Environment overrides: `SUSHICOMMS_STATE`,
`SUSHICOMMS_REGISTRY`, `SUSHICOMMS_PROJECT`.
