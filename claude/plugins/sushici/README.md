# SushiCI

Hand a pull request's CI to a tiny model and get one answer back, the way SushiBuild does for a
build. The caller prepares a batch directory and calls the `sushi-ci` supervisor (Haiku) once with
the Agent tool, **in the foreground**, exactly as it calls `sushi-build`: a foreground subagent
sends no interim notices and returns one block. The supervisor reads each job's typical duration
from recent runs, holds every job to a timeout it derives from that, and checks job by job at
intervals it picks itself. When a job fails it waits until every job of that head has finished,
then fetches and classifies **every** failed job's log in one round. Known small classes are fixed
in that round: a stale generated file is regenerated, a one-file source fix goes to SushiBuild's
existing `sushi-fixer`. Then it runs the project gate, commits, pushes the PR branch and keeps
watching. It ends only when every PR is green (with job times, flagged over 30 or 50 minutes) or
escalated (every failed job of the head, each with its class, verdict and key log lines), with
one `SUSHICI RESULT` block. The caller hears nothing in between.

```
caller ──prepare──▶ <batch>/pr<N>/<repo> (worktree at the PR head) + PR lock
       ──Agent tool, foreground──▶ sushi-ci (haiku), cwd = the caller's, every call --project <batch>
             │ durations → status → wait --max <its choice> --until-change → ...
             │ FAILING: wait on until every job of the head has finished
             │ FAILED: triage (fetch and classify every failed job, one plan for the round)
             ├── regen ............ stale generated file: the CI's command, run in the tree
             ├── fixlock ─▶ sushibuild:sushi-fixer (sonnet), one file, lock in <batch>, SushiBuild's hook
             ├── gate ............. the project's gate on the tree, in its own M4 workspace
             ├── push ............. commit, push the PR branch (+ extra targets); escalate the
             │                      jobs the round could not fix, or wait again
             └── green / escalated ─▶ SUSHICI RESULT block (the subagent's only message)
```

There are no CI watchers, polling hooks or background monitors. The only waiting is
`sushici.py wait`, inside the supervisor's own Bash call (a Bash call lasts at most 10 minutes
and Claude Code refuses a foreground `sleep`, so the wait lives in the script). `wait` prints one
line per call; the supervisor's single foreground turn may run for hours.

## Use

From the caller (an integrator), follow the `sushici` skill:

```bash
SC=<template_harness>/claude/plugins/sushici/scripts/sushici.py   # or the installed copy
python3 $SC --project ~/Developer/work/sushici/b500 prepare \
    --pr malkuth-software/gui_forms#500 --clone ~/Developer/gui_forms \
    --config "$(dirname $SC)/../examples/gui_forms.json"
```

It prints a `start` block:

- **`agent`** (the way to start it): call the Agent tool once with `subagent_type:
  "sushici:sushi-ci"`, the printed `prompt`, no `model`, and never `run_in_background`. The
  prompt names the batch and tells the supervisor to pass `--project <batch>` on every call.
  The caller's session must have both plugins enabled (sushibuild for `sushi-fixer` and its hook,
  sushici for the agent and its hook), from template_harness's `claude/` marketplace.
- **`caller_allow`**: the Bash rules the caller's own settings need so the supervisor runs without
  prompts (`python3 <sushici.py> *` and the gh reads). A subagent uses its parent's permissions.
- **`cli`** (alternative, for a watch nobody waits on): `cd <batch> && claude --plugin-dir
  <template_harness>/claude/plugins/sushibuild --plugin-dir <template_harness>/claude/plugins/sushici
  --agent sushici:sushi-ci --model haiku "<prompt>"`, in its own terminal. The block stays in that
  terminal and in `last-result.txt`.

The desktop app's linked side session is no longer documented: a linked session's rounds still
reach its parent, which is what the foreground call avoids, and it needed the app's marketplace
switched to template_harness.

