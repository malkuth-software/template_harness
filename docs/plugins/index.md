# FranSushi plugins

FranSushi is a Claude Code plugin marketplace for orchestrated multi-worker
coding. It ships inside template_harness at `claude/`
(`claude/.claude-plugin/marketplace.json`, marketplace name `fransushi`),
and the plugins are developed there, in `claude/plugins/<name>/`, each with
its own tests and a README that discloses every hook, monitor and file it
uses. All eight are MIT.

| Plugin | Version | What it does | Enabled by `new_app` |
|---|---|---|---|
| [SushiBuild](sushibuild.md) | 0.1.1 | Hands a build to a Haiku triage agent; small one-file errors go to a Sonnet fixer | yes |
| [SushiCI](sushici.md) | 0.2.0 | Hands a pull request's CI to a Haiku supervisor that watches it job by job and fixes known small failures | no (the integrator loads it) |
| [SushiComms](sushicomms.md) | 0.1.0 | Typed handoff and question tickets between workers, with a role registry | yes |
| [SushiDelivery](sushidelivery.md) | 0.1.0 | Phone-readable decision reports; optional relay of prompts to your own Telegram bot or ntfy topic | installed, disabled |
| [SushiRice](sushirice.md) | 0.1.0 | Build slots and machine protection | yes |
| [SushiStyle](sushistyle.md) | 0.1.0 | House coding rules as tested clang AST matchers | yes |
| [SushiWrap](sushiwrap.md) | 0.1.0 | Worker records (seats), host-reset deadlines and shutdown checks | yes |
| [Wasabi](wasabi.md) | 0.1.0 | Guard hooks for Bash: shared trees, CRLF staging, downloads, stdin waits | yes |

`claude/rules/house.json` beside them is the harness's single house rule
pack: the mechanical part of the house style, each rule citing its section
and carrying a fail and a pass fixture in `claude/rules/fixtures/`.
SushiStyle reads it.

## Installing from the marketplace

The marketplace manifest is in `claude/`, not at the repository root, so
add the marketplace from a clone:

```text
/plugin marketplace add <path to template_harness>/claude
/plugin install sushibuild@fransushi
```

Install each plugin you want the same way (`sushici@fransushi`,
`wasabi@fransushi`, ...). Start a new session for the new hooks, agents
and monitors to load.

**For a project**, declare the marketplace in the committed
`.claude/settings.json` instead, as `new_app` does, so everyone who opens
the project gets the same plugins at the pinned commit:

```json
{
  "extraKnownMarketplaces": {
    "fransushi": {"source": {"source": "directory", "path": "../template_harness/claude"}}
  },
  "enabledPlugins": {
    "sushibuild@fransushi": true,
    "wasabi@fransushi": true
  }
}
```

The path names the sibling harness checkout, which `lock.py checkout`
keeps at the `harness.lock` commit, so the tools and the plugins move
together. Claude Code reads a project's marketplaces only after you trust
the folder.

**For one session**, without installing, load plugin directories directly:

```sh
claude --plugin-dir <path to template_harness>/claude/plugins/sushibuild
```

## Configuration

Every plugin reads `~/.sushi/<plugin>.json` (per machine: build hosts, tool
paths, path maps, a build wrapper's command), then
`<project>/.sushi/<plugin>.json` (the project wins, key by key). An
environment variable named on each plugin's page replaces both. A
generated app commits its project files under `.sushi/`; keep
machine-specific settings in `~/.sushi/`.

Plugins write their state under `<project>/.sushi/state/` and logs under
`<project>/.sushi/logs/`, which a generated app's `.gitignore` lists. None
of them change your permission settings.

## Checking the plugins

```sh
python3 -B -m unittest discover -s harness -p test_fransushi.py          # every plugin's tests
python3 -I -m unittest discover -s claude/plugins/<name>/tests           # one plugin
claude plugin validate claude                                            # the marketplace
claude plugin validate --profile directory claude/plugins/<name>         # one plugin
```

CI runs the tests in `example.yml` and the validation in `plugins.yml`.
