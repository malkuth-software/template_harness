#!/bin/bash
# Populate the GUI.Forms CI toolchain volume: everything a job compiles and
# links with, outside the job image (README.md, "The toolchain volume").
#
#   toolchain-volume.sh DEST TEMPLATE_HARNESS GUI_FORMS [STEP...]
#
# DEST              the volume's directory on the host (empty, or a partial
#                   earlier run: every step skips what is already complete).
#                   Jobs mount it read-only at /opt/gf-toolchain; it is
#                   populated at that same path inside a builder container,
#                   so nothing in it names the host's path.
# TEMPLATE_HARNESS  a template_harness checkout at the commit gui_forms'
#                   harness.lock pins: its toolchain.lock pins the LLVM
#                   archive and the published Linux runtimes.
# GUI_FORMS         a gui_forms checkout: tools/own_runtime.py builds the
#                   Windows runtimes, keyed by stx.lock and its own recipe.
# STEP              any of: llvm gcc sysroot-arm64 configs compat runtimes
#                   musl windows freebsd manifest (default: all, in that
#                   order).
#
# Environment: PODMAN (default podman), JOBS (default 4), CPUS (default 4),
# FREEBSD_ARCHIVES (the freebsd step: a directory holding the files
# toolchain.lock's [freebsd_sysroot.*] tables pin, copied from their source
# first: `scp "$(python3 harness/freebsd_sysroot.py source --arch arm64)" DIR/`
# and the same for x64; the step is skipped without it).
# The volume is keyed by toolchain.lock: VOLUME.json records the lock's
# SHA-256, and a new lock is a new volume (the slot script mounts
# /srv/gf-toolchain/<key>). Layout under /opt/gf-toolchain:
#
#   llvm/<linux_llvm.py prefix>/   LLVM 23.1.7's release archive, trimmed as
#                                  linux_llvm.py trims it, plus clang
#                                  configuration files in bin/ (its stamp's
#                                  tree digest is recomputed to include them)
#   llvm-23 -> llvm/<prefix>       the stable name the image's PATH and
#                                  /usr/lib/llvm-23 use
#   gcc/x86_64-linux-gnu/usr/      Ubuntu 24.04's GCC 13 runtime pieces clang
#                                  links with (crt*.o, libgcc, libstdc++
#                                  headers and archives), as GitHub's image
#                                  has them; no gcc program
#   bin/                           binutils names (ar, nm, readelf, ld, ...)
#                                  and cc/c++, all LLVM's tools
#   sysroots/aarch64-linux-gnu/    Ubuntu 24.04 arm64 glibc 2.39 C sysroot
#   sysroots/{x86_64,aarch64}-linux-musl/   Alpine's musl C sysroots
#   clang-resource/                clang's resource directory for the musl
#                                  targets: the archive's, plus compiler-rt
#                                  builtins and crt objects built for musl
#   runtimes/llvm-23.1.7-linux-<arch>-<libc>/   GUI_FORMS_LLVM_RUNTIME
#                                  prefixes (static libc++, libc++abi,
#                                  libunwind): glibc ones are the published
#                                  pins, musl ones built here by the recipe
#   windows/<arch>-<key>/          own_runtime.py build outputs (x64, arm64):
#                                  STXlib's own runtime and libc++ for the
#                                  MSVC ABI, keyed by own_runtime.py key;
#                                  windows/<arch> names the current one
#   runtimes/llvm-23.1.7-freebsd-<processor>/   the FreeBSD targets' static libc++,
#                                  libc++abi and libunwind (step freebsd,
#                                  harness/build_freebsd_runtimes.py)
#   targets/freebsd-<arch>/sysroot/  FreeBSD 15.2's base for the FreeBSD cross
#                                  targets (x64, arm64; harness/freebsd_sysroot.py,
#                                  read by harness/cmake/llvm-freebsd-target.cmake
#                                  as $GF_TOOLCHAIN/targets/freebsd-<arch>/sysroot),
#                                  stamped with the pin
#   macos/                         reserved: nothing built yet
#   VOLUME.json                    what is here, from what, and sizes
set -euo pipefail

