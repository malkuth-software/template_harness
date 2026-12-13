#!/bin/bash
# Bootstrap a GUI.Forms Linux build host (the "NUC" role) from this directory.
#
# On a fresh Ubuntu 26.04 server, as a user with sudo, from a clone of
# template_harness:
#
#   sh runner/nuc/bootstrap.sh [--slots N]
#
# It installs the host packages, creates the CI user `gfci`, and installs:
# the RAM cache (/srv/gf-cache, persisted to /var/lib/gf-cache), the local
# Actions cache server, the local-only firewall rule, the ThreadSanitizer
# sysctl, and the runner slot units. It also builds the job images.
#
# It enables the runner slots only when /etc/gf-runner/app.env and app.pem
# exist. Those hold the GitHub App's identity and private key, which are never
# in a repository (README.md says how to supply them). Running it again is safe:
# every step checks before it changes anything.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
harness=$(cd "$here/../.." && pwd)
slots=2
while [ $# -gt 0 ]; do
  case "$1" in
    --slots) slots=$2; shift 2 ;;
    *) echo "bootstrap: unknown argument $1" >&2; exit 2 ;;
  esac
done

say() { printf '== %s\n' "$*"; }

say "host packages"
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  podman uidmap passt fuse-overlayfs catatonit nftables rsync jq curl git gh openssl \
  python3 weston xwayland libinput-tools >/dev/null

say "CI user gfci"
id gfci >/dev/null 2>&1 || sudo useradd -m -s /bin/bash gfci
grep -q '^gfci:' /etc/subuid || sudo usermod --add-subuids 200000-265535 --add-subgids 200000-265535 gfci
sudo loginctl enable-linger gfci
uid=$(id -u gfci); gid=$(id -g gfci)

say "RAM cache, persistence, firewall, sysctl"
sudo install -d -o gfci -g gfci -m 0750 /var/lib/gf-cache /srv/gf-cache
sed -e "s/uid=[0-9]*,gid=[0-9]*/uid=$uid,gid=$gid/" "$here/systemd/system/srv-gf\\x2dcache.mount" |
  sudo tee "/etc/systemd/system/srv-gf\\x2dcache.mount" >/dev/null
for unit in gf-cache-persist.service gf-cache-save.service gf-cache-save.timer gf-cache-nft.service; do
  sudo install -m 0644 "$here/systemd/system/$unit" /etc/systemd/system/
done
sudo install -m 0644 "$here/etc/nftables.d-gf-cache.nft" /etc/nftables.d-gf-cache.nft
sudo install -m 0644 "$here/etc/60-gf-tsan.conf" /etc/sysctl.d/60-gf-tsan.conf
sudo sysctl -q -p /etc/sysctl.d/60-gf-tsan.conf
sudo systemctl daemon-reload
sudo systemctl enable --now "srv-gf\\x2dcache.mount" gf-cache-persist.service gf-cache-save.timer gf-cache-nft.service
sudo -u gfci mkdir -p /srv/gf-cache/actions /srv/gf-cache/ccache /srv/gf-cache/toolchain

say "runner identity directory"
sudo install -d -o gfci -g gfci -m 0750 /etc/gf-runner
[ -f /etc/gf-runner/cache.secret ] ||
  sudo -u gfci sh -c 'umask 077; head -c 32 /dev/urandom | od -An -tx1 | tr -d " \n" > /etc/gf-runner/cache.secret'

say "cache server and slot units"
sudo install -d -o gfci -g gfci /home/gfci/.local/lib/gf-cache /home/gfci/.config/systemd/user
sudo install -o gfci -g gfci -m 0644 "$harness/runner/gf_cache_server.py" /home/gfci/.local/lib/gf-cache/
sudo install -o gfci -g gfci -m 0644 "$harness/runner/gf-cache-server.service" /home/gfci/.config/systemd/user/
sudo install -o gfci -g gfci -m 0644 "$here/systemd/user/gf-runner@.service" /home/gfci/.config/systemd/user/
sudo install -m 0755 "$here/gf-runner-slot" /usr/local/bin/gf-runner-slot
sudo systemctl --user -M gfci@ daemon-reload
sudo systemctl --user -M gfci@ enable --now gf-cache-server.service

say "job images (this takes a while the first time)"
sudo install -d -o gfci -g gfci /home/gfci/image
for f in Containerfile Containerfile.runner Containerfile.runner-cache patch_runner.py; do
  sudo install -o gfci -g gfci -m 0644 "$here/image/$f" /home/gfci/image/
done
sudo rm -rf /home/gfci/image/template_harness
sudo cp -r "$harness" /home/gfci/image/template_harness
sudo chown -R gfci:gfci /home/gfci/image/template_harness
sudo -iu gfci bash -c 'cd ~/image &&
  podman build -q -t localhost/gf-ci:24.04 . >/dev/null &&
  podman build -q -f Containerfile.runner -t localhost/gf-ci-runner:24.04 . >/dev/null &&
  podman build -q -f Containerfile.runner-cache -t localhost/gf-ci-runner-cache:24.04 . >/dev/null'

say "runner slots"
if sudo test -f /etc/gf-runner/app.env && sudo test -f /etc/gf-runner/app.pem; then
  index=1
  while [ "$index" -le "$slots" ]; do
    sudo systemctl --user -M gfci@ enable --now "gf-runner@$index.service"
    index=$((index + 1))
  done
  say "enabled $slots runner slots"
else
  say "slots NOT enabled: put app.env and app.pem in /etc/gf-runner (README.md), then run this again"
fi
