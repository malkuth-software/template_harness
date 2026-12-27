# SushiStyle

House coding rules for C and C++, written as tested clang AST matchers and
regular expressions. After every `Edit` or `Write` of a C or C++ file,
SushiStyle checks the file and, when it finds something new, adds a short
note to Claude's context (not a denial). The same rules run as a hard gate
with `check --gate`.

Regex-tier rules run locally. Clang-tier rules run `clang-query` on a build
host you name, over SSH, never on the machine hosting Claude unless you set
`allow_local_clang: true`. With no host configured the clang tier is off.

Source: `claude/plugins/sushistyle/` (README, `scripts/sushistyle.py`,
`rules/`, `skills/author-rule`, `skills/style-check`).

## Install

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushistyle@fransushi
```

`new_app` enables it and writes `.sushi/sushistyle.json`, which reads the
harness's house rule pack:

```json
{"rule_packs": ["../template_harness/claude/rules/house.json"]}
```

## Start it

The hook runs by itself once the plugin is enabled. For a full check, use
the `style-check` skill, or run the script:

```sh
python3 <plugin>/scripts/sushistyle.py test-rules             # prove every rule against its fixtures
python3 <plugin>/scripts/sushistyle.py check --all FILE...    # list every finding
python3 <plugin>/scripts/sushistyle.py check --gate FILE...   # exit 1 on an error-level finding
```

To add a rule, use the `author-rule` skill: it turns a rule you describe
into a matcher with a fail and a pass fixture and registers it in a pack.

## Configure

`~/.sushi/sushistyle.json` (per machine: the build host, `clang_query`,
`path_map`), then `<project>/.sushi/sushistyle.json`; `$SUSHISTYLE_CONFIG`
replaces both.

```json
{
  "rule_packs": ["../template_harness/claude/rules/house.json"],
  "remote": {
    "host": "<build-host>",
    "clang_query": "<path to clang-query on the host>",
    "args": ["-std=c++23"],
    "include_dirs": ["include", "src"],
    "path_map": [{"local": "<local workspace prefix>", "remote": "<host workspace prefix>"}],
    "max_load_fraction": 0.7,
    "slots": 1,
    "timeout_s": 25
  }
}
```

The host needs SSH key access (BatchMode) and LLVM's `clang-query`. A
per-line exception is `// sushi-allow: <rule-id> <reason>` at the end of the
line or on the line above.

## The house rule pack

`claude/rules/house.json` holds the mechanical part of the house style.
Each rule cites its house-style section and has a fail and a pass fixture in
`claude/rules/fixtures/`; `harness/test_fransushi.py` checks the citations
and fixtures. Its rules include `HS-auto`, `HS-trailing-return`,
`HS-lambda`, `HS-switch-default`, `HS-switch-enum-coverage`, `HS-arrow`,
`HS-structured-binding`, `HS-std-any`, `HS-defaulted-comparison`,
`HS-ranges`, `HS-coroutine`, `HS-decltype-expression`, `HS-objc-block`,
`HS-uninit-local`, `HS-vague-name` and `HS-function-object`.

A rule with `paths` (globs relative to the project root) checks only the
files they match. `HS-function-object` has `["include/stxlib/*.hpp"]`:
every public free function of STXlib is a function object (owner,
2026-12-13: STXlib's names win over std's when used unqualified; STXlib's
`include/stxlib/prefer.hpp` and `docs/CODE_STYLE_APPENDIX.md` A5).
