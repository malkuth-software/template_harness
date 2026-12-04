# Wasabi

Guard hooks for Claude's Bash commands, each from a real incident in a
multi-agent setup:

| Guard | Does |
|---|---|
| `shared_tree` | **Denies** stash, branch switches, clean, `commit -a`, hard reset and rebase in a working tree other agents share |
| `crlf` | **Denies** a `git add` or `git commit` that would put CRLF line endings into more than 20 files, or into any file `.gitattributes` pins to `eol=lf` |
| `fetch` | **Asks** before `git clone`, curl or wget downloads and CMake FetchContent configures (package installs only if you turn on `package_install`) |
| `stdin_wait` | **Warns**, never blocks, about commands that will wait on stdin forever |

Wasabi parses each command the way a POSIX shell would (chains, pipes,
subshells, quoting, `sh -c` strings, ssh remote commands) and finds the
repository each git command really targets. It never returns `allow`, so
your own permission rules still apply. If the hook fails, it logs the error
and lets the command through.

Source: `claude/plugins/wasabi/` (README, `scripts/wasabi.py`,
`skills/wasabi-status`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install wasabi@fransushi
```

`new_app` enables it and writes `.sushi/wasabi.json`.

## Start it

The guards run by themselves once the plugin is enabled. `shared_tree` does
nothing until a tree is marked shared:

```sh
python3 <plugin>/scripts/wasabi.py mark-shared [DIR]            # marks this clone or worktree
python3 <plugin>/scripts/wasabi.py mark-shared --unmark [DIR]
python3 <plugin>/scripts/wasabi.py status [DIR]                 # active guards, config sources, shared or not
python3 <plugin>/scripts/wasabi.py check --cwd DIR -- 'CMD'     # what CMD would trigger
python3 <plugin>/scripts/wasabi.py parse 'CMD'                  # how Wasabi splits CMD
```

The marker lives in the repository's own git directory, so each clone and
worktree is marked separately and the marker can never be committed. The
`wasabi-status` skill explains which guards are active and why.

## Configure

`<project>/.sushi/wasabi.json`, or `~/.sushi/wasabi.json` for every
project (the project file wins). All four guards are on by default. The
keys: `guards` (turn each on or off), `shared_tree` (`paths`, per-tree
`trees`, `rules` with `deny`, `ask` or `off` per operation, a `note`),
`crlf` (`max_files`, `allow_paths`), `fetch` (`allow_hosts`,
`allow_commands`, `ask_commands`, `package_install`) and `stdin_wait`.
Other plugins (SushiBuild, SushiComms, SushiWrap, SushiRice) respect a tree
Wasabi marks shared and do not create `.sushi/` in it.
