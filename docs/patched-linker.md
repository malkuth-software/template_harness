# The patched macOS linker

Every macOS link the harness configures runs one ld64.lld: LLVM 23.1.7's,
with five upstream fixes applied. The harness pins it by checksum in
`harness/toolchain.lock`, fetches it from a public release, and never falls
back to Homebrew's `lld@23`.

## Why

ld64.lld 23.1.7 can write two second-level `__unwind_info` entries at one
function offset: the function's real entry, plus a "no unwind info" entry
(encoding 0) for a label in an object whose `__text` is empty. libunwind's
lookup takes the last entry at an offset. When the empty entry sorts last,
a C++ exception thrown through that function finds no unwind info and the
program terminates. Apple's ld64 never writes such an entry. The format's
documentation does not forbid the pair, but the unwinder's search depends on
there being none.

- Upstream reports:
  [llvm/llvm-project#216154](https://github.com/llvm/llvm-project/issues/216154)
  and [#224949](https://github.com/llvm/llvm-project/issues/224949).
- The fix:
  [llvm/llvm-project PR #225055](https://github.com/llvm/llvm-project/pull/225055).

## What is patched

The build is LLVM 23.1.7's `lld` (`llvmorg-23.1.7`) with five upstream
changes, applied in this order:

- the unwind fix,
  [llvm/llvm-project PR #225055](https://github.com/llvm/llvm-project/pull/225055),
  "[lld-macho] Ignore symbols in empty sections for unwind info". It applies
  ld64's rule: a zero-size code section gets no unwind entry;
- three chained-fixup checks: 83cbe76f112b
  ([#233911](https://github.com/llvm/llvm-project/pull/233911)),
  3bd152ddbb6d ([#234006](https://github.com/llvm/llvm-project/pull/234006))
  and 88d89008c958 ([#233895](https://github.com/llvm/llvm-project/pull/233895));
- coincident alt entries kept with their atom: 1ca4b1fd048e
  ([#224466](https://github.com/llvm/llvm-project/pull/224466)).

The ThinLTO vectorizer change (#182748) is left out, because it changes
generated code. The build's vendor string is `gf1`, so `ld64.lld --version`
prints `gf1 LLD 23.1.7`; the toolchain file reads the `LLD <release>` after
any vendor prefix and checks it against clang's release.

The integrator builds it on the M4 and publishes it as a release asset of
the public repository `malkuth-software/toolchain-cache`, with a
`SHA256SUMS` file. The pinned release is `lld-23.1.7-gf1`: the asset
`lld-23.1.7-gf1-macos-arm64.tar.xz` (SHA-256 `3db42dea…`) holds
`lld-23.1.7-gf1/bin/ld64.lld` (SHA-256 `f77a78f0…`); `ld64.lld --version`
prints "gf1 LLD 23.1.7". `check-lld-macho` passed (380 passed, 4 unsupported).

No-symbol unwind entries (87e5d3898c2d,
[#180009](https://github.com/llvm/llvm-project/pull/180009)) are part of
LLVM 23.1.7 itself.

## How it is used

- `harness/toolchain.lock` `[lld]` records the repository, the tag, the
  asset's name and SHA-256, the path of `ld64.lld` inside the asset (empty
  when the asset is the program itself), and the program's SHA-256.
- A host that links for macOS from elsewhere has a table of its own with the
  same fields, `[lld_host."<host>"]`, and `pinned_lld.py --host <host>` reads
  it. `linux-x64` is the linker of the NUC's macOS cross builds (the NUC
  builds every macOS target in CI, owner ruling 2026-12-23). The integrator
  builds it on the NUC with toolchain-cache's `llvm/23.1.7/lld/build.sh
  linux-x64`, the same five patches, and publishes it under the same tag.
  While its table holds placeholders, every cross build fails; none links
  with a stock `ld64.lld`.
- `harness/pinned_lld.py path` does the following:
  - downloads the asset and `SHA256SUMS` with `gh release download` when
    `gh` is installed and can. Otherwise it downloads them over plain HTTPS
    from the release's download address. No token is needed because the
    release is public: the checksums are the protection, not the transport;
  - checks the asset against the lock, and checks that `SHA256SUMS` agrees;
  - unpacks the asset if it is an archive (prefer `.tar.xz`: `.tar.zst`
    needs Python 3.14), and checks the program;
  - keeps the program at `<workspace>/.toolchain/lld/<sha256>/ld64.lld`
    (`HARNESS_TOOLCHAIN_CACHE` names another cache directory). A cached copy
    is checked again on every use.
- `harness/cmake/llvm.cmake` runs it once per configure on a macOS host
  and links through `-fuse-ld=lld --ld-path=<that file>`.
  `llvm-check-linker.cmake` still refuses a configure whose links would
  run anything else.
- Any failure stops the configure with the tool's message, and nothing falls
  back to another linker. Failures include: no network or no such release,
  a wrong checksum, a changed cache, and a lock holding placeholders.
- `harness/compiler_identity.py` puts the pin (tag and program checksum) in
  the macOS compiler identity, so a new linker starts new compiler caches.
- In CI, `harness-native.yml` does the following on macOS:
  - restores the cache directory from an Actions cache keyed by the asset's
    SHA-256, then runs `pinned_lld.py path` (with the workflow token for
    `gh`, which a public release does not need);
  - after the build, runs `harness/check_unwind_unique.py` over the linked
    binaries (`macos_unwind_paths`, by default the product's checkout). The
    job fails if any `__unwind_info` lists a function offset twice.

## A local build

To link with a build of your own, set `HARNESS_LLD_OVERRIDE` to its
`ld64.lld`. It can be an environment variable or a cache entry; on macOS,
`HARNESS_LLD` is refused. It is used only when its SHA-256 equals the lock's
`program_sha256`. To try a build that differs from the pin, also set
`HARNESS_LLD_UNPINNED=1`. The configure then warns `UNPINNED LINKER`.
Publish nothing linked that way.

## Updating it

1. Build the new `ld64.lld` (another LLVM release, or a revised patch set).
2. Publish it under a new tag. Never replace an asset under an existing tag.
3. Write the tag, the asset's name, both SHA-256 values and the release
   into `harness/toolchain.lock`.
4. Products pick it up when they move their `harness.lock` to that harness
   commit. The new checksum gives a new cache key, so CI downloads it once.

## When it goes away

The patched build is dropped once an LLVM release that products pin ships
these fixes (PR #225055 above all, or an equivalent). At that point:

- remove `[lld]` from `harness/toolchain.lock` and the `pinned_lld.py` call
  from `llvm.cmake`;
- go back to that release's lld beside clang;
- keep `check_unwind_unique.py` in CI, since it costs seconds and catches
  the same fault from any linker.

## See also

GUI.Forms' [Compile anywhere](https://gui-forms.readthedocs.io/en/latest/building/compile-anywhere.html)
page: the goal of building for any target from any host, and where the
pinned toolchain, this linker, the runtimes, Windows and macOS stand.
