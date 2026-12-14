#!/bin/bash
# Bootstrap a GUI.Forms Linux build host (the "NUC" role) from this directory.
#
# On a fresh Ubuntu 26.04 server, as a user with sudo, from a clone of
# template_harness:
#
#   sh runner/nuc/bootstrap.sh [--slots N] [--operator USER] [--gui-forms DIR]
#                              [--pack-readers ADDRESSES]
#
# It installs the host packages, creates the CI user `gfci`, and installs:
#   - the RAM cache (/srv/gf-cache, persisted to /var/lib/gf-cache);
#   - the RAM image store (/srv/gf-images, gfci's podman graphroot), loaded at
#     boot from /var/lib/gf-images/images.tar.zst (gf-images);
#   - the local Actions cache server with the live-job registry (/jobs), the
#     local-only firewall rule and the ThreadSanitizer sysctl;
#   - gf-runner-slot, gf-job (with a sudoers rule letting --operator, default
#     the user running this, reach held jobs as gfci) and gf-images;
#   - the job images (built from image/ and live/, then archived);
#   - the toolchain volume /srv/gf-toolchain/<toolchain.lock key>, linked as
#     /srv/gf-toolchain/current (toolchain-volume.sh; it needs a gui_forms
#     checkout: --gui-forms, else a shallow clone of main), the tool cache
#     /srv/gf-toolcache and the job work root /var/lib/gf-work;
#   - the runner slot units;
#   - the test-pack store /var/lib/gf-packs, served read-only on port 8791 to
#     this host and to --pack-readers (the test hosts' addresses, comma
#     separated, for example the arm64 test host's; none by default).
#
# It enables the runner slots only when /etc/gf-runner/app.env and app.pem
# exist. Those hold the GitHub App's identity and private key, which are never
# in a repository (README.md says how to supply them). Running it again is safe:
# every step checks before it changes anything. Stop the slots before running
# it on a live host (README.md, "Switching a live host over").
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
harness=$(cd "$here/../.." && pwd)
slots=2
operator=${SUDO_USER:-$(id -un)}
forms=""
readers=""
while [ $# -gt 0 ]; do
  case "$1" in
    --slots) slots=$2; shift 2 ;;
    --operator) operator=$2; shift 2 ;;
    --gui-forms) forms=$(cd "$2" && pwd); shift 2 ;;
    --pack-readers) readers=$2; shift 2 ;;
    *) echo "bootstrap: unknown argument $1" >&2; exit 2 ;;
  esac
done

say() { printf '== %s\n' "$*"; }
as_gfci() { sudo -iu gfci env XDG_RUNTIME_DIR="/run/user/$uid" "$@"; }

say "host packages"
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  podman uidmap passt fuse-overlayfs catatonit nftables rsync jq curl git gh openssl zstd \
  python3 weston xwayland libinput-tools >/dev/null

say "CI user gfci"
id gfci >/dev/null 2>&1 || sudo useradd -m -s /bin/bash gfci
grep -q '^gfci:' /etc/subuid || sudo usermod --add-subuids 200000-265535 --add-subgids 200000-265535 gfci
sudo loginctl enable-linger gfci
uid=$(id -u gfci); gid=$(id -g gfci)
until [ -d "/run/user/$uid" ]; do sleep 1; done

say "RAM cache and RAM image store, persistence, firewall, sysctl"
sudo install -d -o gfci -g gfci -m 0750 /var/lib/gf-cache /srv/gf-cache /var/lib/gf-images /var/lib/gf-work \
  /var/lib/gf-packs
sudo install -d -o gfci -g gfci -m 0755 /srv/gf-toolchain /srv/gf-toolcache
sudo install -d -m 0755 /srv/gf-images
for mount in "srv-gf\\x2dcache.mount" "srv-gf\\x2dimages.mount"; do
  sed -e "s/uid=[0-9]*,gid=[0-9]*/uid=$uid,gid=$gid/" "$here/systemd/system/$mount" |
    sudo tee "/etc/systemd/system/$mount" >/dev/null
done
for unit in gf-cache-persist.service gf-cache-save.service gf-cache-save.timer gf-cache-nft.service; do
  sed -e "s/@GFCI_UID@/$uid/g" "$here/systemd/system/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
done
if [ -n "$readers" ]; then
  printf '%s' "$readers" | grep -Eq '^[0-9./]+(,[0-9./]+)*$' || { echo "bootstrap: --pack-readers: IPv4 addresses, comma separated" >&2; exit 2; }
  pack_rule="ip saddr { ${readers//,/, } } tcp dport 8791 accept"
else
  pack_rule="# no test host reads packs (--pack-readers)"
fi
sed -e "s|#PACK_READERS#|$pack_rule|" "$here/etc/nftables.d-gf-cache.nft" |
  sudo tee /etc/nftables.d-gf-cache.nft >/dev/null
