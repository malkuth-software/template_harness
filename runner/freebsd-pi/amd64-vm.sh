#!/bin/bash
# The amd64 FreeBSD test host: STXlib's appliance, test-host build
# (stxlib-amd64-testhost.img, STXlib appliance/vm/testhost_amd64_image.sh on
# the M4), under KVM on the NUC, for the freebsd-x86_64 job (README.md).
#
#   bash runner/freebsd-pi/amd64-vm.sh start IMAGE   boot it (detached), ssh on port 2222
#   bash runner/freebsd-pi/amd64-vm.sh stop
#   bash runner/freebsd-pi/amd64-vm.sh status
#
# IMAGE is checked against IMAGE.sha256 ("SHA256 (<name>) = <hex>") and never
# written: the VM runs on a qcow2 overlay in the state directory, made again
# at every start, so every start is the factory image (the first boot makes
# the host key; the NUC's known_hosts entry is refreshed from the console
# fingerprint line, README.md). The user partition carries the NUC's key when
# the image was built with STXLIB_AUTHORIZED_KEYS set to it.
# State: GF_FREEBSD_VM_STATE (default /var/lib/gf-freebsd-vm). Needs
# qemu-system-x86_64 and qemu-img, /dev/kvm, and OVMF (OVMF_CODE, default
# /usr/share/OVMF/OVMF_CODE_4M.fd). 4 vCPUs and 4 GiB by default
# (GF_FREEBSD_VM_CPUS, GF_FREEBSD_VM_MEMORY); the console goes to
# <state>/console.log. Port 2222 listens on every address so the NUC's job
# containers reach it as host.containers.internal:2222; the NUC's nftables
# rule (../nuc/etc/nftables.d-gf-cache.nft) drops it from anywhere but the
# host and its containers. The guest's watchdog is absent (no driver for QEMU's
# i6300esb in the appliance kernel): `stop` and `start` reset it.
set -euo pipefail

state=${GF_FREEBSD_VM_STATE:-/var/lib/gf-freebsd-vm}
ovmf=${OVMF_CODE:-/usr/share/OVMF/OVMF_CODE_4M.fd}
cpus=${GF_FREEBSD_VM_CPUS:-4}
memory=${GF_FREEBSD_VM_MEMORY:-4096}
die() { printf 'amd64-vm: %s\n' "$*" >&2; exit 1; }

case ${1:-} in
start)
    image=${2:-}
    [ -f "$image" ] || die "start IMAGE: no image ${image:-given}"
    [ -f "$image.sha256" ] || die "no $image.sha256 beside the image"
    expected=$(sed -n 's/^SHA256 (\(.*\)) = \([0-9a-f]\{64\}\)$/\2/p' "$image.sha256")
    [ "$(sha256sum "$image" | cut -d' ' -f1)" = "$expected" ] || die "$image does not match its .sha256"
    [ -c /dev/kvm ] || die "no /dev/kvm"
    [ -f "$ovmf" ] || die "no OVMF at $ovmf (OVMF_CODE)"
    mkdir -p "$state"
    if [ -f "$state/qemu.pid" ] && kill -0 "$(cat "$state/qemu.pid")" 2>/dev/null; then
        die "already running (pid $(cat "$state/qemu.pid")); stop it first"
    fi
    rm -f "$state/overlay.qcow2" "$state/console.log"
    qemu-img create -q -f qcow2 -F raw -b "$(realpath "$image")" "$state/overlay.qcow2" 8G
    qemu-system-x86_64 -name stx-amd64-testhost -machine q35,accel=kvm -cpu host -smp "$cpus" -m "$memory" \
        -drive if=pflash,format=raw,readonly=on,file="$ovmf" \
        -drive file="$state/overlay.qcow2",if=virtio,format=qcow2 \
        -netdev user,id=net0,hostname=stx-amd64-testhost,hostfwd=tcp:0.0.0.0:2222-:22 \
        -device virtio-net-pci,netdev=net0 \
        -display none -serial file:"$state/console.log" \
        -daemonize -pidfile "$state/qemu.pid"
    for _ in $(seq 1 90); do
        if grep -q 'STXSUPERVISOR guard state=' "$state/console.log" 2>/dev/null; then
            grep -m1 -E 'ED25519' "$state/console.log" || true
            echo "amd64-vm: up (ssh -p 2222 root@127.0.0.1; from a job: stx-amd64-vm)"
            exit 0
        fi
        sleep 2
    done
    tail -n 30 "$state/console.log" >&2 || true
    die "no boot within 180 s (console above)"
    ;;
stop)
    if [ -f "$state/qemu.pid" ]; then
        kill "$(cat "$state/qemu.pid")" 2>/dev/null || true
        rm -f "$state/qemu.pid"
    fi
    echo "amd64-vm: stopped"
    ;;
status)
    if [ -f "$state/qemu.pid" ] && kill -0 "$(cat "$state/qemu.pid")" 2>/dev/null; then
        echo "running (pid $(cat "$state/qemu.pid"))"
    else
        echo "stopped"
        exit 1
    fi
    ;;
*)
    sed -n '2,22p' "$0" >&2
    exit 2
    ;;
esac
