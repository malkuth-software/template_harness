# Linux build host (the NUC role)

Everything a GUI.Forms Linux build host needs, apart from the two secrets
below, so a replacement machine is one script away. The machine itself holds
only caches and images, which are rebuilt from here.

## What it runs

- **Runner slots:** `gf-runner@N` user units of the CI user `gfci`. Each slot runs `gf-runner-slot`, which mints a just-in-time registration through a GitHub App, runs exactly one job in a fresh rootless podman container from `gf-ci-runner-cache:24.04`, and repeats. A container that fails to start deletes its registration.
- **Job images** (`image/`):
  - `gf-ci:24.04` is ubuntu:24.04 with the packages and the pinned LLVM (`harness/linux_llvm.py`) that GitHub's `ubuntu-24.04` jobs use.
  - `gf-ci-runner` adds actions/runner, pinned by SHA-256.
  - `gf-ci-runner-cache` renames the runner's `ACTIONS_RESULTS_URL` literal (`patch_runner.py`) and points it at the local cache server.
- **Local Actions cache:** `../gf_cache_server.py` (see `../README.md`) serves `actions/cache` from `/srv/gf-cache`, a 16 GB tmpfs. The tmpfs is restored from and saved to `/var/lib/gf-cache` at boot, every 10 minutes and at shutdown. ccache lives there too. Port 8790 is reachable only from the host and its containers (`etc/nftables.d-gf-cache.nft`).
- **Host settings:** `vm.mmap_rnd_bits=28` for ThreadSanitizer, and Weston (`etc/weston.ini`, the touch bench's minimal shell).

## A new machine

1. Install Ubuntu 26.04 server minimal and give your user sudo and SSH key login.
2. Clone template_harness on it and run `sh runner/nuc/bootstrap.sh`.
3. Supply the two secrets, then run the script again to enable the slots:
   - `/etc/gf-runner/app.env`, from `app.env.example`. The App id, installation id and runner group id are on the organization's settings pages.
   - `/etc/gf-runner/app.pem`, the GitHub App's private key (owner gfci, mode 0400). Generate a new key on the App's settings page, and delete the old one there, rather than copying it between machines.
4. Copy `etc/weston.ini` to the desktop user's `~/.config/weston.ini` if the machine also drives a panel.

## Keeping it current

- GitHub refuses runners that are too old. Bump `RUNNER_VERSION` and `RUNNER_SHA256` in `image/Containerfile.runner` from the actions/runner release page, then rebuild the images.
- New jobs pick up a rebuilt image at once, since every job starts a fresh container from the tag.
