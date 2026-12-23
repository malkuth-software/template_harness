# Setting up the build host

The in-house path has one build host: it builds the tapeouts for every
target and every application over them ([One tapeout for every
application](adopting.md#one-tapeout-for-every-application)). This page takes
an empty Linux x86-64 host to the point where one command builds an
application for all four targets:

```sh
python3 /src/plan-paint/scripts/build_in_house.py
```

The paths below are the example configuration's
([`tapeout.example.toml`](tapeout.example.toml)); any others do, once the
configuration names them. A build downloads nothing: everything a tapeout's
key names is put in place here, once.

## 1. The clones

The four sources and the application, side by side. A build fetches only
from these clones, so they must hold the commits the application's pin
leads to (`git -C <clone> fetch` when a pin moves).

```sh
mkdir -p /src && cd /src
for name in gui_forms stx stxlib template_harness plan-paint; do
    git clone https://github.com/malkuth-software/$name.git
done
```

The application's script finds `tapeout_app.py` in the `template_harness`
checkout beside it (or the folder `HARNESS_TAPEOUT_TOOLS` names), so that
checkout must hold a harness with this path.

## 2. The compiler

The project's own LLVM package, which carries `toolchain.json` with its
release and patch set:

```sh
python3 /src/template_harness/harness/pinned_toolchain.py published
python3 /src/template_harness/harness/pinned_toolchain.py path --cache /opt/toolchain
```

`path` prints the unpacked package; `[toolchain] llvm` names it. Unpacking
needs the `zstd` program. While `published` exits with 3 (the host's table in
`harness/toolchain.lock` is `PLACEHOLDER`), there is no package to fetch, and
`llvm` names a package unpacked by hand. A compiler without `toolchain.json`
is refused, because its patch set is part of the key.

## 3. LLVM's source

The macOS and Windows C++ runtimes are built from LLVM's release source;
`[toolchain] llvm_source` names the archive. The release is the compiler's:

```sh
curl -L -o /opt/llvm-project-23.1.7.src.tar.xz \
    https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.7/llvm-project-23.1.7.src.tar.xz
```

## 4. The Linux sysroots and runtimes

Each Linux target needs a sysroot and the pinned C++ runtime. The runtimes
are published, pinned in `harness/toolchain.lock`, and installed by name for
either architecture:

```sh
cd /src/template_harness
python3 -B harness/pinned_runtime.py install --directory llvm-23.1.7-linux-x86_64-glibc --prefix /opt/runtimes/linux-x64
python3 -B harness/pinned_runtime.py install --directory llvm-23.1.7-linux-aarch64-glibc --prefix /opt/runtimes/linux-arm64
```

The host's C library must be glibc 2.39 or newer, which the pins require.

`harness/linux_sysroot.py` copies the headers and link libraries of the
system it runs on, with `sysroot.json` naming their packages, into one
archive. It is run on a Debian or Ubuntu system of the target's architecture
with the development packages GUI.Forms links installed: a container of the
CI image, for arm64 under QEMU:

```sh
python3 harness/linux_sysroot.py /tmp/sysroot-linux-x64.tar.gz          # on an x86-64 system
python3 harness/linux_sysroot.py /tmp/sysroot-linux-arm64.tar.gz        # on an arm64 system
mkdir -p /opt/sysroots/linux-x64 /opt/sysroots/linux-arm64
tar -xzf /tmp/sysroot-linux-x64.tar.gz -C /opt/sysroots/linux-x64
tar -xzf /tmp/sysroot-linux-arm64.tar.gz -C /opt/sysroots/linux-arm64
```

The sysroot's package list is part of a Linux tapeout's key, so a new
sysroot builds the Linux tapeouts again, in a folder of their own.

## 5. The configuration

```sh
mkdir -p ~/.config/template_harness
cp /src/template_harness/docs/tapeout.example.toml ~/.config/template_harness/tapeout.toml
```

Then set `host`, `[cache] path`, the four `[sources]`, `[toolchain] llvm`
and `llvm_source`, and each Linux target's `sysroot` and `runtime` to the
paths above. `python3 /src/template_harness/harness/tapeout.py status --app
/src/plan-paint` reads it and names anything a key cannot be made of.

## Building

```sh
python3 /src/plan-paint/scripts/build_in_house.py
```

For each target in turn, with every processor: the tapeout at the
application's pin is taken from the cache, or built in its kept folder,
which compiles only what changed since its last build; then the application
is built and packaged into `dist/<target>`. A target that cannot be built,
for want of an input or for an error, is named, and the others go on; the
command then fails, naming them. `--target T` builds one.
