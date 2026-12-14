#!/bin/bash
# Bootstrap the Raspberry Pi 4 test host (linux-arm64 tests only) from this
# directory, over ssh after the first boot of a card make-card.sh wrote:
#
#   bash runner/rpi/bootstrap.sh --nuc ADDRESS [--operator USER] [--runner-sha256 HEX]
#
# The Pi compiles nothing and builds no image. The build host (runner/nuc)
# cross-compiles linux-arm64 and puts each run's test pack in its pack store;
# this host's one runner slot takes test jobs only, fetches the pack from
# ADDRESS (the build host on the LAN, port 8791, read-only) and runs it.
#
# The SD card is the OS alone, and is spared:
#   - job directories and the runner's logs in a tmpfs (/srv/gf-test, 45% of
#     the RAM), emptied after every job; swap is zram (half the RAM), never
#     the card;
#   - the journal in RAM (Storage=volatile);
#   - / mounted noatime;
#   - no container store and no image builds: each job runs on the host, as
#     the CI user gfci (no sudo), in a transient systemd unit of its own with
#     a memory limit, so nothing of a job outlives it; nothing is written per
#     job but what the job uploads (its receipt).
#
# It installs the runner (actions/runner for linux-arm64, the version the
# build host's image pins, image/Containerfile.runner) at the path the build
# host's jobs use, /home/runner/actions-runner, so a pack's absolute paths
# hold. Its checksum is --runner-sha256 when given, else the digest GitHub's
# release lists for the asset (printed, to pin). The slot starts only when
# /etc/gf-runner/app.env and app.pem exist (README.md, step 6). Running it
# again is safe.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
harness=$(cd "$here/../.." && pwd)
nuc=""
operator=${SUDO_USER:-$(id -un)}
runner_sha256=""
while [ $# -gt 0 ]; do
  case "$1" in
    --nuc) nuc=$2; shift 2 ;;
    --operator) operator=$2; shift 2 ;;
    --runner-sha256) runner_sha256=$2; shift 2 ;;
    *) echo "bootstrap: unknown argument $1" >&2; exit 2 ;;
  esac
done

say() { printf '== %s\n' "$*"; }
die() { printf 'bootstrap: %s\n' "$*" >&2; exit 1; }
[ -n "$nuc" ] || die "--nuc ADDRESS is required: the build host's LAN address (its pack store, port 8791)"
printf '%s' "$nuc" | grep -Eq '^[A-Za-z0-9.-]+$' || die "--nuc: a host name or IPv4 address"

say "the machine"
[ "$(uname -m)" = aarch64 ] || die "this is the arm64 test host's bootstrap; uname -m says $(uname -m)"
model=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)
case "$model" in
  *"Raspberry Pi 4"*) echo "$model" ;;
  *) echo "warning: '$model' is not a Raspberry Pi 4; going on" ;;
esac
. /etc/os-release
[ "${VERSION_ID:-}" = 24.04 ] || echo "warning: Ubuntu ${VERSION_ID:-?}, not 24.04 (the build host's glibc 2.39); going on"
ram_mib=$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)
echo "$(nproc) cores, $ram_mib MiB RAM"

say "the kernel's memory controller"
if ! grep -qw memory /sys/fs/cgroup/cgroup.controllers; then
  cmdline=/boot/firmware/cmdline.txt
  grep -q 'cgroup_enable=memory' "$cmdline" || sudo sed -i '1 s/$/ cgroup_enable=memory cgroup_memory=1/' "$cmdline"
  die "the memory controller is off until the next boot: run 'sudo reboot', then this script again"
fi
echo on

