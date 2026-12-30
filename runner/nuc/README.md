# Linux build host (the NUC role)

Everything a GUI.Forms Linux build host needs, apart from the two secrets
below, so a replacement machine is one script away. The machine itself holds
only caches and images, which are rebuilt from here.

## What it runs

- **Runner slots:** `gf-runner@N` user units of the CI user `gfci`. Each slot runs `gf-runner-slot`: it mints a just-in-time registration through a GitHub App, runs exactly one job in a fresh rootless podman container from `gf-ci-runner-cache:24.04`, and repeats. A container that fails to start deletes its registration. A job that fails and holds (see "Live jobs") keeps its container, and the slot starts the next runner beside it. Each slot pins its containers (`--cpuset-cpus`) to an equal share of whole physical cores, derived from the slot count (`bootstrap.sh --slots`, kept in `/etc/gf-runner/slots`) and `lscpu`'s core topology; on the NUC, slot 1 takes CPUs 0,1,4,5 and slot 2 takes 2,3,6,7. Rootless pinning needs the cpuset controller in gfci's user manager: bootstrap.sh installs `etc/user-service-delegate.conf` as a `user@.service` drop-in (`Delegate=cpu cpuset io memory pids`) and checks the controller is there.
- **The small slot:** `gf-runner@small`, enabled when `app.env` sets `LABELS_SMALL`, takes the short jobs (gates, change detection, lookups, receipts, prunes, publication) under labels of its own, so they never queue behind a long compile. It runs on the cores the equal split leaves over, else on the last core, which it shares with the last numbered slot at CPU shares of 128 against their default 1024. Its memory is `SMALL_MEMORY` (default 4g); a numbered slot's job has 24 GB.
- **Containers** run without user-namespace remapping (no `--userns=keep-id`, which copies every image layer per mapping). The writable mounts belong to the container's runner, uid 1001 inside and a subuid outside, through `podman unshare chown`:
  - `/home/runner/actions-runner/_work`: a per-job directory under `/var/lib/gf-work`, on disk (not in the RAM image store, and not charged to the container's memory limit), removed when the container ends;
  - `/gf-cache/ccache`: the shared compiler cache, `/srv/gf-cache/ccache`;
  - `/opt/gf-toolchain`: the toolchain volume, read-only, `/srv/gf-toolchain/current`;
  - `/opt/hostedtoolcache`: setup-python's tool cache, `/srv/gf-toolcache`.
- **Images in RAM:** gfci's podman store (`etc/storage.conf`) is the tmpfs `/srv/gf-images`. `gf-images` keeps the three images on disk as one compressed archive, `/var/lib/gf-images/images.tar.zst`. The gfci user unit `gf-image-load` loads it at boot, and every rebuild rewrites it.
- **Local Actions cache and live-job registry:** `../gf_cache_server.py` (see `../README.md`) serves `actions/cache` from `/srv/gf-cache`, a 16 GB tmpfs. The same server keeps the job registry at `/jobs` (`../gf_jobs.py`). The tmpfs is restored from and saved to `/var/lib/gf-cache` at boot, every 10 minutes and at shutdown, inside gfci's user namespace so the jobs' files keep their owner. Port 8790 is reachable only from the host and its containers (`etc/nftables.d-gf-cache.nft`).
- **Host settings:** `vm.mmap_rnd_bits=28` for ThreadSanitizer, and Weston (`etc/weston.ini`, the touch bench's minimal shell).

## The job image

`image/` builds three tags, each on the one before:

- `gf-ci:24.04` (`Containerfile`, built with `--squash-all`): ubuntu:24.04 (glibc 2.39, as GitHub's runners) with only what the NUC-routed jobs run, about 675 MB. It has no toolchain: `/usr/lib/llvm-23`, the `-23` programs, GCC 13's runtime pieces and LLVM's shared libc++ are links into the toolchain volume. dpkg and apt keep out documentation, locales and recommends (`dpkg-slim.cfg`, `apt-slim.conf`); `make-stubs.sh` stubs the libraries only Weston's remote-desktop and screen-sharing back ends link. The image keeps the Mesa, DRM, libinput and udev client libraries a panel elsewhere needs. CMake 3.31 is Kitware's release, packaged as the Debian package `cmake`, so a job's `apt-get install cmake` finds it installed.
- `gf-ci-runner:24.04` (`Containerfile.runner`): plus actions/runner, pinned by SHA-256, trimmed. The runner's own Node 24 is `node`.
- `gf-ci-runner-cache:24.04` (`Containerfile.runner-cache`): plus the cache hook (`patch_runner.py` renames the runner's `ACTIONS_RESULTS_URL` literal and the image points it at the local server), the shared ccache (`CCACHE_REMOTE_STORAGE=file:/gf-cache/ccache`, `CCACHE_BASEDIR` the work folder) and the live-job agent (`live/`).

`gf-images rebuild DIR` builds all three from a directory holding `image/` and `live/`, then saves the archive and prunes dangling images.

## FreeBSD test hosts

The `freebsd-arm64-test` and `freebsd-x86_64` jobs cross-compile here and run
the tests on the FreeBSD test hosts over ssh: the Raspberry Pi 4 and the amd64
VM `../freebsd-pi/amd64-vm.sh` boots under KVM. `../freebsd-pi/README.md`
describes the hosts, the job's ssh (`/etc/gf-runner/testhost`, mounted in
every job at `/etc/gf-testhost`) and the card.

## The toolchain volume

`toolchain-volume.sh DEST TEMPLATE_HARNESS GUI_FORMS` populates a volume inside a throw-away Ubuntu 24.04 builder container, at the path jobs mount it at: the pinned LLVM (`harness/linux_llvm.py`, trimmed), GCC 13's runtime pieces, binutils names, the arm64 glibc and the musl sysroots, the GUI.Forms Linux runtimes, the Windows own runtimes and the FreeBSD sysroots (step `freebsd`, from the files `FREEBSD_ARCHIVES` holds; `harness/freebsd_sysroot.py`). The volume is keyed by toolchain.lock (`/srv/gf-toolchain/<first 16 digits of its SHA-256>`, with `VOLUME.json` its manifest); a new lock is a new volume, and `current` names the one the slots mount. Re-run its `windows` step when gui_forms' own-runtime key moves.

## Live jobs

A failed NUC job can be inspected, fixed in place and resumed instead of
rerun (template_harness's design note; the owner's rulings: a failed job holds
for 20 minutes, in-place fixes may be published only for the small class).

### The parts

- **The agent** (`live/gf_live.py`, in the image):
  - `ninja`, `cmake` and `ctest` shims go first on PATH. Each top-level call is a phase (configure, compile, test). ninja gets `-k 0`, so every independent target is tried. The output passes through unchanged and is parsed into records: clang diagnostics (file, line, column, message, target), lld errors with their references, ninja's failed edges, CMake errors and CTest failures. A phase's end is the hilltop: one registry event with all of the phase's errors. Calls nested in a phase (CMake's try_compile, a build inside configure) and anything outside a NUC job pass straight through.
  - `BASH_ENV` (`live/bash-env.sh`) keeps a copy of each step's script, environment, directory and step id as the step starts.
  - `gf-report` lets a step report work no shim sees (`phase-begin NAME`, `error --file F --line N --message M`, `phase-end NAME --rc N`, `log`). The runner's job hooks call it to register and end the job.
  - `gf-hold`, the routing's failure-only last step, records the failed step, hard-links `RUNNER_TEMP` aside (the runner empties it at the job's end; it holds GITHUB_ENV and the jobs' own LLVM install) and asks the registry for a hold. It returns at once, so the GitHub job ends and its check reports the failure without waiting. The entrypoint (`live/entry`) then keeps the container after its runner exits, serving the hold until release, a hand-off, or 20 minutes after the last activity. The registry's `--max-held` (2) is the host limit: past it a failure does not hold.
- **The registry** (`/jobs` on port 8790): each job's repository, PR, head, workflow, job and matrix leg, its phases and their states, the accumulated errors and the first one, the log tail, the failed step, and the hold. Writes carry the job's own token (the slot gives each container HMAC(cache.secret, "job\n" + id)); host-side commands sign as admin.
- **`gf-job`** on the host (the operator reaches it through sudo as gfci):

  | | |
  |---|---|
  | `gf-job list [--table]` | every job, as JSON (one call reads the machine) |
  | `gf-job show ID` | one job in full |
  | `gf-job events [--since N] [--once] [--type hilltop,...]` | the event stream, a JSON object a line; `--once` prints what is buffered and exits |
  | `gf-job shell ID [-- CMD]` | a shell or a command in the held container, in the failed step's directory and environment |
  | `gf-job resume ID [--step] [-m MSG]` | commits the edits, one commit per file, and reruns the failed phases (`--step`: the whole failed step); ninja and ccache rebuild only what changed |
  | `gf-job adopt ID SHA` | takes a pushed commit into the held tree and reruns from the earliest phase it touches |
  | `gf-job publish ID` | the fixes on the PR head, one commit each, as a git bundle on stdout |
  | `gf-job release ID` | ends the hold |

### Watching

- A failure reaches this side as a `hilltop` event (all of a phase's errors) followed by a `hold` event. Stream them with `ssh linux_build gf-job events --type hilltop,hold`, or poll every 5 minutes with `ssh linux_build gf-job events --once --since N` (N is the last event id seen).
- The other events are `job-start`, `phase-begin`, `phase-ok`, `state` (holding, resuming, adopting), `result`, `published`, `adopt-queued`, `handoff`, `hold-refused`, `released` and `ended`.

### Fixing

1. **Small fixes in place** (SushiBuild's small class: a local slip in one file):
   - Edit through `gf-job shell ID -- <command>`.
   - Run `gf-job resume ID` until the phase is green.
   - Publish. The job's token ended with its runner, so the push comes from a machine with push rights:

     ```
     ssh linux_build gf-job publish ID > fix.bundle
     git fetch fix.bundle HEAD && git push origin FETCH_HEAD:<the PR branch>
     ```

     publish refuses anything outside the small class: more than 3 fixes, a fix touching more than one file or more than 40 lines, or one that adds, deletes or renames a file.
2. **Larger fixes:**
   - Write them locally from the registry's errors and push to the PR as usual.
   - The push starts a new run (the held job's run has already ended; its container outlives it). The new run's first step asks the registry for a held job of the same key (repository, PR, workflow, job, matrix leg). The registry has that job adopt the new head: it applies the change and reruns every step of the job up to and including the failed one (ninja and ccache keep the compile incremental; configure reruns only for CMake inputs and lock files).
   - If no work step comes after the failed step, the result is the whole job's. Work steps are every step except those that run only for a failure or a cancel, or under `always()` alone, so a gate under a matrix or outcome condition is a work step. In that case the new run reports it as its own check and builds nothing (green), or fails with the held job's errors (red, and the job keeps holding).
   - Otherwise, or if the change does not apply, the new run builds as usual on a warm ccache, and the held job is released.
   - `gf-job adopt ID SHA` does the same by hand.

### Routing

A long job names `vars.LINUX_X64_RUNNER` (the numbered slots' label); a short job names
`vars.LINUX_X64_SMALL_RUNNER` first, so it goes to the small slot and falls back to the
numbered slots, then to GitHub, as the variables are cleared. A label is chosen when the job
is queued: with the small slot down, its jobs wait for it until the variable is cleared.

```yaml
    runs-on: ${{ (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository) && (vars.LINUX_X64_SMALL_RUNNER || vars.LINUX_X64_RUNNER) || 'ubuntu-24.04' }}
```

Short means minutes on one core and a few GB. A job that compiles is long.


`route_live.py apply WORKFLOW...` edits every NUC-routed job, meaning every `runs-on` that names `vars.LINUX_X64_RUNNER`:

- It adds the hand-off as the first step:

  ```yaml
        - name: Live-job hand-off (NUC)
          id: gf-live
          if: runner.environment == 'self-hosted'
          env:
            GF_LIVE_MATRIX: ${{ toJSON(matrix) }}
          run: gf-live begin
  ```

- It gives every step an id (`gf-s<N>` where it had none) and adds `steps.gf-live.outputs.adopted != 'true' && (...)` to every step's condition.
- It adds the hold as the last step:

  ```yaml
        - name: Hold for a live fix (NUC)
          if: failure() && runner.environment == 'self-hosted' && steps.gf-live.outputs.adopted != 'true'
          env:
            GF_LIVE_STEPS: ${{ toJSON(steps) }}
            GF_LIVE_MATRIX: ${{ toJSON(matrix) }}
            GF_LIVE_ALL: <every step id, in order>
            GF_LIVE_ORDER: <the ids of the work steps: all but failure-, cancel- and bare always() steps>
          run: gf-hold
  ```

GitHub-hosted runs skip both steps. The edit is textual (comments and layout stay) and idempotent; `route_live.py apply --check` reports files that still need it. The workflows to change, on each repository's `claude/nuc-route` branch, are below (routed jobs in brackets, 84 in all; `route_live.py list` prints them):

| Repository | Workflows | Jobs |
|---|---|---:|
| games | applications.yml (3), native-core.yml (1), native-text.yml (2), readme.yml (1), runtime-assets.yml (3) | 10 |
| gui_forms | cache-proof.yml (1), code-integrity.yml (1), code-statistics.yml (1), exception-graph.yml (4), native-platform.yml (1), native.yml (11), state-machines.yml (2), web.yml (3) | 24 |
| gui_forms_devkit | cache-proof.yml (3), docs.yml (1), gui-forms-head.yml (1), lockstep.yml (3), pull-request.yml (1) | 9 |
| gui_forms_tests | fuzz-smoke.yml (1), layout-oracle.yml (1), tests.yml (6) | 8 |
| plan-paint | build.yml (3), web.yml (2) | 5 |
| pocket_reference | build.yml (1), ci.yml (1) | 2 |
| stx | codec-differential.yml (1), stx-packages.yml (2), stx-skia.yml (2), stx-stxc-passes.yml (1), stx-vorbis.yml (2) | 8 |
| stxlib | ci.yml (5) | 5 |
| template_harness | bootstrap.yml (3), docs.yml (1), example.yml (2), harness-house-style.yml (1), harness-native.yml (3), harness-state-machines.yml (2), plugins.yml (1) | 13 |

Limits:
- A job that is adopted runs none of its own steps, so its outputs are empty: a downstream job reading them sees what it sees for a skipped job.
- Steps in `shell: python` or other non-bash shells are not captured. Holding still lets them be inspected, but a rerun covers only their recorded phases.

### Tests

- `python3 -B -m unittest test_live` (here) and `python3 -B -m unittest test_gf_jobs` (in `..`), on the runner box. Set `GF_ROUTE_SAMPLES` to a directory of the routed workflows to check that every edit keeps the YAML equal apart from ids and conditions.
- `livetest/run.sh BASE_IMAGE_ARCHIVE TOOLCHAIN_VOLUME` runs the whole thing in a private podman store as any user, with a fake runner, a local git remote and the registry on port 8791. It covers the images, the hold, the hilltop, resume, publish, the hand-off, adoption, release and the mounts.

## A new machine

1. Install Ubuntu 26.04 server minimal and give your user sudo and SSH key login.
2. Clone template_harness on it and run `bash runner/nuc/bootstrap.sh` (`--gui-forms DIR` to build the toolchain volume's Windows runtimes from a checkout you have; otherwise it clones main).
3. Supply the two secrets, then run the script again to enable the slots:
   - `/etc/gf-runner/app.env`, from `app.env.example`. The App id, installation id and runner group id are on the organization's settings pages.
   - `/etc/gf-runner/app.pem`, the GitHub App's private key (owner gfci, mode 0400). Generate a new key on the App's settings page, and delete the old one there, rather than copying it between machines.
4. Copy `etc/weston.ini` to the desktop user's `~/.config/weston.ini` if the machine also drives a panel.

## Switching a live host over

From the keep-id host with the 5 GB image (before this change) to the slim image, the RAM store and live jobs:

1. Stop the slots once no job is running: `sudo systemctl --user -M gfci@ stop 'gf-runner@*'`, then remove any offline just-in-time runners that remain.
2. Run `bash runner/nuc/bootstrap.sh --operator <you>` from this branch's checkout. It brings up the RAM store and a fresh image store (gfci's old images stay on disk, unused), installs the new tools and units, builds and archives the slim images, populates the toolchain volume and starts the slots.
3. Check:
   - `sudo -iu gfci podman images` lists the three tags under `/srv/gf-images`;
   - `gf-job list` answers;
   - the first job's log shows `/opt/gf-toolchain` mounted and no keep-id.
4. Once a job has passed, reclaim the old store: `sudo -iu gfci podman unshare rm -rf ~/.local/share/containers/storage`.

## Local builds beside CI

The operator's own builds on this host (fold builds, test runs, probes) must never slow a CI job. CI's step timeouts are set for an idle machine: on 2026-12-14 a local build using all eight cores pushed three compile shards past their 18-minute step and an Emscripten job past 19 minutes. Two rules:

- **Start every local build at a low weight:** `systemd-run --user --scope -q -p CPUWeight=20 -p IOWeight=20 podman run ...`. Never pause or hold CI for local work.
- **The weight inside that scope counts only against the operator's other processes.** The CPU is shared first between `user-<uid>.slice` cgroups, and the operator's slice and gfci's slice both default to 100. So the operator's whole slice needs the low weight too: `sudo systemctl set-property user-<operator uid>.slice CPUWeight=20 IOWeight=20`. That property persists, and once it's set an idle machine still gives local builds every core.

## Keeping it current

- GitHub refuses runners that are too old. Bump `RUNNER_VERSION` and `RUNNER_SHA256` in `image/Containerfile.runner` from the actions/runner release page. Then rebuild: as gfci, copy `image/` and `live/` to `~/image` and run `gf-images rebuild ~/image`; bootstrap.sh does the same.
- Rebuild weekly for security updates, as GitHub does its images. The image keeps no apt lists, so it does not go stale between rebuilds.
- New jobs pick up a rebuilt image at once, since every job starts a fresh container from the tag.