SushiCI always calls template_harness's `sushibuild.py` (the plugin beside it, with `--project
<batch>`), never an installed copy. `sushibuild_script` or `$SUSHIBUILD_SCRIPT` may name another
checkout of the same source.

## Isolation and permissions

The batch keeps everything of a run apart from the caller, in either start mode:

- **State and the fixer's lock** live in the batch. Every supervisor call passes `--project
  <batch>`; `fixlock` takes SushiBuild's lock through `sushibuild.py --project <batch> lock`, so the
  lock is `<batch>/.sushi/state/sushibuild/fixlock.json`, never in the caller's tree.
  SushiBuild's hook finds it there for the fixer even though the fixer's session directory is the
  caller's: it accepts a lock held in a `.sushi/state/sushibuild/` of a directory above the file
  being edited, when that lock names exactly that file.
- **The gate** runs in its own M4 workspace (`/Volumes/Storage/sushici/<key>` for gui_forms),
  never the integrator's M4 tree.
- **The denials.** The owner's ruling: the supervisor may run only the variations needed to read
  or fix bugs, never merge; merging, forced or not, is for an integrator or coordinator alone.

Which layer enforces what:

| Denied for the supervisor | Foreground Agent-tool start | `claude --agent` in the batch |
|---|---|---|
| `gh pr merge` in any form, `--auto`, `gh api` on merge or graphql paths | plugin hook | batch settings + plugin hook |
| `gh run rerun`, `gh run cancel`, `gh workflow run` | plugin hook | batch settings + plugin hook |
| `gh api` other than GET (`-X`/`--method` not GET, `-f`, `-F`, `--field`, `--raw-field`, `--input`) | plugin hook | batch settings + plugin hook |
| any `git push` from Bash (forced, `:`/`+` refspec, `--delete`, `--mirror`, `--prune`, `--all`, or plain) | plugin hook | batch settings (the forcing and deleting forms) + plugin hook (all) |
| `git branch -d`, `-D`, `--delete`; `git tag -d`; `git update-ref -d`; `git reset --hard` | plugin hook (every git verb but reads) | batch settings + plugin hook |
| edits outside its state, `cd`, `sleep`, `gh run watch`, builds, other agents, a background fixer | plugin hook | plugin hook |
| the push SushiCI itself makes | `sushici.py push`: plain `HEAD:refs/heads/<target>`, targets validated as branch names, no force; the hook never sees it (not a Bash tool call) | same |

- **Plugin hook** (`hooks/hooks.json`, `sushici.py hook`): keys on the agent type `sushi-ci`
  (or, for a plain session, the `begin` record), so it applies wherever the supervisor runs. It
  allows a short list (sushici.py on its own batch, gh reads, read-only git and text tools) and
  denies everything else; the denials above are a subset. On `begin` it records the batch for
  that agent (`~/.sushi/state/sushici/supervisors/`) and from then on refuses `sushici.py` calls
  on any other batch.
- **Batch settings** (`<batch>/.claude/settings.json`, written by `prepare`): Claude Code
  permission rules. They load only for a session whose project directory is the batch, so only in
  the `cli` start. Allowed: `python3` on `sushici.py` and template_harness's `sushibuild.py`;
  `gh pr view|checks|diff`, `gh run view|list`, `gh api repos/...` reads; `git status|diff|log|show`,
  and in the PR tree `fetch`, `add`, `commit`, `checkout` and `push origin HEAD:refs/heads/<each
  push target>` (plain); `git -C <clone> worktree add ... <batch>/...`; `ssh m4mini ...`;
  `rsync ... m4mini:/Volumes/Storage/sushici/...`. Denied (deny wins over allow): the forms in the
  table. These match the command text Claude writes, so a form written differently is not matched;
  project `allow` rules apply only after the folder is trusted, `deny` rules at once.
- **Caller's settings**: in a foreground start the supervisor's Bash calls are judged by the
  caller's permission rules and mode. Its denials still apply; its allows should cover only the
  `caller_allow` list. The hook denies the rest whatever the caller allows.
- **Playbook** (`agents/sushi-ci.md`): the rules in words, the third layer.

Read the result with the printed `result` command if the final message is not a well-formed block.

## Batch layout and state

```
<batch>/.sushi/sushici.json          the batch's config (optional)
<batch>/.sushi/state/sushici/        batch.json, durations-*.json, pr-<repo>-<N>/ (status, plan,
                                     logs/job-*.log, gate-*.log), supervisor.json, last-result.txt
