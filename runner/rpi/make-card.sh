#!/bin/bash
# Write the Raspberry Pi 4 build host's SD card, on a Mac (README.md).
#
#   bash runner/rpi/make-card.sh --user NAME --key PUBLIC_KEY_FILE
#                                [--hostname rpi-build] [--disk diskN]
#                                [--image FILE] [--seed-only] [--skip-signature]
#
# 1. Downloads Ubuntu Server 24.04 LTS for the Raspberry Pi (arm64,
#    preinstalled) from cdimage.ubuntu.com with the release's SHA256SUMS, checks
#    SHA256SUMS against Ubuntu's CD image signing key when gpg is installed, and
#    checks the image against SHA256SUMS. --image FILE takes an image already
#    downloaded; it is checked the same way.
# 2. Lists the external physical disks. It refuses any disk that is internal,
#    is not removable media, is virtual, or is not a whole disk.
# 3. Asks for the card's identifier to be typed back, then writes the image.
# 4. Seeds cloud-init on the card's boot partition (system-boot):
#    - user-data: the user NAME, with sudo and the one public key; password
#      login off for everyone; the hostname; the first-boot packages (what
#      bootstrap.sh needs to start; it installs the test runtime itself);
#    - network-config: wired Ethernet, DHCP;
#    - cmdline.txt: the kernel's memory controller on (each test job's
#      memory limit, gf-test-slot).
#
# --seed-only skips 1 and 3: it re-seeds a card that already holds the image.
# --skip-signature skips only the gpg check, for when Ubuntu's signing key has
# changed; the SHA-256 check still runs.
#
# Nothing in the card's files comes from this repository but the layout: the
# user name and the key are the arguments. GF_CARD_CACHE sets the download
# directory (default ~/Library/Caches/gf-rpi-card).
set -euo pipefail

RELEASE=24.04
BASE=https://cdimage.ubuntu.com/releases/$RELEASE/release
# Ubuntu CD Image Automatic Signing Key (2012) <cdimage@ubuntu.com>.
UBUNTU_CDIMAGE_KEY=843938DF228D22F7B3742BC0D94AA3F0EFE21092
CMDLINE_FLAGS="cgroup_enable=memory cgroup_memory=1"

user=""
key_file=""
hostname=rpi-build
disk=""
image=""
seed_only=0
skip_signature=0
while [ $# -gt 0 ]; do
    case "$1" in
        --user) user=$2; shift 2 ;;
        --key) key_file=$2; shift 2 ;;
        --hostname) hostname=$2; shift 2 ;;
        --disk) disk=${2#/dev/}; shift 2 ;;
        --image) image=$2; shift 2 ;;
        --seed-only) seed_only=1; shift ;;
        --skip-signature) skip_signature=1; shift ;;
        -h|--help) sed -n '2,29p' "$0"; exit 0 ;;
        *) echo "make-card: unknown argument $1" >&2; exit 2 ;;
    esac
done

