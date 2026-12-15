# FreeBSD test hosts (the Raspberry Pi 4 and the amd64 VM)

GUI.Forms and STXlib test FreeBSD on two test hosts that run what the NUC
gives them and build nothing (owner, 2026-12-15: FreeBSD as a target, the
Pi 4 the first BSD host):

| Host | What | Job | Reached as |
|---|---|---|---|
| Raspberry Pi 4 | STXlib's appliance, test-host build, on the SD card | `freebsd-arm64-test` | `stx-pi4` (the LAN address the router gives `stx-testhost`) |
| amd64 VM | the same build for x86-64, under KVM on the NUC (`amd64-vm.sh`) | `freebsd-x86_64` | `stx-amd64-vm` (`host.containers.internal:2222`) |

Both are STXlib's own FreeBSD core (STXlib `appliance/`, C2): read-only A/B
root slots, the supervisor, key-only SSH as root, DHCP, a hardware watchdog
on the Pi, guarded network changes and `stxctl` for configuration (STXlib
`appliance/C2_DESIGN.md`, "Remote operation" and "Test host"). No GitHub
runner runs on either, and neither has an X server: a FreeBSD build without
X11 in its sysroot configures no X11 host and none of the tests that need
one, and `run_list.py --exclude-label` leaves out any other labelled set.

## A job

The NUC job compiles in its container with the FreeBSD toolchain files
(`harness/cmake/llvm-freebsd-arm64.cmake`, `llvm-freebsd-x64.cmake`) and the
sysroots the toolchain volume holds (`harness/freebsd_sysroot.py`, step
`freebsd` of `../nuc/toolchain-volume.sh`), then:

    python3 runner/freebsd-pi/run_list.py --build build --job job
    bash runner/freebsd-pi/run-job.sh --host stx-pi4 --job job --out out --jobs 4 --budget 1500

`run_list.py` writes `job/run.tsv` (the format STXlib's
`runtime/testhost/run_list.h` reads) and copies each test's program; every
timeout is capped at 60 s (no test over a minute). `run-job.sh` copies the job
to `/data/stxtest/<name>` over ssh, runs `stxtest`, fetches
`out/results/results.tsv` and the logs, and removes the job's folder; it
prints each failed test's log tail.

## The job's ssh

`../nuc/gf-runner-slot` mounts `/etc/gf-runner/testhost` (when it exists) at
`/etc/gf-testhost` in every job, a per-job copy the runner can read:

    /etc/gf-runner/testhost/id_ed25519     the NUC's test-host key (private; made on the NUC, never copied off it)
    /etc/gf-runner/testhost/known_hosts    both hosts' host keys
    /etc/gf-runner/testhost/config         the aliases below

    Host stx-pi4
        HostName <the Pi's address>
        User root
        IdentityFile /etc/gf-testhost/id_ed25519
        UserKnownHostsFile /etc/gf-testhost/known_hosts
        StrictHostKeyChecking yes
    Host stx-amd64-vm
        HostName host.containers.internal
        Port 2222
        User root
        IdentityFile /etc/gf-testhost/id_ed25519
        UserKnownHostsFile /etc/gf-testhost/known_hosts
        StrictHostKeyChecking yes

Make the key on the NUC as gfci: `ssh-keygen -t ed25519 -N '' -C nuc-testhost
-f /etc/gf-runner/testhost/id_ed25519`. Its `.pub` goes on the Pi's card
(`make-card.sh --nuc-key`) and into the amd64 image (`STXLIB_AUTHORIZED_KEYS`
when the M4 builds it). The fork-PR refusal (`../nuc/live/job-started.sh`)
keeps other repositories' code off the hosts.

## The card

On the owner's Mac, with the image and its checksum copied from the M4:

    scp m4mini:/Volumes/Storage/stxlib_workers/appliance/pi4/stxlib-pi4-testhost.img{,.sha256} .
    bash runner/freebsd-pi/make-card.sh --image stxlib-pi4-testhost.img \
        --nuc-key nuc-testhost.pub --owner-key ~/.ssh/id_ed25519.pub

It checks the image, lists only external removable whole disks, writes after
the identifier is typed back, and writes `stx/ssh/authorized_keys` on the
card's `STXUSER` partition. `--keys-only` rewrites the keys of a written card.

## First boot

The Pi asks DHCP for an address as `stx-testhost` (dhclient sends the host
name), makes its host key on `/data` and prints its fingerprint on the
console and HDMI, grows the data partition to the card, and starts sshd. Find
it in the router's leases by that name, or on the HDMI screen
(`ifconfig -a inet` after about 6 s). From the NUC:

    ssh-keyscan -t ed25519 <address> >> /etc/gf-runner/testhost/known_hosts
    ssh -F /etc/gf-runner/testhost/config stx-pi4 'uname -a; stxctl status; stxdiag devices'

## The amd64 VM

    bash runner/freebsd-pi/amd64-vm.sh start /srv/gf-freebsd/stxlib-amd64-testhost.img
    ssh-keyscan -p 2222 -t ed25519 127.0.0.1 | sed 's/^\[127.0.0.1\]:2222/[host.containers.internal]:2222/' \
        >> /etc/gf-runner/testhost/known_hosts

Every start runs on a fresh overlay of the image, so the host key is made
again: refresh the known_hosts line after each start.