say "packages: the test runtime (no compiler, no container engine)"
# What the build host's job image gives a test at run time, for arm64: the
# toolkit's shared libraries, the displays (Xvfb, Weston with Xwayland), the
# accessibility bus, ctest, and the runner's own needs (.NET: ICU, Kerberos,
# LTTng).
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  ca-certificates curl git jq openssl zstd python3 python-is-python3 cmake systemd-zram-generator \
  libx11-6 libx11-xcb1 libxcb1 libxcb-present0 libxcb-randr0 libxcb-xinput0 libxcb-xfixes0 libxext6 \
  libxrandr2 libxi6 libxcursor1 libxfixes3 libxrender1 libxkbcommon0 libxkbcommon-x11-0 \
  libwayland-client0 libwayland-cursor0 libwayland-egl1 libatk1.0-0t64 libatk-bridge2.0-0t64 \
  libglib2.0-0t64 libfontconfig1 libfreetype6 libogg0 libvorbis0a libvorbisfile3 libatomic1 \
  xvfb xauth weston xwayland dbus dbus-x11 at-spi2-core python3-gi gir1.2-atspi-2.0 \
  libgl1-mesa-dri libegl-mesa0 libgbm1 libinput10 \
  libicu74 libkrb5-3 zlib1g liblttng-ust1t64 >/dev/null
if ! modinfo zram >/dev/null 2>&1; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "linux-modules-extra-$(uname -r)" >/dev/null ||
    echo "warning: no zram module for $(uname -r); there is no swap"
fi

say "sparing the card: noatime, a volatile journal, zram swap"
if ! findmnt -no OPTIONS / | tr ',' '\n' | grep -qx noatime; then
  sudo sed -i -E '/^[^#][^[:space:]]*[[:space:]]+\/[[:space:]]/ s/^([^[:space:]]+[[:space:]]+\/[[:space:]]+[^[:space:]]+[[:space:]]+)([^[:space:]]+)/\1\2,noatime/' /etc/fstab
  sudo mount -o remount,noatime /
fi
findmnt -no OPTIONS /
sudo install -d /etc/systemd/journald.conf.d
printf '%s\n' '# The arm64 test host (runner/rpi/bootstrap.sh): the journal stays in RAM.' \
  '[Journal]' 'Storage=volatile' 'RuntimeMaxUse=64M' |
  sudo tee /etc/systemd/journald.conf.d/60-gf.conf >/dev/null
sudo systemctl restart systemd-journald
sudo rm -rf /var/log/journal
printf '%s\n' '# The arm64 test host (runner/rpi/bootstrap.sh): swap in RAM only, never the SD card.' \
  '[zram0]' 'zram-size = ram / 2' 'compression-algorithm = zstd' 'swap-priority = 100' |
  sudo tee /etc/systemd/zram-generator.conf >/dev/null
printf '%s\n' '# The arm64 test host: zram is the only swap.' 'vm.swappiness = 100' 'vm.page-cluster = 0' |
  sudo tee /etc/sysctl.d/61-gf-swap.conf >/dev/null
sudo sysctl -q -p /etc/sysctl.d/61-gf-swap.conf
sudo systemctl daemon-reload
sudo systemctl restart systemd-zram-setup@zram0.service 2>/dev/null || echo "warning: zram did not start"
swapon --show

say "CI user gfci and the job tmpfs"
id gfci >/dev/null 2>&1 || sudo useradd -m -s /bin/bash gfci
sudo loginctl enable-linger gfci
uid=$(id -u gfci)
gid=$(id -g gfci)
until [ -d "/run/user/$uid" ]; do sleep 1; done
tmpfs_mib=$((ram_mib * 45 / 100))
sudo install -d -m 0750 /srv/gf-test
line="tmpfs /srv/gf-test tmpfs size=${tmpfs_mib}m,mode=0750,uid=$uid,gid=$gid,noatime,nosuid,nodev 0 0"
if ! grep -q '^tmpfs /srv/gf-test ' /etc/fstab; then
  echo "$line" | sudo tee -a /etc/fstab >/dev/null
else
  sudo sed -i "s|^tmpfs /srv/gf-test .*|$line|" /etc/fstab
fi
sudo systemctl daemon-reload
findmnt -n /srv/gf-test >/dev/null && sudo mount -o remount /srv/gf-test || sudo mount /srv/gf-test
df -h /srv/gf-test | tail -n 1

