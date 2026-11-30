# SushiWrap

Keeps each worker's role, track, branch, worktree and latest resume note in
a worker record (a **seat** file), so a host that resets on a timer, or a
move to another machine, loses only the conversation.

- **Seats:** one Markdown file per seat with a JSON header and the latest
  resume note. `seat take` claims a seat for this host and prints a resume
  brief a fresh session can act on.
- **Deadlines:** when this host resets. A monitor prints a shutdown
  checklist 30, 15 and 5 minutes before; a hook gives busy sessions a
  one-line reminder in the last 30 minutes.
- **`shutdown-check`:** checks that every seat's resume note is fresh and
  its worktree has no uncommitted changes to tracked files.
- **`survey` and `provision`:** record a build host as a manifest (OS,
  cores, memory, toolchain versions, repositories, with secrets redacted),
  locally or over ssh, and print a plan to rebuild it. Provision never runs
  anything.

Source: `claude/plugins/sushiwrap/` (README, `scripts/sushiwrap.py`,
`skills/take-seat`, `skills/shutdown`, `monitors/`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushiwrap@fransushi
```

`new_app` enables it, writes `.sushi/sushiwrap.json` and creates the app's
seats in the projects repository.

## Start it

In a fresh session, use the `take-seat` skill, or run the script. With
`S="python3 <plugin>/scripts/sushiwrap.py"`:

```sh
$S seat init w4 --role coder --track tracks/<app>/w4.md --branch claude/x --worktree <path>
$S seat take w4                                   # claim it for this host; print the resume brief
$S seat pointer w4 --text "Done A; claude/x @ abc123; next: B" --append-track
$S seat list
$S deadline set --from-boot 8h                    # or --in 45m, or --at 2026-11-11T18:00
$S shutdown-check [--seat w4] [--max-age 30]      # exit 1 on any failure
$S survey [--host <build-host>] [--out manifests/<name>] [--anonymize] [--json]
$S provision --manifest manifests/<name>.json
```

Before a reset or a planned stop, use the `shutdown` skill.

## Configure

Optional. Without configuration, seats live in `<project>/.sushi/seats/`
and the deadline in `<project>/.sushi/state/sushiwrap/deadline.json`.
`~/.sushi/sushiwrap.json`, then `<project>/.sushi/sushiwrap.json`;
`$SUSHIWRAP_CONFIG` replaces both. Keep seats in a synced coordination
repository, set once per machine:

```json
{"seats_dir": "<coordination repo>/desks/seats"}
```

A deadline applies only to the host that set it unless set with
`--scope all`. Seat identity for hooks comes from `SUSHI_SEAT` and
`SUSHI_ROLE`.
