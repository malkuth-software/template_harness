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
configuration names them. Everything a tapeout's key names is put in place
here, once, and a build downloads nothing: its git fetches go to the clones
and every other protocol is refused, the macOS and Windows runtimes are built
from the archive of step 3, and the macOS cross route links with the
compiler package's own `ld64.lld` (STXlib's `cmake/macos-from-linux.cmake`
finds it in `STXMAC_LLVM_BIN`). GUI.Forms' `cmake/llvm.cmake`, which runs
`pinned_lld.py` and so may download the patched linker, is the toolchain
file of a native Mac configure only; no tapeout or application build here
reads it. The compiler package's `ld64.lld` therefore must carry the
linker's patch (template_harness `docs/patched-linker.md`) in its patch set.

**Today a new build host cannot be set up from public sources alone:** step
2's Linux compiler package is not published yet.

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

The tapeout itself is built from the pinned commits, never from a working
tree. The application's script is the one exception: it imports
`harness/tapeout_app.py` from the working tree of the `template_harness`
checkout beside it (`/src/template_harness` here), or from the `harness/`
folder that `HARNESS_TAPEOUT_TOOLS` names, as it is checked out and not at
any pin. That checkout must hold a harness with this path; `git -C
/src/template_harness pull` moves it.

## 2. The compiler

The project's own LLVM package, which carries `toolchain.json` with its
release and patch set. A compiler without it is refused, because its patch
set is part of the key.

**The Linux package is not published yet.** `harness/toolchain.lock` holds
`PLACEHOLDER` for `linux-x64-gnu` and `linux-arm64-gnu`, so there is nothing
to fetch, and this step cannot be done from public sources until the package
is published. Once it is:

```sh
python3 /src/template_harness/harness/pinned_toolchain.py published        # exit 0: pinned; 3: not published
ln -s "$(python3 /src/template_harness/harness/pinned_toolchain.py path --cache /opt/toolchain)" /opt/llvm
```

`path` unpacks the package under `/opt/toolchain` (with the `zstd` program)
and prints its folder; `/opt/llvm` names it for the configuration. Keep it in
a folder of its own: a CI runner's toolchain cache removes and unpacks its
packages again whenever their stamp differs, even under a running build.

## 3. LLVM's source

The macOS and Windows C++ runtimes are built from LLVM's release source;
`[toolchain] llvm_source` names the archive. The release is the compiler's:

```sh
curl -L -o /opt/llvm-project-23.1.7.src.tar.xz \
    https://github.com/llvm/llvm-project/releases/download/llvmorg-23.1.7/llvm-project-23.1.7.src.tar.xz
```

GUI.Forms' `tools/own_runtime.py` checks the archive's SHA-256 before it
uses it.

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
