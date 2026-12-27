#!/bin/bash
# Write the FreeBSD test host's SD card for the Raspberry Pi 4, on a Mac
# (README.md). The card is STXlib's appliance, test-host build
# (stxlib-pi4-testhost.img, STXlib appliance/vm/testhost_pi4_image.sh on
# the M4), with the SSH keys that may log in as root.
#
#   bash runner/freebsd-pi/make-card.sh --image FILE --nuc-key FILE [--owner-key FILE]
#                                       [--disk diskN] [--keys-only]
#
# 1. Checks FILE against FILE.sha256 beside it ("SHA256 (<name>) = <hex>",
#    as the M4 writes it). Copy both from the M4 first:
#      scp m4mini:/Volumes/Storage/stxlib_workers/appliance/pi4/stxlib-pi4-testhost.img{,.sha256} .
# 2. Lists the external physical disks; refuses any that is internal, not
#    removable media, virtual, or not a whole disk.
# 3. Asks for the card's identifier to be typed back, then writes the image.
# 4. Writes stx/ssh/authorized_keys on the card's user partition (FAT32,
#    STXUSER): the NUC's key (the test jobs) and, when given, the owner's
#    (the owner key slot). The appliance copies the file to /data at every
#    boot (testhost-appliance.conf), so writing it again with --keys-only
#    changes the keys; nothing else on the card holds a key. The host key is
#    made on the unit at its first boot and kept on /data.
#
# --keys-only skips 1 and 3: it rewrites the keys of a card that already
# holds the image. Only public keys are read; a private key is refused.
set -euo pipefail

image=""
nuc_key=""
owner_key=""
disk=""
keys_only=0
while [ $# -gt 0 ]; do
    case "$1" in
        --image) image=$2; shift 2 ;;
        --nuc-key) nuc_key=$2; shift 2 ;;
        --owner-key) owner_key=$2; shift 2 ;;
        --disk) disk=${2#/dev/}; shift 2 ;;
        --keys-only) keys_only=1; shift ;;
        -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
        *) echo "make-card: unknown argument $1" >&2; exit 2 ;;
    esac
done

say() { printf '== %s\n' "$*"; }
die() { printf 'make-card: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Darwin ] || die "this runs on macOS (diskutil)"
[ -n "$nuc_key" ] || die "--nuc-key FILE is required (the NUC's test-host public key, a .pub file)"
[ "$keys_only" = 1 ] || [ -n "$image" ] || die "--image FILE is required (stxlib-pi4-testhost.img)"

# One OpenSSH public key's type and body; its comment (often an address)
# stays off the card and a fixed one names the slot.
public_key() {  # public_key FILE SLOT
    [ -f "$1" ] || die "no key file $1"
    grep -q 'PRIVATE KEY' "$1" && die "$1 is a private key: pass the public one (.pub)"
    local key
    key=$(head -n 1 "$1" | awk '{print $1, $2}')
    printf '%s' "$key" | grep -Eq '^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com|ssh-rsa) [A-Za-z0-9+/]+=*$' ||
        die "$1 does not hold an OpenSSH public key"
    printf '%s %s\n' "$key" "$2"
}
keys=$(public_key "$nuc_key" nuc-testhost)
[ -z "$owner_key" ] || keys="$keys
$(public_key "$owner_key" owner)"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
plist_key() { plutil -extract "$2" raw -o - "$1" 2>/dev/null || echo "?"; }

# ------------------------------------------------------------------ 1. image
if [ "$keys_only" = 0 ]; then
    [ -f "$image" ] || die "no image $image"
    [ -f "$image.sha256" ] || die "no $image.sha256 beside the image (copy it from the M4 too)"
    expected=$(sed -n 's/^SHA256 (\(.*\)) = \([0-9a-f]\{64\}\)$/\1 \2/p' "$image.sha256")
    [ -n "$expected" ] || die "$image.sha256 is not 'SHA256 (<name>) = <hex>'"
    [ "${expected% *}" = "$(basename "$image")" ] || die "$image.sha256 names ${expected% *}, not $(basename "$image")"
    say "checking $(basename "$image") against its .sha256"
    [ "$(shasum -a 256 "$image" | cut -d' ' -f1)" = "${expected#* }" ] || die "$image does not match its .sha256"
fi

# ------------------------------------------------------------------ 2. disks
say "external physical disks"
eligible=""
for d in $(diskutil list external physical | awk '/^\/dev\/disk[0-9]+/ {sub("/dev/", "", $1); print $1}'); do
    diskutil info -plist "/dev/$d" > "$work/$d.plist"
    internal=$(plist_key "$work/$d.plist" Internal)
    removable=$(plist_key "$work/$d.plist" RemovableMedia)
    whole=$(plist_key "$work/$d.plist" WholeDisk)
    kind=$(plist_key "$work/$d.plist" VirtualOrPhysical)
    bytes=$(plist_key "$work/$d.plist" TotalSize)
    media=$(plist_key "$work/$d.plist" MediaName)
    bus=$(plist_key "$work/$d.plist" BusProtocol)
    verdict=ok
    [ "$internal" = false ] || verdict="refused: internal"
    [ "$verdict" != ok ] || [ "$removable" = true ] || verdict="refused: not removable media"
    [ "$verdict" != ok ] || [ "$whole" = true ] || verdict="refused: not a whole disk"
    [ "$verdict" != ok ] || [ "$kind" != Virtual ] || verdict="refused: virtual"
    gb=$(awk -v b="$bytes" 'BEGIN { if (b + 0 > 0) printf "%.1f GB", b / 1e9; else print "? GB" }')
    printf '   %-8s %10s  %-28s %-14s %s\n' "$d" "$gb" "$media" "$bus" "$verdict"
    [ "$verdict" != ok ] || eligible="$eligible $d"
done
eligible=${eligible# }
[ -n "$eligible" ] || die "no external removable disk: insert the card and run this again"
if [ -n "$disk" ]; then
    case " $eligible " in *" $disk "*) ;; *) die "--disk $disk is not one of the eligible disks ($eligible)";; esac