if [ "${1:-}" = --inside ]; then
    shift
    inside=1
else
    inside=0
fi

MOUNT=/opt/gf-toolchain
JOBS=${JOBS:-4}
LLVM_VERSION=23.1.7
LLVM_SOURCE_SHA256=dad1251bcc0b96000c6dc68097b571b7de9794cb77c30c0adbd35d297de6923c
BUILDER=localhost/gf-volume-builder:24.04
ALL_STEPS="llvm gcc sysroot-arm64 configs compat runtimes musl windows freebsd manifest"

# ---------------------------------------------------------------- host side
if [ "$inside" = 0 ]; then
    if [ $# -lt 3 ]; then
        sed -n '2,20p' "$0" >&2
        exit 2
    fi
    dest=$(realpath "$1")
    harness=$(realpath "$2")
    forms=$(realpath "$3")
    shift 3
    steps=${*:-$ALL_STEPS}
    podman=${PODMAN:-podman}
    mkdir -p "$dest"
    here=$(cd "$(dirname "$0")" && pwd)
    # The builder: Ubuntu 24.04 (the jobs' glibc) with what the steps run.
    # It is a build tool only; jobs never run it.
    if ! $podman image exists "$BUILDER"; then
        printf '%s\n' 'FROM docker.io/library/ubuntu:24.04' \
            'ENV DEBIAN_FRONTEND=noninteractive' \
            'RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates python3 cmake ninja-build git zstd xz-utils curl libc6-dev dpkg-dev' \
            | $podman build --cpu-period 100000 --cpu-quota $(( ${CPUS:-4} * 100000 )) -t "$BUILDER" -f - "$here"
    fi
    # The musl sysroots come from Alpine's latest stable release through apk in
    # Alpine's own image, which verifies every package against the keys it ships.
    case " $steps " in *" musl "*)
        for arch in x86_64 aarch64; do
            if [ ! -f "$dest/sysroots/$arch-linux-musl/usr/lib/crt1.o" ]; then
                mkdir -p "$dest/sysroots/$arch-linux-musl"
                $podman run --rm -v "$dest/sysroots:/out" docker.io/library/alpine:latest sh -c \
                    "apk add --root /out/$arch-linux-musl --arch $arch --initdb --no-scripts --no-cache \
                         --keys-dir /usr/share/apk/keys/$arch --repositories-file /etc/apk/repositories musl-dev linux-headers >/dev/null \
                     && apk info --root /out/$arch-linux-musl -v 2>/dev/null | sort > /out/.apk-$arch.txt \
                     && cat /etc/alpine-release > /out/.alpine-release"
                mv "$dest/sysroots/.apk-$arch.txt" "$dest/.apk-$arch.txt"
            fi
        done ;;
    esac
    archives=()
    if [ -n "${FREEBSD_ARCHIVES:-}" ]; then
        archives=(-v "$(realpath "$FREEBSD_ARCHIVES"):/freebsd-archives:ro")
    fi
    exec $podman run --rm --cpus "${CPUS:-4}" --network host \
        -v "$dest:$MOUNT" -v "$harness:/src/template_harness:ro" -v "$forms:/src/gui_forms:ro" \
        -v "$here/toolchain-volume.sh:/toolchain-volume.sh:ro" "${archives[@]}" -e JOBS="$JOBS" \
        "$BUILDER" bash /toolchain-volume.sh --inside $steps
fi

# --------------------------------------------------------- builder side
TH=/src/template_harness
GF=/src/gui_forms
WORK=/tmp/work
mkdir -p "$WORK"
log() { printf '\n== %s\n' "$*"; }
llvm_prefix() { python3 "$TH/harness/linux_llvm.py" path --arch x64 --cache "$MOUNT/llvm" 2>/dev/null; }
export PATH="$MOUNT/llvm-23/bin:$PATH"

