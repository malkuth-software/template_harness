# macOS appliance

A Mac that runs only two kinds of CI job, for an organization whose builds run
on its Linux build host (`../nuc/`):

| Role | Label | Account | Runs |
|---|---|---|---|
| package | `gf-mac-package` | `gfpkg` | unpack a tree the Linux build host built, run its Mac tests, strip, sign ad hoc (`codesign --sign -`), `ditto` and `pkgbuild`, upload. No compiler (the jobs set `CC=/usr/bin/false`), no signing identity, no secrets |
| census | `gf-mac-census` | `gfcensus` | STXlib's macOS census (`tools/macos_api`): scan, generate, check, the native facts, and the run and compare of the facts programs the Linux host cross-built |

Nothing else runs on it. The machine keeps no secret but the GitHub App's key,
which no job can read, and nothing of a job outlives the job.

## What it runs

- **Two slots, one job at a time.** `gf-mac-runner-slot ROLE` runs as the launchd daemon
  `gf-mac-runner.ROLE` (root). It mints a just-in-time registration through the GitHub
  App (`../gf-jit.sh`, shared with the NUC), runs exactly one job as the role's account, wipes
  what the job left and repeats. The two slots' jobs share one lock, so the Mac runs one job
  at a time ("One job at a time" below).
- **Accounts instead of containers.** `gfpkg` and `gfcensus` are standard accounts: not
  administrators, no password (so no login of any kind), shell `/usr/bin/false`, hidden, not
  in `com.apple.access_ssh` or `com.apple.access_screensharing`, each with its own group and a
  home under `/Users` on the internal disk, mode 0700. Neither has sudo, a keychain item, Full
  Disk Access or any other privacy permission.
- **The jit config in the environment.** The slot starts `run.sh` through
  `sudo -u ACCOUNT --preserve-env=ACTIONS_RUNNER_INPUT_JITCONFIG,...`: the config never appears
  in a command line, which every account can read. The App's tokens reach curl on its standard
  input (`-H @-`) for the same reason.
- **The wipe after each job:** every process of the account is killed (`launchctl bootout
  user/UID`, then `pkill -KILL -u` until none is left); the work folder `~/job`, everything else
  in the home, the account's per-user temporary and cache folders under `/var/folders`, and its
  files at the top of `/tmp` and `/var/tmp` are deleted. A registration whose runner never
  started a job (no `Worker_*.log` in its `_diag`) is deleted on GitHub (`drop_runner`).
- **The runner, pinned and read-only.** GitHub's `actions-runner-osx-arm64` at
  `RUNNER_VERSION`, checked against `RUNNER_SHA256` (bootstrap.sh), in
  `/usr/local/lib/gf-runner/actions-runner-<version>`, root-owned. Each job runs an APFS clone
  of it (`cp -c`) in its work folder.
- **The tool cache, read-only.** `/usr/local/gf-toolcache` holds the Python the jobs'
  `setup-python` asks for (3.12), from actions/python-versions, pinned by version and
  SHA-256, installed by bootstrap.sh as root, and first on the jobs' `PATH`, so a job's plain
  `python3` is 3.12 too. setup-python installs a version it does not find with sudo, which no
  job account has, so a job that asks for another version fails; add that version to
  bootstrap.sh.
- **The network:** the application firewall on, with stealth mode. The runner makes only
  outbound connections, and no port is opened for it.

## One job at a time

A registration carries one role's labels, and the account a runner runs as is fixed before
GitHub gives it a job. One slot cannot serve both roles: a registration with both labels
could give a package job to the census account. So each role has its own slot, and the two
share a lock:

- The slot sets `ACTIONS_RUNNER_HOOK_JOB_STARTED` to `gf-mac-job-lock`. When a job starts,
  the hook waits for an exclusive `flock` on `/usr/local/lib/gf-runner/job.lock`, then leaves a
  holder process that keeps it for the rest of the job.
- The lock file is root-owned and read-only: `flock` needs only a read descriptor, so the two
  accounts share no writable file.
- The lock goes when the holder dies: the runner kills the job's processes at the job's end,
  and the slot then kills every process of the account.
- While a job of one role runs, the other role's runner can take a job, and that job waits
  in its hook. **The wait counts against the job's `timeout-minutes`**: a routed package job
  that can queue behind a census needs a timeout that covers the census.
- `census.sh` takes the same lock.

## Hardening

`bootstrap.sh --check` reports what would let a job account read another account's files, and
`--harden` fixes it:

| Finding | Why it matters | `--harden` |
|---|---|---|
| a volume with ownership disabled (`diskutil info`: "Owners: Disabled", mount flag `noowners`) | every account sees every file on it as its own | `diskutil enableOwnership`, then `chmod 700` on the volume's root directory (given to `--owner`, default the user running sudo, if it is not theirs) |
| a home under `/Users` readable by group or others | every local account is in `staff`, so a 750 home is readable by the job accounts | `chmod 700` |
| the application firewall, or its stealth mode, off | | on |

Before it changes anything, `--harden` lists each volume's top-level entries and the homes it
will close, and asks (`--yes` skips the question). Files written while a volume's ownership
was off can belong to `_unknown` (uid 99) once it is on: `--harden` lists the first of them
and changes no file's owner. The install enables no slot while `--check` finds anything.

## A new machine

1. macOS 15 or later on an arm64 Mac, FileVault on. As an administrator:
   - the Command Line Tools (`xcode-select --install`), or Xcode, with the macOS 15 SDK
     (`MacOSX15*.sdk`), which the census reads (`tools/macos_api/PIN.json` in STXlib);
   - for the census: Homebrew and `brew install llvm@23`, and Rosetta 2
     (`softwareupdate --install-rosetta`), which runs the x86_64 facts programs.
2. Clone template_harness and run `sudo bash runner/mac/bootstrap.sh --check`, then
   `--harden` if it reports anything.
3. Run `sudo bash runner/mac/bootstrap.sh`. It creates the accounts, the directories, the
   runner, the tool cache, the daemons and the firewall settings, and stops before the slots.
4. Supply the two secrets, then run the bootstrap again to enable the slots:
   - `/Library/Application Support/gf-runner/app.env`, from `app.env.example` (root:wheel, 0600);
   - `/Library/Application Support/gf-runner/app.pem`, a private key of the GitHub App
     (root:wheel, 0400). Generate a new key on the App's page for each machine, and delete the
     old one there, rather than copying one between machines.

   The GitHub side (the App, the two runner groups and the routing variables) is in
   GUI.Forms' `docs/build-on/set-up-a-mac-appliance.md`.

## A census by hand

```sh
sudo bash runner/mac/census.sh --out ~/census [--stxlib URL|DIR] [--ref REF] [--log FILE]
```

It stops the census slot (dropping its idle registration; it refuses while a census job
runs), takes the job lock, and runs the census as `gfcensus` in a private work folder: it
clones STXlib at REF (default `main`), fetches the sources its `tools/macos_api/sources.json`
pins with STXlib's `tools/macos_api/fetch_sources.py` (bare repositories fetched by commit,
LLVM's checked archive, and the `STXMAC_SOURCE_<NAME>` overrides that point the scan at them),
then runs `test_tools.py`, `scan.py`, `generate.py`, `generate.py --check` and `facts_check.sh
native` for arm64 and x86_64. It copies out only `roots.txt`, `src/hosted/macos/api/` (as
`api/`) and the two native facts files, deletes the work folder, and starts the slot again.

The log shows the steps and the tools' own status lines. `--log FILE` keeps the full log,
which can quote SDK headers, on this Mac. To commit the result, copy `roots.txt` to
`tools/macos_api/` and `api/` over `src/hosted/macos/api/` in an STXlib checkout at the same
commit. STXlib's `.github/workflows/macos-census.yml` does the whole round, the Linux host's
cross-built facts programs included, and opens the pull request.

## Keeping it current

- GitHub refuses runners that are too old. Bump `RUNNER_VERSION` and `RUNNER_SHA256` in
  `bootstrap.sh` from the actions/runner release page (the `osx-arm64` line), run it, and
  restart the slots when idle: `sudo launchctl kickstart -k system/gf-mac-runner.package`
  (and `.census`).
- macOS and Command Line Tools updates: install them when no job runs. An update that
  replaces the macOS 15 SDK changes what the census reads; STXlib's generation record
  (`src/hosted/macos/api/GENERATION.json`) names the SDK each census used.
- The slots' logs: `/var/log/gf-mac-runner-package.log` and `/var/log/gf-mac-runner-census.log`.

## Files

| File | Role |
|---|---|
| `bootstrap.sh` | install, `--check`, `--harden` |
| `gf-mac-runner-slot` | one slot's loop: mint, run one job as the role's account, wipe |
| `gf-mac-job-lock` | the job-started hook: one job at a time |
| `gf-mac-runner.plist` | the launchd daemon, installed once per role |
| `app.env.example` | the App's identity and each role's labels and runner group |
| `census.sh` | a census by hand |
