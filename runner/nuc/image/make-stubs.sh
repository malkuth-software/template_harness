#!/bin/sh
# Install an empty stand-in for each named package, at the version the apt
# lists offer, so apt counts dependencies on it met and never installs the
# real one (or anything only it would pull in). For libraries a dependent
# links only from optional plug-ins: weston's VNC, RDP and PipeWire back ends,
# which then fail to load if asked for, and nothing else.
#
#   sh make-stubs.sh PACKAGE...   (after apt-get update)
#
# Each stub says so in its description, and /usr/local/lib/gf-slim/STUBS lists
# them; `apt-mark unhold PACKAGE && apt-get install --reinstall PACKAGE` brings
# the real package back.
set -eu
work=$(mktemp -d)
for package in "$@"; do
    version=$(apt-cache show --no-all-versions "$package" | sed -n 's/^Version: //p' | head -1)
    arch=$(apt-cache show --no-all-versions "$package" | sed -n 's/^Architecture: //p' | head -1)
    multi=$(apt-cache show --no-all-versions "$package" | sed -n 's/^Multi-Arch: //p' | head -1)
    provides=$(apt-cache show --no-all-versions "$package" | sed -n 's/^Provides: //p' | head -1)
    [ -n "$version" ] || { echo "make-stubs: no $package in the apt lists" >&2; exit 1; }
    mkdir -p "$work/$package/DEBIAN"
    {
        echo "Package: $package"
        echo "Version: $version"
        echo "Architecture: $arch"
        [ -n "$multi" ] && echo "Multi-Arch: $multi"
        [ -n "$provides" ] && echo "Provides: $provides"
        echo "Maintainer: GUI.Forms CI <ci@localhost>"
        echo "Section: oldlibs"
        echo "Priority: optional"
        echo "Description: stub of $package (GUI.Forms slim CI image)"
        echo " Empty: satisfies dependencies of optional plug-ins only."
    } > "$work/$package/DEBIAN/control"
    dpkg-deb --root-owner-group --build "$work/$package" "$work/$package.deb" >/dev/null
    echo "$package $version" >> /usr/local/lib/gf-slim/STUBS
done
dpkg -i "$work"/*.deb
# Held, so apt keeps the stub when a dependency names the same version
# exactly (it otherwise prefers the archive's copy of that version and
# reinstalls it, as it did for the gir1.2 packages).
apt-mark hold "$@" >/dev/null
rm -rf "$work"