<batch>/.sushi/state/sushibuild/     only SushiBuild's fixlock.json while the fixer runs
<batch>/.sushi/logs/sushici.log
<batch>/pr<N>/<repo>                 detached worktree of the PR head (from --clone)
<batch>/pr<N>/<sibling>              siblings the config names, e.g. template_harness
~/.sushi/state/sushici/locks/        one lock per PR, so two batches never push the same PR
~/.sushi/state/sushici/supervisors/  which batch each running supervisor agent began (for the hook)
```

The PR tree mirrors CI's checkout layout (`<repo>` with its siblings beside it), so commands that
use `../template_harness` work. SushiCI's state is separate from SushiBuild's, and it never
touches the caller's own trees or `.sushi/`.

**Why every call names the batch.** A foreground supervisor runs in the caller's directory, so
nothing may be found from the session's directory: the script takes `--project <batch>`, the hook
takes the batch from the supervisor's `begin`, and SushiBuild's hook takes the fixer's lock from
the directory above the file. The supervisor never `cd`s (its hook denies `cd`).

## Configure

`~/.sushi/sushici.json`, overlaid by `<batch>/.sushi/sushici.json` (`$SUSHICI_CONFIG` replaces
both). A `"repos": {"owner/repo": {...}}` section overrides any key for one repository.

```json
{
  "gate_command": null,
  "gate_ok_regex": null,
  "gate_timeout_s": 540,
  "regen_allow": "^python3? (?:-[BI] )*tools/[\\w./-]+\\.py(?: [\\w./=:-]+)*$",
  "regen_map": [],
  "regen_timeout_s": 300,
  "protected_paths": [".github/*", "*/tests/*", "tests/*", "*/test/*", "test/*", "*baseline*", "*threshold*", "*.lock"],
  "max_fixes": 3,
  "max_wall_hours": 4,
  "history_runs": 8,
  "durations_ttl_hours": 6,
  "timeout_factor": 1.5,
  "timeout_slack_minutes": 10,
  "default_job_timeout_minutes": 60,
  "queue_timeout_minutes": 30,
  "no_runs_timeout_minutes": 10,
  "flag_minutes": [30, 50],
  "remote": "origin",
  "commit_trailer": null,
  "siblings": [],
  "sushibuild_script": null,
  "fixer_model": null
}
```

- `gate_command` runs through `sh` in the PR tree after a fix; placeholders `{tree}`, `{pr_dir}`
  (the tree's parent), `{batch}`, `{key}`, `{repo}`, `{owner}`, `{number}`. It must exit 0, and
  print `gate_ok_regex` when that is set. Without a gate, every fix escalates.
- A job's timeout is the larger of `timeout_factor` x its longest recent successful run and that
  longest run + `timeout_slack_minutes`; with no history, `default_job_timeout_minutes`. A job
  past its timeout, queued past `queue_timeout_minutes`, or a head with no runs after
  `no_runs_timeout_minutes`, is escalated, never cancelled or rerun. These are SushiCI's own
  patience limits; it never changes CI's.
- `regen_map` replaces the command CI printed with a sequence (first matching substring wins).
  Every command must match `regen_allow`, since it comes from a log.
- `protected_paths` (fnmatch on tree-relative paths): a fix that would touch one escalates.
- `max_fixes` per PR; the same class failing again after a fix of that class escalates at once.

`examples/gui_forms.json` is the gui_forms batch config; pass it to `prepare --config`. Its gate
runs `stxc-batch/.int/house-style.sh` on the M4, but in a workspace of its own so the
integrator's M4 tree is untouched; `-c` syncs by content because the laptop clock runs behind:

```json
{
  "siblings": [{"name": "template_harness", "clone": "~/Developer/template_harness", "ref": "origin/main"}],
  "gate_command": "ssh -o BatchMode=yes m4mini 'mkdir -p /Volumes/Storage/sushici/{key}/.int' && rsync -rlpc --delete --exclude=.git --exclude=.sushi --exclude=.int {pr_dir}/ m4mini:/Volumes/Storage/sushici/{key}/ && rsync -c ~/Developer/gui_forms_integration/stxc-batch/.int/house-style.sh m4mini:/Volumes/Storage/sushici/{key}/.int/ && ssh -o BatchMode=yes m4mini 'cd /Volumes/Storage/sushici/{key} && zsh .int/house-style.sh'",
  "gate_ok_regex": "house-style: \\d+ commands, 0 failed",
  "regen_map": [
    {"match": "control_registry", "commands": ["python3 -B tools/control_registry.py members", "python3 -B tools/control_registry.py render", "python3 -B tools/generate_library_docs.py"]},
    {"match": "generate_library_docs", "commands": ["python3 -B tools/control_registry.py members", "python3 -B tools/control_registry.py render", "python3 -B tools/generate_library_docs.py"]}
  ],
  "commit_trailer": "Co-Authored-By: Claude <noreply@anthropic.com>"
}
```

## Known classes

`scripts/sushici.py` keeps them in `KNOWN_CLASSES`, tried in order; fixable ones first. A class
is one decorated function:

```python
@known_class("stale-generated", True, "a committed generated file is out of date; regenerate it")
def detect_stale(text, context):        # context: {"tree": PR tree, "config": config}
    ...                                 # None when it doesn't match, else
    return {"problems": [...],          # non-empty: matched, but not fixable after all
            "steps": [{"kind": "regen", "commands": [...]}            # or
                      {"kind": "fixer", "file": abs, "errors": [...], "fix": "exact edit"}],
            "message": "the commit message"}
```

- `stale-generated` (fixable): `X is stale; run <command>`; regenerate, with `regen_map`.
- `cert-err33-c` (fixable): each site must be a plain `fprintf`/`fputs` to `stderr` in the tree;
  the fixer wraps it in `static_cast<void>(...)` and adds
  `// Nowhere to report a failed write to standard error.` above it. Any other site escalates.
- Named, never fixed: `timeout`, `runner-lost`, `compile-error`, `test-failure`,
  `gate-finding`, plus `cancelled`, `run-failure` and `overdue` from the job state, and `unknown`.

