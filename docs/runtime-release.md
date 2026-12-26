# The published LLVM runtimes

The harness's C++ runtime (libc++, libc++abi and libunwind of LLVM 23.1.7:
static and hermetic, for a macOS 14 minimum on macOS, static and position
independent on Linux) takes ten to twenty minutes to build cold. A cold
build in CI ran past the runtime job's 20 minutes on macOS (2026-12-02), and
an evicted Actions cache made every run cold. So, as with the patched
`ld64.lld` ([The patched macOS linker](patched-linker.md)), the runtimes are
built once, published as checksum-pinned release assets, and fetched:

- `harness/toolchain.lock` pins one release asset per runtime directory,
  in a `[runtime."<directory>"]` table (fields below);
- `harness/pinned_runtime.py install` fetches it (`gh`, else plain HTTPS
  from the public release), checks it against the lock's `sha256` and the
  release's `SHA256SUMS`, unpacks it, checks the payload against its
  `runtime-manifest.json` and writes `runtime-release.json` beside it; the
  manifest check (`macos_runtime_manifest.py`, `linux_runtime_manifest.py`)
  then checks the payload and the target, and a compiler of the same
  release, but not the publisher's compiler binary or SDK;
- CI's runtime jobs (`harness-native.yml`, `harness-state-machines.yml`,
  `bootstrap.yml`) fetch it on a cache miss and save it under a key that
  names the asset; `restore_local.py runtime` fetches it on a developer's
  machine.

While the lock pins no runtime for a directory, the runtime jobs build it as
before and say so (a "Runtime not pinned" warning); nothing falls back
silently, and a pin that cannot be used (a wrong checksum, another recipe, a
C library older than the publisher's) fails the job.

## What names a runtime

`harness/runtime_recipe.py` holds the runtimes build's options and hashes
only what goes into a runtime: the LLVM release and its source archive's
SHA-256, the options, the target (macOS 14.0 arm64; one Linux architecture
and C library), the compiler release (the build scripts refuse a clang of
another release), and `RECIPE_REVISION`, raised by hand when a build script
changes the payload other than through the options. A pin records that
digest as `recipe`; when the harness's recipe changes, the pin is refused
until a release for the new recipe is published and pinned. Nothing else
(the scripts' comments, the rest of the harness, the linker a product pins)
moves the cache key. Linux keys an unpinned build by the host's C library
version too; a published Linux runtime records the version it was built on
(`c_library_version`), and a host must have it or a newer one.

## The lock fields

```toml
[runtime."llvm-23.1.7-macos14"]
repository = "malkuth-software/toolchain-cache"
tag = "<the release tag>"
asset = "llvm-23.1.7-macos14-arm64.tar.xz"
sha256 = "<SHA-256 of the asset>"
recipe = "<runtime_recipe.py digest --directory llvm-23.1.7-macos14>"
```

A Linux table adds `c_library_version`. `pinned_runtime.py pack` prints the
table for an asset it packs.

## Publishing a release

The runtimes CI uses: `llvm-23.1.7-macos14` (macOS arm64),
`llvm-23.1.7-linux-x86_64-glibc` and `llvm-23.1.7-linux-aarch64-glibc`
(Ubuntu 24.04, glibc 2.39). The Linux ones are built on a host of their own
kind, with clang 23.1.7. The macOS one is built on the Linux build host from
STXlib's generated declarations, at `harness/toolchain.lock`'s
`[macos_declarations]` commit (`harness/build_declared_macos_runtimes.py`;
owner ruling, 2026-12-23). That commit is part of its recipe digest; the Mac
recipe (`harness/build_macos_runtimes.py`) has a digest of its own
(`runtime_recipe.MAC_HOST_RECIPE`), serves only the Mac-host proofs, and is
never packed (coordinator ruling, 2026-12-23).
The workflow's `check-macos` job then checks those exact bytes on a Mac and
compiles nothing:

1. Run the `runtime-release` workflow by hand with the tag
   (`llvm-runtimes-23.1.7-rt1`, then `rt2`, ...). It builds each runtime
   with the harness's build script on the runner CI uses for it, checks it,
   and packs it (`pinned_runtime.py pack`: a reproducible `.tar.xz` of the
   directory, owner 0 and time 0). Its `runtime-release-<tag>` artifact
   holds the three assets, one `SHA256SUMS`, and the lock tables.

   Or build one by hand, for example the macOS one on the Linux build host
   with the pinned LLVM 23.1.7 on `PATH`:

   ```sh
   stxlib=$(python3 -B harness/macos_cross.py stxlib --into /tmp/stxlib)
   python3 -B harness/build_declared_macos_runtimes.py --stxlib "$stxlib" --work /tmp/llvm-runtimes \
     --prefix /tmp/toolchain/llvm-23.1.7-macos14 --jobs 8
   python3 -B harness/pinned_runtime.py pack --prefix /tmp/toolchain/llvm-23.1.7-macos14 \
     --output /tmp/release --tag llvm-runtimes-23.1.7-rt2
   ```

   and check the asset on a Mac (`harness/audit_macos_minimum.py` on its
   `lib`), as `check-macos` does.

2. Publish the assets and `SHA256SUMS` as a release of
   `malkuth-software/toolchain-cache` under that tag
   (`gh release create <tag> --repo malkuth-software/toolchain-cache <files>`).
   An asset is never replaced: a new build gets a new tag.
3. Add the printed tables to `harness/toolchain.lock`.

## Published and pending

- `llvm-runtimes-23.1.7-rt1`: `llvm-23.1.7-linux-x86_64-glibc`
  (`7534fdc52a6f5276`) and `llvm-23.1.7-linux-aarch64-glibc`
  (`c14e525fbb5eaffa`), glibc 2.39, pinned in `harness/toolchain.lock`. Its
  `llvm-23.1.7-macos14` was built on a Mac (recipe `36790e530264b286`, now the
  Mac-host recipe's) and is no longer pinned.
- Pending: the declaration-built `llvm-23.1.7-macos14`, from `runtime-release`
  on the Linux build host once the gf1 ld64.lld for linux-x64 is published;
  until it is pinned, `harness-native.yml`'s `runtime` job builds it.

## The next recipe revision

Queued for the next `RECIPE_REVISION` change, which needs a new release
anyway: build the runtimes with `-ffile-prefix-map=<work directory>=.`
(C and C++ flags, and the assembler's), so the archives carry no build-temp
paths. The paths in rt1 are only the build's temporary directories, nothing
personal. Changing the flags now would change the recipe digest and refuse
the published rt1, so it lands with the next runtime revision, together with
whatever else that revision changes.
