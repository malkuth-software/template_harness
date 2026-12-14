# The arm64 test host (a Raspberry Pi 4)

GUI.Forms' linux-arm64 tests run here; nothing is compiled here. The Linux
build host (`../nuc`) cross-compiles linux-arm64, packs what the tests run and
keeps the pack in its pack store; this host fetches the pack over the LAN
(one 1 GbE hop, under 1 ms) and runs it. The Pi has no fan and no SSD, so it
never compiles and it boots from the SD card alone.

| | Build host (NUC) | Test host (Pi 4) |
|---|---|---|
| Jobs | `native-linux-arm64-cross` (native.yml) | `native-linux-arm64-test` |
| Does | cross-compiles aarch64-linux-gnu against its arm64 sysroot, installs and checks the SDK, builds the examples, packs the test cache and the run pack | fetches the run pack, runs it under Xvfb, and again under Weston when a display is connected; writes the tree receipt |
| Isolation | a fresh container per job | a fresh transient systemd unit per job, as the CI user, in a tmpfs |
| Labels | `vars.LINUX_X64_RUNNER` | `vars.LINUX_ARM64_TEST_RUNNER` |

## How the SD card is spared

- **Job state in RAM:** the runner's `_work` and `_diag` are links into `/srv/gf-test`, a tmpfs of 45% of the RAM, emptied after every job. HOME, TMPDIR and the tool cache are there too.
- **Swap:** zram only, half the RAM. Nothing swaps to the card.
- **The journal:** volatile (`Storage=volatile`, 64 MB).
- **Root file system:** `noatime`.
- **No containers and no image builds.** A job runs as `gfci` in a transient `systemd-run --user` unit with a memory limit (the RAM less 768 MB), so every process of the job ends with it. The host has the test runtime the build host's job image has (the toolkit's shared libraries, Xvfb, Weston with Xwayland, the accessibility bus, ctest) and no compiler.
- **Per job,** nothing reaches the card: the job's only lasting output is what it uploads (its receipt).

## What jobs it takes

- Test jobs only, routed by the test host's label. The workflows send it no compile job.
- Our own branches only. A fork's pull request goes to GitHub's runners (the routing), and the job-started hook (`../nuc/live/job-started.sh`) fails any pull request whose head is another repository's before a step runs.

## The owner's steps

1. **Insert the card** in the hub's SD reader next to the laptop.
2. **Write it** on the Mac, from a template_harness checkout:

   ```
   bash runner/rpi/make-card.sh --user <account> --key <the laptop's public key, a .pub file>
   ```

   It downloads Ubuntu Server 24.04 LTS for the Raspberry Pi and checks it against the release's SHA256SUMS (signed by Ubuntu's CD image key, checked when gpg is installed). It lists the external disks and refuses any that is internal or not removable media. It asks for the card's identifier to be typed back, then writes it. On the boot partition it puts cloud-init's user-data (the account with the key, no password login, hostname `rpi-build`, the first-boot packages) and network-config (wired DHCP), and turns on the kernel's memory controller. The card is ejected at the end.
3. **Boot:** the card in the Pi, Ethernet, then power. The first boot installs packages and reboots once if the kernel was upgraded: allow 10 minutes.
4. **ssh in:** `ssh <account>@rpi-build.local`.
5. **Copy template_harness over and bootstrap,** from the Mac:

   ```
   git -C <template_harness checkout> archive --prefix=template_harness/ HEAD | ssh <account>@rpi-build.local tar -x
   ssh <account>@rpi-build.local bash template_harness/runner/rpi/bootstrap.sh --nuc <the build host's LAN address>
   ```

   If it reports the memory controller off, `sudo reboot` the Pi and run it again.
6. **Supply the secrets,** then run bootstrap.sh again to start the slot:
   - `/etc/gf-runner/app.env` from `app.env.example`;
   - `/etc/gf-runner/app.pem`, a new private key of the GitHub App (owner gfci, mode 0400). Generate it on the App's settings page rather than copying the build host's.
7. **On the build host,** let this host read packs: `bash runner/nuc/bootstrap.sh --pack-readers <this host's address>`.
8. **Turn the route on:** set the org variable `LINUX_ARM64_TEST_RUNNER` to the test host's label (`gf-arm64-test`). Clearing it puts linux-arm64 back on GitHub's `ubuntu-24.04-arm`.

## Files

| | |
|---|---|
| `make-card.sh` | the card, on the Mac |
| `bootstrap.sh` | the host, over ssh: packages, the card's protections, gfci, the tmpfs, the runner at `/home/runner/actions-runner` (the build host's path, so a pack's absolute paths hold), the slot |
| `gf-test-slot` | the runner slot: mint (`../gf-jit.sh`), one job in a transient unit, empty the tmpfs |
| `gf-weston-run` | a command in a headless Weston session with Xwayland of its own |
| `systemd/gf-test-runner.service` | the slot, a gfci user unit |
| `app.env.example` | the App's identity and the labels |

## Keeping it current

- The runner's version is the build host's (`../nuc/image/Containerfile.runner`, `RUNNER_VERSION`). Run bootstrap.sh again after a bump: it installs the new release, checked against `--runner-sha256` or, without it, the digest GitHub's release lists (it prints it, to pin).
- `sudo apt-get upgrade` keeps the test runtime current. It should match the build host's job image, Ubuntu 24.04.