# Fetch Ubuntu 24.04 packages for an architecture through apt (signed lists),
# into $WORK/debs/<arch>, and record name, version and SHA-256.
apt_ready=0
fetch_debs() {
    local arch=$1
    shift
    if [ "$apt_ready" = 0 ]; then
        dpkg --add-architecture arm64
        # arm64 comes from ports.ubuntu.com; the main archive stays amd64.
        sed -i 's/^Types: deb$/Types: deb\nArchitectures: amd64/' /etc/apt/sources.list.d/ubuntu.sources
        printf '%s\n' 'Types: deb' 'URIs: http://ports.ubuntu.com/ubuntu-ports' \
            'Suites: noble noble-updates noble-security' 'Components: main universe' \
            'Architectures: arm64' 'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg' \
            > /etc/apt/sources.list.d/ports.sources
        apt-get update -qq
        apt_ready=1
    fi
    mkdir -p "$WORK/debs/$arch"
    (cd "$WORK/debs/$arch" && apt-get download -qq "${@/%/:$arch}")
    (cd "$WORK/debs/$arch" && sha256sum ./*.deb) >> "$MOUNT/.debs-$arch.sha256"
}

step_llvm() {
    log "llvm: LLVM $LLVM_VERSION release archive (toolchain.lock [linux_llvm.\"x64\"]), trimmed by linux_llvm.py"
    local prefix
    prefix=$(python3 "$TH/harness/linux_llvm.py" path --arch x64 --cache "$MOUNT/llvm" --download "$WORK")
    ln -sfn "llvm/$(basename "$prefix")" "$MOUNT/llvm-23"
    "$MOUNT/llvm-23/bin/llvm-config" --targets-built
}

step_gcc() {
    log "gcc: Ubuntu 24.04's GCC 13 runtime (libgcc-13-dev, libstdc++-13-dev), no compiler"
    local root="$MOUNT/gcc/x86_64-linux-gnu"
    if [ -f "$root/usr/lib/gcc/x86_64-linux-gnu/13/crtbeginS.o" ]; then echo kept; return; fi
    fetch_debs amd64 libgcc-13-dev libstdc++-13-dev
    rm -rf "$WORK/x" && mkdir -p "$WORK/x"
    for deb in "$WORK"/debs/amd64/libgcc-13-dev_*.deb "$WORK"/debs/amd64/libstdc++-13-dev_*.deb; do
        dpkg-deb -x "$deb" "$WORK/x"
    done
    local gcc="$WORK/x/usr/lib/gcc/x86_64-linux-gnu/13"
    mkdir -p "$root/usr/lib/gcc/x86_64-linux-gnu/13" "$root/usr/include"
    # The pieces clang's link and libstdc++ compile read. Left out: GCC's own
    # sanitizer, OpenMP, ITM, quadmath and offload runtimes (clang uses its own
    # compiler-rt), whose links point at runtime packages the image lacks.
    cp -a "$gcc"/crt*.o "$gcc"/libgcc.a "$gcc"/libgcc_eh.a "$gcc"/libgcc_s.so "$gcc"/libgcov.a \
          "$gcc"/libstdc++.a "$gcc"/libstdc++fs.a "$gcc"/libsupc++.a "$gcc"/libstdc++exp.a \
          "$root/usr/lib/gcc/x86_64-linux-gnu/13/" 2>/dev/null || true
    # libstdc++.so names the image's libstdc++6 (Ubuntu 24.04's runtime, newer than the headers).
    ln -sfn /usr/lib/x86_64-linux-gnu/libstdc++.so.6 "$root/usr/lib/gcc/x86_64-linux-gnu/13/libstdc++.so"
    cp -a "$WORK/x/usr/include/c++" "$root/usr/include/"
    mkdir -p "$root/usr/include/x86_64-linux-gnu"
    cp -a "$WORK/x/usr/include/x86_64-linux-gnu/c++" "$root/usr/include/x86_64-linux-gnu/"
    mkdir -p "$root/usr/share/doc"
    cp -a "$WORK/x/usr/share/doc/libgcc-13-dev" "$WORK/x/usr/share/doc/libstdc++-13-dev" "$root/usr/share/doc/" 2>/dev/null || true
    find "$root/usr/share/doc" -type f ! -name copyright -delete
    ls "$root/usr/lib/gcc/x86_64-linux-gnu/13/"
}

step_sysroot_arm64() {
    log "sysroot-arm64: Ubuntu 24.04 arm64 glibc 2.39 C sysroot (ports.ubuntu.com)"
    local root="$MOUNT/sysroots/aarch64-linux-gnu"
    if [ -f "$root/usr/lib/aarch64-linux-gnu/crt1.o" ]; then echo kept; return; fi
    fetch_debs arm64 libc6 libc6-dev linux-libc-dev libgcc-s1 libgcc-13-dev libstdc++6 libstdc++-13-dev \
        libcrypt1 libcrypt-dev
    rm -rf "$root" && mkdir -p "$root"
    for deb in "$WORK"/debs/arm64/*.deb; do
        dpkg-deb -x "$deb" "$root"
    done
    # Binaries the sysroot never runs, documentation and the GCC runtimes clang does not use.
    rm -rf "$root"/usr/share/man "$root"/usr/share/info "$root"/usr/share/lintian "$root"/usr/bin "$root"/usr/sbin \
           "$root"/sbin "$root"/usr/libexec "$root"/etc "$root"/usr/lib/aarch64-linux-gnu/gconv \
           "$root"/usr/share/locale "$root"/usr/share/i18n
    find "$root/usr/share/doc" -type f ! -name copyright -delete 2>/dev/null || true
    (cd "$root/usr/lib/gcc/aarch64-linux-gnu/13" && rm -f libasan* libhwasan* liblsan* libtsan* libubsan* libgomp* \
        libitm* libatomic* libquadmath* crtoffload* libbacktrace.a libcc1* && rm -rf include/sanitizer plugin 2>/dev/null) || true
    # Ubuntu's merged /usr: the loader and libraries are found through /lib.
    [ -e "$root/lib" ] || ln -s usr/lib "$root/lib"
    du -sh "$root"
}

# clang loads <triple>.cfg and <driver>.cfg from its own (real) bin directory
# (LLVM 16 and later). <CFGDIR> is that directory, so every path stays
# relative to the volume: bin -> prefix -> llvm -> the volume's root.
step_configs() {
    log "configs: clang configuration files (lld by default, GCC runtime and sysroots by target)"
    local prefix bin
    prefix=$(llvm_prefix)
    bin="$prefix/bin"
    local top='<CFGDIR>/../../..'
    printf '%s\n' '# GUI.Forms CI toolchain volume: link with lld from this release (no binutils ld).' \
        '-fuse-ld=lld' > "$bin/clang.cfg"
    cp "$bin/clang.cfg" "$bin/clang++.cfg"
    cp "$bin/clang.cfg" "$bin/clang-cpp.cfg"
    # Native x86-64 needs no file here: the image links Ubuntu's GCC install
    # directory (/usr/lib/gcc/x86_64-linux-gnu/13) and libstdc++'s headers to
    # gcc/ below, where clang finds them by itself, whichever LLVM prefix a job
    # links /usr/lib/llvm-23 to.
    rm -f "$bin/x86_64-unknown-linux-gnu.cfg"
    printf '%s\n' '# Linux arm64, glibc 2.39: the Ubuntu 24.04 arm64 sysroot (its own libgcc and libstdc++ 13).' \
        "--sysroot=$top/sysroots/aarch64-linux-gnu" > "$bin/aarch64-unknown-linux-gnu.cfg"
    local arch
    for arch in x86_64 aarch64; do
        printf '%s\n' "# Linux $arch, musl: Alpine's musl sysroot, compiler-rt and no GCC runtime." \
            "--sysroot=$top/sysroots/$arch-linux-musl" "-resource-dir=$top/clang-resource" \
            '--rtlib=compiler-rt' '--unwindlib=none' > "$bin/$arch-unknown-linux-musl.cfg"
    done
    # The stamp's tree digest covers every file of the prefix: recompute it with
    # linux_llvm.py's own function, and record what was added.
    python3 - "$prefix" "$TH/harness" <<'PY'
import json, sys
from pathlib import Path
prefix, harness = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, harness)
import linux_llvm
stamp = prefix / linux_llvm.STAMP
record = json.loads(stamp.read_text())
record['volume_additions'] = sorted(p.relative_to(prefix).as_posix() for p in (prefix / 'bin').glob('*.cfg'))
record['tree'] = linux_llvm.tree_digest(prefix)
stamp.write_text(json.dumps(record, indent=2) + '\n')
print('stamp tree', record['tree'][:16], 'with', ', '.join(record['volume_additions']))
PY
}

step_compat() {
    log "compat: binutils and cc names for LLVM's tools"
    mkdir -p "$MOUNT/bin"
    local name target
    # LLVM's tools take the binutils behaviour from the name they run under.
    for pair in ar:llvm-ar ranlib:llvm-ranlib nm:llvm-nm objdump:llvm-objdump objcopy:llvm-objcopy \
                strip:llvm-strip readelf:llvm-readelf c++filt:llvm-cxxfilt ld:ld.lld ld.lld:ld.lld \
                cc:clang c++:clang++ addr2line:llvm-symbolizer; do
        name=${pair%%:*}
        target=${pair#*:}
        ln -sfn "../llvm-23/bin/$target" "$MOUNT/bin/$name"
    done
    ls -l "$MOUNT/bin" | tail -n +2 | awk '{print $9, $10, $11}'
}

step_runtimes() {
    log "runtimes: the published glibc runtimes toolchain.lock pins (pinned_runtime.py)"
    local directory
    for directory in llvm-$LLVM_VERSION-linux-x86_64-glibc llvm-$LLVM_VERSION-linux-aarch64-glibc; do
        if [ -f "$MOUNT/runtimes/$directory/runtime-manifest.json" ]; then echo "$directory kept"; continue; fi
        python3 "$TH/harness/pinned_runtime.py" install --directory "$directory" \
            --prefix "$MOUNT/runtimes/$directory" --cache "$WORK/runtime-cache"
    done
}

llvm_source() {
    local archive="$WORK/llvm-project-$LLVM_VERSION.src.tar.xz"
    if [ ! -d "$WORK/llvm-project-$LLVM_VERSION.src" ]; then
        curl -fsSL -o "$archive" \
            "https://github.com/llvm/llvm-project/releases/download/llvmorg-$LLVM_VERSION/llvm-project-$LLVM_VERSION.src.tar.xz"
        echo "$LLVM_SOURCE_SHA256  $archive" | sha256sum -c - >&2
        tar -xf "$archive" -C "$WORK" "llvm-project-$LLVM_VERSION.src/"{runtimes,cmake,libcxx,libcxxabi,libunwind,llvm/cmake,llvm/utils,libc,compiler-rt,third-party}
        rm -f "$archive"
    fi
    echo "$WORK/llvm-project-$LLVM_VERSION.src"
}

step_musl() {
    log "musl: Alpine musl sysroots, compiler-rt builtins and crt, and the recipe's static runtimes"
    local prefix source arch triple
    prefix=$(llvm_prefix)
    # clang's resource directory for the musl targets: the archive's own, by link,
    # plus lib/<triple>/ for each musl target.
    local res="$MOUNT/clang-resource"
    mkdir -p "$res/lib"
    ln -sfn "../llvm-23/lib/clang/23/include" "$res/include"
    [ -e "$prefix/lib/clang/23/share" ] && ln -sfn "../llvm-23/lib/clang/23/share" "$res/share"
    ln -sfn "../../llvm-23/lib/clang/23/lib/x86_64-unknown-linux-gnu" "$res/lib/x86_64-unknown-linux-gnu"
    for arch in x86_64 aarch64; do
        local root="$MOUNT/sysroots/$arch-linux-musl"
        if [ ! -f "$root/usr/lib/crt1.o" ]; then
            echo "no musl sysroot at $root: the host side fetches it (step musl)" >&2
            exit 1
        fi
        rm -rf "$root"/etc "$root"/var "$root"/bin "$root"/sbin "$root"/usr/bin "$root"/usr/sbin "$root"/lib/apk \
               "$root"/usr/share "$root"/dev "$root"/proc "$root"/run "$root"/sys "$root"/tmp "$root"/home \
               "$root"/root "$root"/media "$root"/mnt "$root"/opt "$root"/srv
    done
    source=$(llvm_source)
    for arch in x86_64 aarch64; do
        triple=$arch-unknown-linux-musl
        if [ ! -f "$res/lib/$triple/libclang_rt.builtins.a" ]; then
            rm -rf "$WORK/crt-$arch"
            cmake -S "$source/compiler-rt" -B "$WORK/crt-$arch" -G Ninja -DCMAKE_BUILD_TYPE=Release \
                -DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=$arch \
                -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DCMAKE_ASM_COMPILER=clang \
                -DCMAKE_C_COMPILER_TARGET=$triple -DCMAKE_CXX_COMPILER_TARGET=$triple -DCMAKE_ASM_COMPILER_TARGET=$triple \
                -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY -DCMAKE_AR="$prefix/bin/llvm-ar" \
                -DCMAKE_RANLIB="$prefix/bin/llvm-ranlib" -DCMAKE_NM="$prefix/bin/llvm-nm" \
                -DLLVM_ENABLE_PER_TARGET_RUNTIME_DIR=ON -DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON \
                -DCOMPILER_RT_BUILD_BUILTINS=ON -DCOMPILER_RT_BUILD_CRT=ON \
                -DCOMPILER_RT_BUILD_SANITIZERS=OFF -DCOMPILER_RT_BUILD_XRAY=OFF -DCOMPILER_RT_BUILD_LIBFUZZER=OFF \
                -DCOMPILER_RT_BUILD_PROFILE=OFF -DCOMPILER_RT_BUILD_MEMPROF=OFF -DCOMPILER_RT_BUILD_ORC=OFF \
                -DCOMPILER_RT_BUILD_GWP_ASAN=OFF -DCOMPILER_RT_BUILD_CTX_PROFILE=OFF \
                -DCOMPILER_RT_INSTALL_PATH="$WORK/crt-install-$arch" > "$WORK/crt-$arch.log"
            ninja -C "$WORK/crt-$arch" -j "$JOBS" install >> "$WORK/crt-$arch.log"
            mkdir -p "$res/lib/$triple"
            cp -a "$WORK/crt-install-$arch/lib/$triple/." "$res/lib/$triple/"
        fi
        ls "$res/lib/$triple"
        local directory=llvm-$LLVM_VERSION-linux-$arch-musl
        local out="$MOUNT/runtimes/$directory"
        if [ ! -f "$out/runtime-manifest.json" ]; then
            rm -rf "$WORK/rt-$arch" "$out"
            # runtime_recipe.py's musl options (what build_linux_runtimes.py builds on a
            # musl host), cross: the target and its configuration file give the sysroot.
            mapfile -t options < <(python3 -c "import sys; sys.path.insert(0, '$TH/harness'); import runtime_recipe; print('\n'.join(runtime_recipe.linux_options('musl')))")
            cmake -S "$source/runtimes" -B "$WORK/rt-$arch" -DCMAKE_INSTALL_PREFIX="$out" "${options[@]}" \
                -DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=$arch \
                -DCMAKE_C_COMPILER_TARGET=$triple -DCMAKE_CXX_COMPILER_TARGET=$triple -DCMAKE_ASM_COMPILER_TARGET=$triple \
                -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY -DCMAKE_AR="$prefix/bin/llvm-ar" \
                -DCMAKE_RANLIB="$prefix/bin/llvm-ranlib" -DCMAKE_NM="$prefix/bin/llvm-nm" > "$WORK/rt-$arch.log"
            ninja -C "$WORK/rt-$arch" -j "$JOBS" install >> "$WORK/rt-$arch.log"
            mkdir -p "$out/share/licenses/llvm-runtimes"
            for component in libcxx libcxxabi libunwind libc; do
                cp "$source/$component/LICENSE.TXT" "$out/share/licenses/llvm-runtimes/$component-LICENSE.TXT"
            done
            python3 - "$out" "$TH/harness" "$arch" <<'PY'
import json, sys
from pathlib import Path
out, harness, arch = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
sys.path.insert(0, harness)
import linux_runtime_manifest
receipt = linux_runtime_manifest.description(out, 'musl')
receipt['architecture'] = arch
receipt['built_by'] = 'toolchain-volume.sh (cross, runtime_recipe.linux_options("musl"))'
(out / 'runtime-manifest.json').write_text(json.dumps(receipt, indent=2) + '\n')
PY
        fi
    done
}

step_windows() {
    log "windows: STXlib's own runtime and libc++ for x86_64- and aarch64-pc-windows-msvc (own_runtime.py, cross)"
    local arch
    # own_runtime.py reads gui_forms' stx.lock and its recipe files; it fetches STXlib
    # at the pinned commit and the LLVM source, and needs only clang and lld-link.
    # Keyed by own_runtime.py's own key (the STXlib commit stx pins, the LLVM
    # source and its recipe files), not by toolchain.lock: windows/<arch>-<key>,
    # with windows/<arch> naming the newest. A job whose gui_forms has the same
    # key finds the stamp current and reuses it read-only.
    for arch in x64 arm64; do
        local key
        key=$(python3 "$GF/tools/own_runtime.py" key --arch "$arch" | sed -n 's/.*: \([0-9a-f]\{64\}\)$/\1/p')
        local out="$MOUNT/windows/$arch-${key:0:16}"
        if [ -d "$MOUNT/windows/$arch" ] && [ ! -L "$MOUNT/windows/$arch" ]; then
            mv "$MOUNT/windows/$arch" "$out"   # an unkeyed earlier run
        fi
        ln -sfn "$arch-${key:0:16}" "$MOUNT/windows/$arch"
        python3 "$GF/tools/own_runtime.py" build --arch "$arch" --out "$MOUNT/windows/$arch" --jobs "$JOBS" \
            | tail -6
        rm -rf "$out/stxlib/.git" "$out/logs"
    done
    mkdir -p "$MOUNT/macos"
    printf '%s\n' 'Reserved for the macOS targets (arm64 first): the patched ld64.lld toolchain.lock pins,' \
        'the llvm-23.1.7-macos14 runtime and an SDK, once the owner rules how the SDK is obtained.' \
        > "$MOUNT/macos/README"
}

# FreeBSD 15.2's base for each FreeBSD cross target, from the pinned files
# (harness/freebsd_sysroot.py checks size and SHA-256 and unpacks only lib,
# usr/include and usr/lib, links kept inside). A stamped sysroot is kept.
step_freebsd() {
    log "freebsd: FreeBSD sysroots (toolchain.lock [freebsd_sysroot.*]) and their libc++ 23 runtimes"
    local arch asset
    if [ ! -d /freebsd-archives ]; then
        echo "freebsd skipped: FREEBSD_ARCHIVES not given"
        return 0
    fi
    for arch in arm64 x64; do
        asset=$(python3 "$TH/harness/freebsd_sysroot.py" source --arch "$arch")
        asset=${asset##*/}
        python3 "$TH/harness/freebsd_sysroot.py" path --arch "$arch" --root "$MOUNT/targets" \
            --archive "/freebsd-archives/$asset"
    done
    # libc++ 23 for each FreeBSD target (harness/build_freebsd_runtimes.py: the
    # Linux recipe's static archives, cross-built against the sysroot above); a
    # runtime whose manifest names the current recipe digest is kept.
    local source directory digest out
    source=$(llvm_source)
    for arch in arm64 x64; do
        directory=$(python3 -c "import sys; sys.path.insert(0, '$TH/harness'); import runtime_recipe; print(runtime_recipe.freebsd_directory('$arch'))")
        digest=$(python3 "$TH/harness/runtime_recipe.py" digest --directory "$directory")
        out="$MOUNT/runtimes/$directory"
        if [ -f "$out/runtime-manifest.json" ] && grep -q "\"recipe_digest\": \"$digest\"" "$out/runtime-manifest.json"; then
            echo "freebsd: $directory current ($digest)"
            continue
        fi
        GF_TOOLCHAIN=$MOUNT python3 "$TH/harness/build_freebsd_runtimes.py" --arch "$arch" --source "$source" \
            --work "$WORK" --prefix "$out" --sysroot "$MOUNT/targets/freebsd-$arch/sysroot" --jobs "$JOBS" \
            > "$WORK/rt-freebsd-$arch.log" 2>&1 || { tail -40 "$WORK/rt-freebsd-$arch.log" >&2; return 1; }
    done
}

