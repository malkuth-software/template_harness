# SushiCI

Hand a pull request's CI to a tiny model and get one answer back, the way SushiBuild does for a
build. The caller prepares a batch directory and starts a **separate session** on Haiku there
(not a subagent: a subagent's turns still reach and wake its parent). That session, the
`sushi-ci` supervisor, reads each job's typical duration from recent runs, holds every job to a
timeout it derives from that, and checks job by job at intervals it picks itself. When a job
fails it fetches and classifies the log. A known small class is fixed: a stale generated file is
regenerated, a one-file source fix goes to SushiBuild's existing `sushi-fixer`. Then it runs the
project gate, commits, pushes the PR branch and keeps watching. It ends only when every PR is
green (with job times, flagged over 30 or 50 minutes) or escalated (the job, the key log lines,
and why it isn't fixable here), with one `SUSHICI RESULT` block. The caller hears nothing in
between.

```
caller ──prepare──▶ <batch>/pr<N>/<repo> (worktree at the PR head) + PR lock
       ──start a Haiku session in <batch>──▶ sushi-ci (haiku)
             │ durations → status → wait --max <its choice> --until-change → ...
             │ FAILED: triage (fetch log, classify, plan)
             ├── regen ............ stale generated file: the CI's command, run in the tree
             ├── fixlock ─▶ sushibuild:sushi-fixer (sonnet), one file, SushiBuild's hook
             ├── gate ............. the project's gate on the tree
             ├── push ............. commit, push the PR branch (+ extra targets), wait again
             └── green / escalated ─▶ SUSHICI RESULT block (the session's only message)
```

There are no CI watchers, polling hooks or background monitors. The only waiting is
`sushici.py wait`, inside the supervisor's own Bash call (a Bash call lasts at most 10 minutes
and Claude Code refuses a foreground `sleep`, so the wait lives in the script). `wait` prints one
line per call.

## Use

From the caller (an integrator), follow the `sushici` skill:

```bash
SC=~/.claude/plugins/cache/fransushi/sushici/0.1.0/scripts/sushici.py   # or the source checkout
python3 $SC --project ~/Developer/work/sushici/b500 prepare \
    --pr malkuth-software/gui_forms#500 --clone ~/Developer/gui_forms \
    --config "$(dirname $SC)/../examples/gui_forms.json"
```

It prints a `start` block. Start the supervisor from it:

- **CLI** (preferred): the printed `cli` line, in its own terminal:
  `cd <batch> && claude --plugin-dir <template_harness>/claude/plugins/sushibuild --plugin-dir <template_harness>/claude/plugins/sushici --agent sushici:sushi-ci --model haiku "<prompt>"`.
  Both plugins come from template_harness for that session only, so `sushi-fixer` and
  SushiBuild's hook are template_harness's fixed copy; nothing else in your setup changes.
- **Desktop app**: a session there takes no plugin directories. It gets the template_harness
  plugins only if the `fransushi` marketplace the app knows is `<template_harness>/claude` (a
  directory source) with `sushibuild@fransushi` and `sushici@fransushi` enabled. Today that
  marketplace is the deprecated `~/Developer/fransushi`, so switching it is a setup change for
  the coordinator. With it: a new session with `cwd` = the batch, a Haiku model,
  `wake_when_done: true`, and the printed `prompt` (which prints and follows `sushici.py playbook`).

SushiCI always calls template_harness's `sushibuild.py` (the plugin beside it, with `--project
<batch>`), never an installed copy. `sushibuild_script` or `$SUSHIBUILD_SCRIPT` may name another
checkout of the same source.

## Permissions

`prepare` writes `<batch>/.claude/settings.json` (project settings of the supervisor's session).
Allowed: `python3` on `sushici.py` and template_harness's `sushibuild.py`; `gh pr view|checks|diff`,
`gh run view|list`, `gh api repos/...` reads; `git status|diff|log|show`, and in the PR tree
`fetch`, `add`, `commit`, `checkout` and `push origin HEAD:refs/heads/<each push target>` (plain);
`git -C <clone> worktree add ... <batch>/...`; `ssh m4mini ...`; `rsync ... m4mini:/Volumes/Storage/sushici/...`.
Denied (deny wins over allow): `gh pr merge` in every form, `gh api` on a merge path or graphql
(auto-merge), `gh run rerun|cancel`, `gh workflow run`, `gh api` with `-X`, `--method`, `-f`, `-F`,
`--field`, `--raw-field` or `--input`; `git push` with `--force`, `--force-with-lease`, `-f`, a `+`
refspec, `--delete`, `-d`, `:<ref>`, `--mirror`, `--prune`; `git reset --hard` (everywhere: an
allow rule can't exempt the batch from a deny); `git branch -d|-D|--delete`, `git tag -d`,
`git update-ref -d`. Merging belongs only to the integrator or the coordinator.

These are Claude Code Bash rules: they match the command text Claude writes, so a form written
differently (another flag order Claude Code can't normalise, a variable, a wrapper) is not matched;
the plugin hook and the playbook are the other two layers. Project `allow` rules apply only after
the batch folder is trusted; `deny` rules apply at once.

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
```

The PR tree mirrors CI's checkout layout (`<repo>` with its siblings beside it), so commands that
use `../template_harness` work. SushiCI's state is separate from SushiBuild's, and it never
touches the caller's own trees or `.sushi/`.

**Why the batch directory is the session's directory.** SushiBuild's hook finds the fixer's lock
in the `.sushi/state/sushibuild/` of the session's project root. To reuse `sushi-fixer` unchanged,
SushiCI takes that lock through `sushibuild.py lock`, run in the batch root, so the lock lands in
the batch, never in the caller's workspace. That is why the supervisor must start in the batch
and must never `cd` (its hook denies `cd`).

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
  `gate-finding`, plus `cancelled` and `run-failure` from the job state, and `unknown`.

## Script

`scripts/sushici.py` (Python 3.9+, standard library only; GitHub through `gh api`):

```bash
sushici.py prepare --pr OWNER/REPO#N --clone PATH [--push REF]... [--sibling NAME=CLONE[@REF]]... [--config FILE]
sushici.py start | playbook | begin
sushici.py durations [--pr P] [--refresh]
sushici.py status [--pr P] [--json]
sushici.py wait [--pr P] [--max S] [--until-change] [--every S]
sushici.py triage --pr P            # failed jobs at the head -> plan: fix | escalate
sushici.py classify LOG [--tree DIR]
sushici.py log --pr P --job ID
sushici.py regen --pr P
sushici.py fixlock --pr P --file F  # sushibuild.py lock in the batch root + the fixer prompt
sushici.py fixunlock --pr P --file F --status applied|not-one-file|unclear
sushici.py gate --pr P
sushici.py push --pr P              # only the exact tree the gate passed
sushici.py escalate --pr P --reason R
sushici.py summary [--outcome failed --reason R]
sushici.py result [FILE|-]
```

Jobs are judged, not runs: runs are filtered by the PR's head SHA, the newest run per workflow
counts, and each job is ok, running, queued, failed, or overdue. Elapsed times use GitHub's clock
(from the `Date` header), not this machine's.

## What it does on your machine (disclosure)

- **One `PreToolUse` hook** on `Edit|Write|MultiEdit|NotebookEdit|Bash|Agent|Task`, in every
  session where the plugin is enabled. It acts only on the supervisor: the `sushi-ci` agent, or
  the session that ran `sushici.py begin` in a batch directory (recorded in `supervisor.json`).
  For it, the hook **denies** edits outside its state directory; Bash other than `sushici.py`,
  `gh` reads, read-only `git` and text tools (so no `cd`, `sleep`, builds, `rm`, redirects into
  files, `gh run rerun|cancel|watch`, `gh workflow run`, `gh pr merge|close|edit`, writing
  `gh api` calls, `git commit|push|reset|checkout`); and Agent calls other than a foreground
  `sushi-fixer` while a lock is held. SushiBuild's hook governs the fixer, unchanged. Everyone
  else passes untouched. The Bash check is best-effort pattern matching, not a sandbox.
- **Runs** `gh api` (reads, plus job logs), `git` in the PR trees (fetch, worktree add, add,
  commit, push without force), the regenerate commands that pass `regen_allow`, and your
  `gate_command`. It never reruns, cancels, merges or force-pushes.
- **Writes** the batch directory, the PR lock files, and SushiBuild's lock in the batch while
  the fixer runs.
- It does not change permissions or settings. A hook error is caught and logged.

## Limits

- `new_app` does not enable SushiCI in generated apps; the integrator loads it for its own
  supervisor sessions.
- That `claude --agent` sessions send `agent_type` to hooks is assumed; the `begin` record is the
  fallback that also covers plain (desktop) sessions. Without the plugin enabled in the
  supervisor's session (a desktop session started without installing it), the supervisor rules
  hold only by the playbook; the fixer's one-file lock is still SushiBuild's hook.
- The gate on the M4 copies the tree without `.git`; a gate command that needs git history
  fails and escalates.
- A fix pushes a new head; the old head's still-running jobs are not cancelled.

License: MIT.