fi

# ------------------------------------------------------------------ 3. write
if [ "$keys_only" = 1 ]; then
    prompt="Type the card's identifier to rewrite its keys (${disk:-one of: $eligible}): "
else
    prompt="Type the card's identifier to ERASE it and write the test host (${disk:-one of: $eligible}): "
fi
printf '%s' "$prompt"
read -r typed
typed=${typed#/dev/}
if [ -n "$disk" ]; then
    [ "$typed" = "$disk" ] || die "typed '$typed', not $disk: nothing written"
else
    case " $eligible " in *" $typed "*) disk=$typed ;; *) die "'$typed' is not one of: $eligible; nothing written" ;; esac
fi

if [ "$keys_only" = 0 ]; then
    say "writing $(basename "$image") to /dev/$disk (sudo; Ctrl-T shows dd's progress)"
    sudo -v
    diskutil unmountDisk "/dev/$disk" >/dev/null
    sudo dd if="$image" of="/dev/r$disk" bs=4m
    sync
    say "written"
    sleep 3
fi

# ------------------------------------------------------------------ 4. keys
user=""
attempt=0
while [ -z "$user" ] && [ "$attempt" -lt 20 ]; do
    for part in "${disk}s1" "${disk}s2" "${disk}s3" "${disk}s4"; do
        diskutil info -plist "/dev/$part" > "$work/part.plist" 2>/dev/null || continue
        [ "$(plist_key "$work/part.plist" VolumeName)" = STXUSER ] || continue
        mounted=$(plist_key "$work/part.plist" MountPoint)
        if [ -z "$mounted" ] || [ "$mounted" = "?" ]; then
            diskutil mount "/dev/$part" >/dev/null 2>&1 || true
            diskutil info -plist "/dev/$part" > "$work/part.plist" 2>/dev/null || true
            mounted=$(plist_key "$work/part.plist" MountPoint)
        fi
        [ -n "$mounted" ] && [ "$mounted" != "?" ] && [ -d "$mounted" ] && user=$mounted
    done
    [ -n "$user" ] || { attempt=$((attempt + 1)); sleep 1; }
done
[ -n "$user" ] || die "no STXUSER partition mounted from /dev/$disk: replug the card, then run this again with --keys-only"
mkdir -p "$user/stx/ssh"
printf '%s\n' "$keys" > "$user/stx/ssh/authorized_keys.new"
mv -f "$user/stx/ssh/authorized_keys.new" "$user/stx/ssh/authorized_keys"
sync
say "keys written to STXUSER stx/ssh/authorized_keys:"
awk '{print "   " $1, $3}' "$user/stx/ssh/authorized_keys"
diskutil eject "/dev/$disk" >/dev/null
say "done: /dev/$disk is ejected. Put the card in the Pi, connect Ethernet (and a screen, if any) and power."
say "  The unit asks DHCP for an address as stx-testhost; README.md, 'First boot'."