sudo nft delete table inet gf_cache 2>/dev/null || true
sudo install -m 0644 "$here/etc/60-gf-tsan.conf" /etc/sysctl.d/60-gf-tsan.conf
sudo sysctl -q -p /etc/sysctl.d/60-gf-tsan.conf
sudo systemctl daemon-reload
sudo systemctl enable --now "srv-gf\\x2dcache.mount" "srv-gf\\x2dimages.mount" \
  gf-cache-persist.service gf-cache-save.timer gf-cache-nft.service
sudo systemctl restart gf-cache-nft.service
sudo -u gfci mkdir -p /srv/gf-cache/actions /srv/gf-cache/ccache /srv/gf-images/storage
sudo install -d -o gfci -g gfci /home/gfci/.config/containers
sudo install -o gfci -g gfci -m 0644 "$here/etc/storage.conf" /home/gfci/.config/containers/storage.conf
# The writable mounts belong to the containers' runner (uid 1001 inside), with
# no --userns=keep-id (the keep-id era left the cache gfci's). Each job's work
# directory is chowned by the slot.
as_gfci podman unshare chown -R 1001:1001 /srv/gf-cache/ccache /srv/gf-toolcache

say "runner identity directory"
sudo install -d -o gfci -g gfci -m 0750 /etc/gf-runner
[ -f /etc/gf-runner/cache.secret ] ||
  sudo -u gfci sh -c 'umask 077; head -c 32 /dev/urandom | od -An -tx1 | tr -d " \n" > /etc/gf-runner/cache.secret'

say "cache server, live-job registry, tools and units"
sudo install -d -o gfci -g gfci /home/gfci/.local/lib/gf-cache /home/gfci/.config/systemd/user
for f in gf_cache_server.py gf_jobs.py gf_packs.py; do
  sudo install -o gfci -g gfci -m 0644 "$harness/runner/$f" /home/gfci/.local/lib/gf-cache/
done
sudo install -o gfci -g gfci -m 0644 "$harness/runner/gf-cache-server.service" /home/gfci/.config/systemd/user/
for unit in gf-runner@.service gf-image-load.service; do
  sudo install -o gfci -g gfci -m 0644 "$here/systemd/user/$unit" /home/gfci/.config/systemd/user/
done
for tool in gf-runner-slot gf-job gf-images; do
  sudo install -m 0755 "$here/$tool" "/usr/local/bin/$tool"
done
sudo install -D -m 0644 "$harness/runner/gf-jit.sh" /usr/local/lib/gf-runner/gf-jit.sh
sed -e "s/^OPERATOR /$operator /" "$here/etc/sudoers.d-gf-job" > "/tmp/gf-job.sudoers.$$"
sudo visudo -cqf "/tmp/gf-job.sudoers.$$"
sudo install -m 0440 "/tmp/gf-job.sudoers.$$" /etc/sudoers.d/gf-job
rm -f "/tmp/gf-job.sudoers.$$"
sudo systemctl --user -M gfci@ daemon-reload
sudo systemctl --user -M gfci@ enable gf-image-load.service
sudo systemctl --user -M gfci@ enable --now gf-cache-server.service
sudo systemctl --user -M gfci@ restart gf-cache-server.service

say "job images (built in the RAM store, archived to disk; a while the first time)"
sudo rm -rf /home/gfci/image
sudo install -d -o gfci -g gfci /home/gfci/image
sudo cp -r "$here/image/." "$here/live" "$harness/runner/gf-pack" /home/gfci/image/
sudo chown -R gfci:gfci /home/gfci/image
as_gfci gf-images rebuild /home/gfci/image

say "toolchain volume"
key=$(sha256sum "$harness/harness/toolchain.lock" | cut -c1-16)
volume=/srv/gf-toolchain/$key
# The sources the builder reads, fresh each run: a volume that exists still
# gets the steps keyed by their own inputs (the cross targets' sysroots).
sudo install -d -o gfci -g gfci /home/gfci/toolchain-src
sudo rm -rf /home/gfci/toolchain-src/template_harness
sudo cp -r "$harness" /home/gfci/toolchain-src/template_harness
if [ -n "$forms" ]; then
  sudo rm -rf /home/gfci/toolchain-src/gui_forms
  sudo cp -r "$forms" /home/gfci/toolchain-src/gui_forms
elif [ ! -d /home/gfci/toolchain-src/gui_forms ]; then
  sudo git clone -q --depth 1 https://github.com/malkuth-software/gui_forms.git /home/gfci/toolchain-src/gui_forms
fi
sudo chown -R gfci:gfci /home/gfci/toolchain-src
tv=/home/gfci/toolchain-src/template_harness/runner/nuc/toolchain-volume.sh
if ! sudo test -f "$volume/VOLUME.json"; then
  as_gfci "$tv" "$volume" /home/gfci/toolchain-src/template_harness /home/gfci/toolchain-src/gui_forms
else
  as_gfci "$tv" "$volume" /home/gfci/toolchain-src/template_harness /home/gfci/toolchain-src/gui_forms targets manifest
fi
sudo -u gfci ln -sfn "$key" /srv/gf-toolchain/current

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