say() { printf '== %s\n' "$*"; }
die() { printf 'make-card: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Darwin ] || die "this runs on macOS (diskutil); on Linux, write the image by hand"
[ -n "$user" ] || die "--user NAME is required (the account on the Pi)"
[ -n "$key_file" ] || die "--key PUBLIC_KEY_FILE is required (the laptop's public key, a .pub file)"
printf '%s' "$user" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || die "--user: a Linux user name (lower case, 1 to 32 characters)"
printf '%s' "$hostname" | grep -Eq '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$' || die "--hostname: one DNS label"
[ -f "$key_file" ] || die "no key file $key_file"
grep -q 'PRIVATE KEY' "$key_file" && die "$key_file is a private key: pass the public one (.pub)"
# The key's type and body only: its comment (often an address) stays off the card.
key=$(head -n 1 "$key_file" | awk '{print $1, $2}')
printf '%s' "$key" | grep -Eq '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+=*$' ||
    die "$key_file does not hold an OpenSSH public key"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
plist_key() { plutil -extract "$2" raw -o - "$1" 2>/dev/null || echo "?"; }

# ------------------------------------------------------------------ 1. image
if [ "$seed_only" = 0 ]; then
    cache=${GF_CARD_CACHE:-$HOME/Library/Caches/gf-rpi-card}
    mkdir -p "$cache"
    say "Ubuntu Server $RELEASE for the Raspberry Pi: the release's checksums"
    curl -fsSL -o "$work/SHA256SUMS" "$BASE/SHA256SUMS"
    if [ "$skip_signature" = 1 ]; then
        say "signature check skipped (--skip-signature)"
    elif command -v gpg >/dev/null 2>&1; then
        curl -fsSL -o "$work/SHA256SUMS.gpg" "$BASE/SHA256SUMS.gpg"
        mkdir -m 0700 "$work/gnupg"
        # A key that cannot be fetched leaves the keyring empty: the verify fails and says why.
        gpg --batch --quiet --homedir "$work/gnupg" --keyserver hkps://keyserver.ubuntu.com \
            --recv-keys "$UBUNTU_CDIMAGE_KEY" 2>/dev/null || true
        gpg --batch --quiet --homedir "$work/gnupg" --verify "$work/SHA256SUMS.gpg" "$work/SHA256SUMS" ||
            die "SHA256SUMS is not signed by Ubuntu's CD image key ($UBUNTU_CDIMAGE_KEY); see README.md"
        say "SHA256SUMS: signed by Ubuntu's CD image key"
    else
        say "no gpg: SHA256SUMS is trusted on HTTPS alone (brew install gnupg adds the signature check)"
    fi
    line=$(grep -E "[ *]ubuntu-$RELEASE(\.[0-9]+)?-preinstalled-server-arm64\+raspi\.img\.xz\$" "$work/SHA256SUMS" | tail -n 1)
    [ -n "$line" ] || die "no Raspberry Pi server image in $BASE/SHA256SUMS"
    sha=${line%% *}
    name=${line##* }
    name=${name#\*}
    if [ -z "$image" ]; then
        image=$cache/$name
        if [ ! -f "$image" ] || [ "$(shasum -a 256 "$image" | cut -d' ' -f1)" != "$sha" ]; then
            say "downloading $name"
            curl -fL --progress-bar -o "$image.part" "$BASE/$name"
            mv -f "$image.part" "$image"
        fi
    fi
    [ -f "$image" ] || die "no image $image"
    say "checking $(basename "$image") against SHA256SUMS ($name)"
    [ "$(shasum -a 256 "$image" | cut -d' ' -f1)" = "$sha" ] ||
        die "$image does not match $name's SHA-256 $sha"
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
[ -n "$eligible" ] || die "no external removable disk: insert the card (in the hub's reader) and run this again"
if [ -n "$disk" ]; then
    case " $eligible " in *" $disk "*) ;; *) die "--disk $disk is not one of the eligible disks ($eligible)";; esac
fi

# ------------------------------------------------------------------ 3. write
if [ "$seed_only" = 1 ]; then
    prompt="Type the card's identifier to seed it (${disk:-one of: $eligible}): "
else
    prompt="Type the card's identifier to ERASE it and write Ubuntu (${disk:-one of: $eligible}): "
fi
printf '%s' "$prompt"
read -r typed
typed=${typed#/dev/}
if [ -n "$disk" ]; then
    [ "$typed" = "$disk" ] || die "typed '$typed', not $disk: nothing written"
else
    case " $eligible " in *" $typed "*) disk=$typed ;; *) die "'$typed' is not one of: $eligible; nothing written" ;; esac
fi