step_manifest() {
    log "manifest: VOLUME.json"
    python3 - "$MOUNT" "$TH" <<'PY'
import hashlib, json, os, subprocess, sys
from pathlib import Path
mount, harness = Path(sys.argv[1]), Path(sys.argv[2])
def size(path):
    total = 0
    for root, dirs, files in os.walk(path):
        for name in files:
            p = os.path.join(root, name)
            if not os.path.islink(p):
                total += os.lstat(p).st_size
    return total
parts = {}
for part in ['llvm', 'gcc', 'bin', 'sysroots/aarch64-linux-gnu', 'sysroots/x86_64-linux-musl',
             'sysroots/aarch64-linux-musl', 'clang-resource', 'runtimes', 'windows/x64', 'windows/arm64',
             'targets/freebsd-arm64', 'targets/freebsd-x64', 'macos']:
    if (mount / part).exists():
        parts[part] = size(mount / part)
for runtime in sorted((mount / 'runtimes').glob('*')):
    parts['runtimes/' + runtime.name] = size(runtime)
lock = harness / 'harness/toolchain.lock'
record = {
    'schema': 1,
    'toolchain_lock_sha256': hashlib.sha256(lock.read_bytes()).hexdigest(),
    'template_harness': subprocess.run(['git', '-C', str(harness), 'rev-parse', 'HEAD'], capture_output=True,
                                       text=True).stdout.strip() or 'unknown',
    'llvm_prefix': os.readlink(mount / 'llvm-23'),
    'bytes': parts,
    'total_bytes': size(mount),
    'debs': {arch: (mount / f'.debs-{arch}.sha256').read_text().split('\n')
             for arch in ('amd64', 'arm64') if (mount / f'.debs-{arch}.sha256').exists()},
    'apks': {arch: (mount / f'.apk-{arch}.txt').read_text().split()
             for arch in ('x86_64', 'aarch64') if (mount / f'.apk-{arch}.txt').exists()},
}
(mount / 'VOLUME.json').write_text(json.dumps(record, indent=2) + '\n')
for part, n in parts.items():
    print(f'{n / 2**20:9.1f} MiB  {part}')
print(f'{record["total_bytes"] / 2**20:9.1f} MiB  total')
PY
}

for step in "$@"; do
    case $step in
        llvm) step_llvm ;;
        gcc) step_gcc ;;
        sysroot-arm64) step_sysroot_arm64 ;;
        configs) step_configs ;;
        compat) step_compat ;;
        runtimes) step_runtimes ;;
        musl) step_musl ;;
        windows) step_windows ;;
        freebsd) step_freebsd ;;
        manifest) step_manifest ;;
        *) echo "unknown step $step (steps: $ALL_STEPS)" >&2; exit 2 ;;
    esac
done