say "the runner, at the build host's path"
version=$(sed -n 's/^ARG RUNNER_VERSION=//p' "$harness/runner/nuc/image/Containerfile.runner")
[ -n "$version" ] || die "no RUNNER_VERSION in runner/nuc/image/Containerfile.runner"
root=/home/runner/actions-runner
if [ "$(cat "$root/.gf-version" 2>/dev/null || true)" != "$version" ]; then
  asset=actions-runner-linux-arm64-$version.tar.gz
  if [ -z "$runner_sha256" ]; then
    runner_sha256=$(curl -fsSL "https://api.github.com/repos/actions/runner/releases/tags/v$version" |
      jq -r --arg a "$asset" '.assets[] | select(.name == $a) | .digest // empty' | sed 's/^sha256://')
    [ -n "$runner_sha256" ] || die "GitHub's release lists no digest for $asset: pass --runner-sha256"
    echo "$asset: GitHub's release gives sha256 $runner_sha256 (pin it with --runner-sha256)"
  fi
  download=$(mktemp -d)
  curl -fsSL -o "$download/r.tgz" "https://github.com/actions/runner/releases/download/v$version/$asset"
  echo "$runner_sha256  $download/r.tgz" | sha256sum -c - >/dev/null || die "$asset does not match sha256 $runner_sha256"
  sudo rm -rf "$root"
  sudo install -d -m 0755 "$root"
  # As the build host's image: no Alpine Node, no Node headers or package managers.
  sudo tar -xzf "$download/r.tgz" -C "$root" --exclude='./externals/node24_alpine' \
    --exclude='./externals/node24/include' --exclude='./externals/node24/lib/node_modules' \
    --exclude='./externals/node24/bin/npm' --exclude='./externals/node24/bin/npx' \
    --exclude='./externals/node24/bin/corepack' --exclude='./externals/node24/share'
  rm -rf "$download"
  echo "$version" | sudo tee "$root/.gf-version" >/dev/null
fi
# The runner's writable places are links into the tmpfs; the rest is read-only to gfci.
for name in _work _diag; do
  sudo rm -rf "${root:?}/$name"
  sudo ln -sfn "/srv/gf-test/${name#_}" "$root/$name"
done
sudo chown -R root:root "$root"
sudo chmod -R go-w "$root"

say "tools and hooks"
sudo install -D -m 0644 "$harness/runner/gf-jit.sh" /usr/local/lib/gf-runner/gf-jit.sh
sudo install -D -m 0755 "$harness/runner/nuc/live/job-started.sh" /usr/local/lib/gf-runner/job-started.sh
sudo install -m 0755 "$harness/runner/gf-pack" /usr/local/bin/gf-pack
for tool in gf-test-slot gf-weston-run; do
  sudo install -m 0755 "$here/$tool" "/usr/local/bin/$tool"
done

say "the slot's share and the build host"
memory_mib=$((ram_mib - 768))
sudo install -d -o gfci -g gfci -m 0750 /etc/gf-runner
printf '%s\n' '# The arm64 test host'"'"'s slot (gf-test-slot); written by runner/rpi/bootstrap.sh.' \
  '# Restart the slot after a change: sudo systemctl --user -M gfci@ restart gf-test-runner' \
  "GF_PACKS_URL=http://$nuc:8791/packs" "GF_SLOT_MEMORY=${memory_mib}M" 'GF_SLOT_TASKS=4096' |
  sudo tee /etc/gf-runner/slot.env >/dev/null
sudo chmod 0644 /etc/gf-runner/slot.env
grep -v '^#' /etc/gf-runner/slot.env
curl -fsS -m 5 -o /dev/null "http://$nuc:8791/packs" && echo "the build host's pack store answers" ||
  echo "warning: http://$nuc:8791/packs does not answer: run the build host's bootstrap with --pack-readers <this host's address>"

say "local work at a low weight (--operator $operator)"
sudo systemctl set-property "user-$(id -u "$operator").slice" CPUWeight=20 IOWeight=20

say "the runner slot"
sudo install -d -o gfci -g gfci /home/gfci/.config/systemd/user
sudo install -o gfci -g gfci -m 0644 "$here/systemd/gf-test-runner.service" /home/gfci/.config/systemd/user/
sudo systemctl --user -M gfci@ daemon-reload
if sudo test -f /etc/gf-runner/app.env && sudo test -f /etc/gf-runner/app.pem; then
  sudo systemctl --user -M gfci@ enable --now gf-test-runner.service
  say "the slot is enabled"
else
  say "slot NOT enabled: put app.env and app.pem in /etc/gf-runner (README.md, step 6), then run this again"
fi
