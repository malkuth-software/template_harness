---
name: sushici
description: Hand one pull request, or a set of them, to the SushiCI supervisor (Haiku), which watches GitHub CI job by job on its own timeouts, classifies every failed job, fixes known small failure classes through SushiBuild's sushi-fixer in one round, gates, commits and pushes, and returns one SUSHICI RESULT block (green with job times, or escalated with every failed job). Use when a PR's CI must be watched to green and your role allows pushing its branch (for example the integrator), instead of watching CI yourself.
---

# Watching CI through SushiCI

## 1. Prepare the batch (one Bash call)
Pick a fresh batch directory, then for each PR:

    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sushici.py" --project <batch dir> prepare \
        --pr <owner/repo#N> --clone <a local clone of that repo> [--push <extra branch>]... \
        [--config "${CLAUDE_PLUGIN_ROOT}/examples/gui_forms.json"]

- It makes a detached worktree of the PR head at `<batch>/pr<N>/<repo>`, plus any `siblings`
  the project config names (for gui_forms: `template_harness`, which its gate needs), takes the
  PR's lock, and prints a `start` block.
- The fix commits always go to the PR's head branch. Add `--push <branch>` for each other
  branch that must move with it (for example the local rollup branch the checkpoint was cut from).
- The batch's `.sushi/sushici.json` (or `~/.sushi/sushici.json`) holds the gate command,
  regenerate map and limits; see the plugin README. For gui_forms, `--config` with
  `examples/gui_forms.json` copies in the M4 house-style gate and the regenerate map.
  Without a `gate_command`, every fix escalates.

## 2. Call it
Use the Agent tool once, **in the background**, with the `start` block's `agent` fields:

- `subagent_type`: `sushici:sushi-ci`
- `description`: `SushiCI: <batch name>`
- `prompt`: the printed `prompt` (it names the batch and says to pass `--project <batch>` on every
  call), plus anything the supervisor must know.
- `run_in_background`: `true`. Never in the foreground (it would hold your turn) and never as a
  side session (its rounds would reach you).
- `model`: leave it out (the agent runs on Haiku).

Then carry on with other work, or end your turn. You are woken once, by the completion
notification, which carries the SUSHICI RESULT block. Its waiting lives in `sushici.py wait`
(under 10 minutes per Bash call), so it may run for hours. Do not push to the PR's branch while
it runs: it escalates `HEAD-MOVED` if you do.

**Permissions.** A background subagent runs in your directory with your permissions and can
answer no prompt, and the batch's `.claude/settings.json` does not load for it. Everything it runs
is `python3 <plugin>/scripts/sushici.py ...` (GitHub reads included), so your settings need exactly
one rule, the `caller_allow` line `prepare` prints:

    Bash(python3 *sushici/scripts/sushici.py *)

Never add gh rules for it (`Bash(gh api repos/*)` would also allow API writes such as a merge PUT),
nor merge, rerun, cancel or push rules. The plugin's hook denies everything else it tries, cleanly.

The one thing outside the script is the fixer's edit of the locked file (Read and Edit by the
`sushi-fixer` agent). Keep the batch directory inside your project directory and run in a mode
that accepts edits there; otherwise the edit cannot be approved in the background, the fixer
reports `unclear`, and the PR escalates without a fix.

## 3. What comes back
One block, `=== SUSHICI RESULT ===` to `=== END SUSHICI ===`. If the reply has no well-formed
block, don't read the outcome from its text: run the printed `result` command
(`sushici.py --project <batch> result`); it checks the block the summary saved and prints its
fields.

- `outcome: green`: every PR is green. `jobs:` lists each job's time, longest first, flagged
  `OVER 30` or `OVER 50` (minutes). `fixes:` lists every commit SushiCI pushed.
- `outcome: escalated`: at least one PR was set aside. Its `escalation:` gives why, the head, and
  every failed job of that head: its class, its verdict (`fixed in <sha>` for jobs the last round
  fixed, else why it is not fixable here), the log path and its key log lines. Fix the rest
  yourself (or hand it on), then prepare and call a new batch.
- `outcome: failed`: the tooling broke; read `reason:`.

## How the human watches
The supervisor's work is visible while it runs, without reaching you: in the CLI `/tasks`, select
the SushiCI task, Enter for its transcript (the fixer's runs nest under it); in the desktop app,
the subagent view; on disk, `<batch>/.sushi/logs/sushici.log` and `<batch>/.sushi/state/sushici/`.