### One round per head

A head with a failed job is `FAILING` while other jobs still run, and `FAILED` once every job has
finished (or the rest are overdue). `triage` runs only on `FAILED`, so it classifies every failed
job of the head together. The fixable ones become one plan: one regen step, one fixer step per
file, one gate, one commit. If some jobs are not fixable, that round is still fixed and pushed,
and `push` then escalates the PR with the whole list (fixed jobs marked `fixed in <sha>`). If
nothing is fixable, or the round would pass the fix limit or touch a protected file, it escalates
without fixing. `escalate` classifies any failed job the last triage did not cover (a FAILING head
at the wall cap, for example), so an escalated result always lists every failed job of its head.
The price: a fix waits for the head's slowest job.

## Script

`scripts/sushici.py` (Python 3.9+, standard library only; GitHub through `gh api`):

```bash
sushici.py --project BATCH <subcommand> ...   # the supervisor always passes --project
sushici.py prepare --pr OWNER/REPO#N --clone PATH [--push REF]... [--sibling NAME=CLONE[@REF]]... [--config FILE]
sushici.py start | playbook | begin
sushici.py durations [--pr P] [--refresh]
sushici.py status [--pr P] [--json]
sushici.py wait [--pr P] [--max S] [--until-change] [--every S]
sushici.py triage --pr P            # every failed job at the settled head -> one plan: fix | escalate | wait
sushici.py classify LOG [--tree DIR]
sushici.py log --pr P --job ID
sushici.py regen --pr P
sushici.py fixlock --pr P --file F  # sushibuild.py lock in the batch root + the fixer prompt
sushici.py fixunlock --pr P --file F --status applied|not-one-file|unclear
sushici.py gate --pr P
sushici.py push --pr P              # only the exact tree the gate passed
sushici.py escalate --pr P --reason R   # with every failed job of the head
sushici.py summary [--outcome failed --reason R]
sushici.py result [FILE|-]
```

Jobs are judged, not runs: runs are filtered by the PR's head SHA, the newest run per workflow
counts, and each job is ok, running, queued, failed, or overdue. Elapsed times use GitHub's clock
(from the `Date` header), not this machine's.

## What it does on your machine (disclosure)

- **One `PreToolUse` hook** on `Edit|Write|MultiEdit|NotebookEdit|Bash|Agent|Task`, in every
  session where the plugin is enabled. It acts only on the supervisor: the `sushi-ci` agent
  (started by the Agent tool or by `claude --agent`), or a plain session that ran `sushici.py
  begin` in a batch directory (recorded in `supervisor.json`). For it, the hook **denies** edits
  outside its batch's state directory; Bash other than `sushici.py --project <its batch>`, gh reads
  and read-only git and text tools (so no `cd`, `sleep`, builds, `rm`, redirects into files,
  `gh pr merge|close|edit|comment`, `--auto`, `gh run rerun|cancel|watch`, `gh workflow run`, gh api
  other than GET or on merge/graphql paths, `git push|commit|reset|checkout|fetch`, `git branch`
  other than listing); and Agent calls other than a foreground `sushi-fixer` while a lock is held
  in its batch. It writes one small record per supervisor agent under
  `~/.sushi/state/sushici/supervisors/`. SushiBuild's hook governs the fixer. Everyone else passes
  untouched. The Bash check is best-effort pattern matching, not a sandbox.
- **Runs** `gh api` (reads, plus job logs), `git` in the PR trees (fetch, worktree add, add,
  commit, push without force), the regenerate commands that pass `regen_allow`, and your
  `gate_command`. It never reruns, cancels, merges or force-pushes.
- **Writes** the batch directory, the PR lock files, the supervisor records, and SushiBuild's lock
  in the batch while the fixer runs. Never the caller's tree or its `.sushi/`.
- It does not change permissions or settings. A hook error is caught and logged.

## Limits

- `new_app` does not enable SushiCI in generated apps; the integrator loads it for its own
  supervisor sessions.
- That hooks receive `agent_type` for the supervisor (a subagent, or a `claude --agent` session)
  is assumed; SushiBuild relies on the same for its fixer. The `begin` record covers a plain
  session in the batch. Without the sushici plugin enabled in the caller's session there is no
  `sushi-ci` agent to call at all.
- The fixer's edits in the batch need template_harness's SushiBuild (the lock-above-the-file
  rule). An older installed SushiBuild denies them; the fixer then reports `unclear` and the PR
  escalates, so the failure is safe but nothing is fixed.
- A foreground supervisor's Bash calls go through the caller's permission mode: without the
  `caller_allow` rules the caller is prompted for each.
- The gate on the M4 copies the tree without `.git`; a gate command that needs git history
  fails and escalates.
- A fix pushes a new head; the old head's still-running jobs are not cancelled.

License: MIT.
