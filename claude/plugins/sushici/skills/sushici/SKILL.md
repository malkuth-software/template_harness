---
name: sushici
description: Hand one pull request, or a set of them, to the SushiCI supervisor (Haiku), which watches GitHub CI job by job on its own timeouts, fixes known small failure classes through SushiBuild's sushi-fixer, gates, commits and pushes, and returns one SUSHICI RESULT block (green with job times, or escalated). Use when a PR's CI must be watched to green and your role allows pushing its branch (for example the integrator), instead of watching CI yourself.
---

# Watching CI through SushiCI

The supervisor must run as its own session on Haiku. **Do not start it with the Agent tool**:
a subagent's turns and its result still reach you, which is what SushiCI exists to avoid.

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

## 2. Start the supervisor session
Use the `start` block `prepare` printed:
- CLI (preferred): run the printed `cli` line in its own terminal. It loads sushibuild and
  sushici from template_harness (`--plugin-dir` twice) for that session only and starts the
  `sushici:sushi-ci` agent on Haiku.
- Desktop app: a session there cannot take plugin directories. Use it only when the app's
  `fransushi` marketplace is template_harness's `claude/` with both plugins enabled; then start a
  separate session with `cwd` = the batch directory, a Haiku model, `wake_when_done: true`, and
  the printed `prompt`.

`prepare` writes the batch's `.claude/settings.json`: it allows only the gh reads, git steps,
ssh and rsync forms the supervisor needs, and denies merging (yours or the coordinator's call
alone), reruns, cancels, writing `gh api` calls, forced or deleting pushes, hard resets and ref
deletion. Trust the batch folder when asked, so its allow rules apply.

Add to the prompt anything the supervisor must know (for example "report to session X with
SendMessage"); by default it ends its turn with the block and you are woken once.

Then stop watching CI yourself, and do not push to the PR's branch while the supervisor runs:
it escalates `HEAD-MOVED` if you do.

## 3. What comes back
One block, `=== SUSHICI RESULT ===` to `=== END SUSHICI ===`. If the message has no well-formed
block, run the printed `result` command (`sushici.py --project <batch> result`); it checks the
block the summary saved and prints its fields.

- `outcome: green`: every PR is green. `jobs:` lists each job's time, longest first, flagged
  `OVER 30` or `OVER 50` (minutes). `fixes:` lists every commit SushiCI pushed.
- `outcome: escalated`: at least one PR was set aside. Its `escalation:` gives the job, the
  class, why it isn't fixable within the playbook, the log path and the key log lines. Fix it
  yourself (or hand it on), then prepare and start a new batch.
- `outcome: failed`: the tooling broke; read `reason:`.