if [ "$seed_only" = 0 ]; then
    if command -v xz >/dev/null 2>&1; then
        decompress() { xz -dc "$1"; }
    else
        decompress() {
            python3 -I -c 'import lzma, shutil, sys; shutil.copyfileobj(lzma.open(sys.argv[1]), sys.stdout.buffer, 4 << 20)' "$1"
        }
    fi
    say "writing $(basename "$image") to /dev/$disk (sudo; Ctrl-T shows dd's progress)"
    sudo -v
    diskutil unmountDisk "/dev/$disk" >/dev/null
    decompress "$image" | sudo dd of="/dev/r$disk" bs=4m
    sync
    say "written"
    sleep 3
fi

# ------------------------------------------------------------------ 4. seed
boot=""
attempt=0
while [ -z "$boot" ] && [ "$attempt" -lt 20 ]; do
    for part in "${disk}s1" "${disk}s2"; do
        diskutil info -plist "/dev/$part" > "$work/part.plist" 2>/dev/null || continue
        [ "$(plist_key "$work/part.plist" VolumeName)" = system-boot ] || continue
        mounted=$(plist_key "$work/part.plist" MountPoint)
        if [ -z "$mounted" ] || [ "$mounted" = "?" ]; then
            diskutil mount "/dev/$part" >/dev/null 2>&1 || true
            diskutil info -plist "/dev/$part" > "$work/part.plist" 2>/dev/null || true
            mounted=$(plist_key "$work/part.plist" MountPoint)
        fi
        [ -n "$mounted" ] && [ "$mounted" != "?" ] && [ -d "$mounted" ] && boot=$mounted
    done
    [ -n "$boot" ] || { attempt=$((attempt + 1)); sleep 1; }
done
[ -n "$boot" ] || die "no system-boot partition mounted from /dev/$disk: unplug and replug the card, then run this again with --seed-only"
[ -f "$boot/cmdline.txt" ] || die "$boot has no cmdline.txt: not an Ubuntu Raspberry Pi card"
say "seeding cloud-init on $boot"

cat > "$boot/user-data" <<EOF
#cloud-config
# The GUI.Forms Raspberry Pi build host (template_harness runner/rpi,
# make-card.sh). One user, key login only; bootstrap.sh does the rest.
hostname: $hostname
preserve_hostname: false
manage_etc_hosts: true
ssh_pwauth: false
disable_root: true
users:
  - name: $user
    gecos: build host operator
    groups: [adm, sudo, systemd-journal]
    shell: /bin/bash
    lock_passwd: true
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    ssh_authorized_keys:
      - '$key'
write_files:
  - path: /etc/ssh/sshd_config.d/60-gf-keys-only.conf
    permissions: '0644'
    content: |
      PasswordAuthentication no
      KbdInteractiveAuthentication no
      PermitRootLogin no
package_update: true
package_upgrade: true
# What bootstrap.sh starts from (it installs the test runtime itself).
packages:
  - git
  - python3
  - curl
  - jq
  - openssl
  - zstd
  - systemd-zram-generator
  - avahi-daemon
# A kernel the upgrade replaced is booted once, before the first ssh.
power_state:
  mode: reboot
  condition: test -f /var/run/reboot-required
  message: rebooting into the upgraded kernel
  timeout: 60
EOF

cat > "$boot/network-config" <<'EOF'
# The GUI.Forms Raspberry Pi build host: wired Ethernet, DHCP.
version: 2
ethernets:
  eth0:
    dhcp4: true
    dhcp6: true
    optional: true
EOF

cmdline=$(head -n 1 "$boot/cmdline.txt")
case " $cmdline " in
    *" cgroup_enable=memory "*) ;;
    *) printf '%s %s\n' "$cmdline" "$CMDLINE_FLAGS" > "$boot/cmdline.txt" ;;
esac
sync
diskutil eject "/dev/$disk" >/dev/null
say "done: /dev/$disk is ejected. Put the card in the Pi, connect Ethernet and power, and wait for"
say "  ssh $user@$hostname.local   (README.md, step 4)"
