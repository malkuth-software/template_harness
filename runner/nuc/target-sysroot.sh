#!/bin/bash
# Build a target's sysroot from Ubuntu 24.04's signed archive, with no
# emulation: multiarch apt resolves the target's packages and their
# dependencies, and they are unpacked, not installed (no maintainer script
# runs).
#
#   target-sysroot.sh CONF PACKAGES DEST
#
# CONF      targets/<name>.conf: TARGET, DEB_ARCH, MULTIARCH, MIRROR, SUITES,
#           COMPONENTS
# PACKAGES  targets/<name>.packages: the development packages, one a line
# DEST      the sysroot directory (created; must not exist)
#
# Run as root inside the toolchain volume's builder container (Ubuntu 24.04,
# toolchain-volume.sh's targets step), never on the host: it edits apt's
# sources. Writes DEST/../SYSROOT.json: every package, its version and the
# SHA-256 of its .deb. What a compile and link read is kept (headers, the
# libraries, .pc files, crt objects, linker scripts); programs, documentation,
# locales and configuration are left out. Absolute symbolic links become
# relative, so the sysroot is right wherever it is mounted.
set -euo pipefail
conf=$1
packages=$2
dest=$3
. "$conf"
[ ! -e "$dest" ] || { echo "target-sysroot: $dest exists" >&2; exit 1; }
native=$(dpkg --print-architecture)
work=$(mktemp -d)

if [ "$DEB_ARCH" != "$native" ]; then
    dpkg --add-architecture "$DEB_ARCH"
    grep -q "^Architectures: $native" /etc/apt/sources.list.d/ubuntu.sources ||
        sed -i "s/^Types: deb\$/Types: deb\nArchitectures: $native/" /etc/apt/sources.list.d/ubuntu.sources
    printf '%s\n' 'Types: deb' "URIs: $MIRROR" "Suites: $SUITES" "Components: $COMPONENTS" \
        "Architectures: $DEB_ARCH" 'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg' \
        > "/etc/apt/sources.list.d/target-$DEB_ARCH.sources"
fi
apt-get update -qq

# The closure: every package the named ones depend on, for the target. A
# dependency apt answers with the host's architecture (Multi-Arch: foreign
# tools such as pkgconf) is a program, not something to link: left out,
# unless it is architecture-independent (headers and data, such as
# wayland-protocols or xkb-data).
mapfile -t wanted < <(grep -Ev '^[[:space:]]*(#|$)' "$packages" | sed "s/[[:space:]]*\$/:$DEB_ARCH/")
apt-cache depends --recurse --no-recommends --no-suggests --no-conflicts --no-breaks --no-replaces \
    --no-enhances "${wanted[@]}" | grep -E '^[a-z0-9]' | sort -u > "$work/closure"
: > "$work/download"
while read -r name; do
    case $name in
        *:"$DEB_ARCH") echo "$name" >> "$work/download" ;;
        *:*) ;;
        *) arch=$(apt-cache show --no-all-versions "$name" 2>/dev/null | sed -n 's/^Architecture: //p' | head -n 1)
           [ "$arch" != all ] || echo "$name" >> "$work/download" ;;
    esac
done < "$work/closure"
mkdir -p "$work/debs"
(cd "$work/debs" && xargs -a "$work/download" apt-get download -qq)

mkdir -p "$dest"
for deb in "$work"/debs/*.deb; do
    dpkg-deb -x "$deb" "$dest"
done
python3 - "$work/debs" "$dest/../SYSROOT.json" "$TARGET" <<'PY'
import hashlib, json, subprocess, sys
from pathlib import Path
debs, out, target = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
packages = []
for deb in sorted(debs.glob('*.deb')):
    fields = subprocess.run(['dpkg-deb', '-f', str(deb), 'Package', 'Version', 'Architecture'],
                            capture_output=True, text=True, check=True).stdout
    record = dict(line.split(': ', 1) for line in fields.splitlines() if ': ' in line)
    record['sha256'] = hashlib.sha256(deb.read_bytes()).hexdigest()
    packages.append(record)
out.write_text(json.dumps({'schema': 1, 'target': target, 'packages': packages}, indent=2) + '\n')
print(f'{target}: {len(packages)} packages')
PY

# What no compile or link reads.
rm -rf "$dest"/usr/share/doc "$dest"/usr/share/man "$dest"/usr/share/info "$dest"/usr/share/locale \
       "$dest"/usr/share/lintian "$dest"/usr/share/bug "$dest"/usr/share/i18n "$dest"/usr/bin "$dest"/usr/sbin \
       "$dest"/bin "$dest"/sbin "$dest"/usr/libexec "$dest"/etc "$dest"/var "$dest"/usr/lib/"$MULTIARCH"/gconv
# Ubuntu's merged /usr: the loader and the libraries are found through /lib.
[ -e "$dest/lib" ] || ln -s usr/lib "$dest/lib"
# Absolute links name the target's own root: make them relative to the sysroot.
find "$dest" -type l -lname '/*' -print0 | while IFS= read -r -d '' link; do
    target=$(readlink "$link")
    ln -sfn "$(realpath -m --relative-to="$(dirname "$link")" "$dest$target")" "$link"
done
[ -f "$dest/usr/lib/$MULTIARCH/crt1.o" ] || { echo "target-sysroot: no crt1.o for $MULTIARCH" >&2; exit 1; }
du -sh "$dest"
rm -rf "$work"
