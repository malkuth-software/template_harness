# Checkpoints and merging

Every harness product works this way unless its owner says otherwise. Work
passes locally, accumulates locally from several workers, and reaches GitHub
only as one verified checkpoint: one pull request, one CI run. The
checkpoint tool, `checkpoint/checkpoint.py`, does the folding, the
verification record and the push. It is provisional: its commands may still
change.

[The checkpoint workflow](workflow.md) is the long form, with the reason
behind each rule. This page is the short one.

## Roles

- **Workers** each own one track and one clone of the product, with the
  harness beside it at the pin. They commit on local branches and never
  push, open pull requests, merge or dispatch workflows. Before reporting,
  they pass the touched tests (plain and under the sanitizers), the
  checkers and the state-machine gate over their change, then report the
  branch, its head and what ran.
- **The coordinator** owns one dedicated integration tree. It folds the
  workers' branches, verifies the result, pushes one checkpoint and merges
  it.
- **The build host** builds, when the machine the workers edit on cannot.

## Setting it up

Add a `[checkpoint]` table to the project file:

```toml
[checkpoint]
tree = "my_product"         # the integration clone, relative to the workspace root ("." for a root-layout product)
verify = ["sh", "build.sh", "all"]   # everything CI would reject, run from the workspace root
# base = "main", remote = "origin", branch_prefix = "checkpoint/", merge_method = "merge" are the defaults
```

Then, in a workspace used only for integration:

```sh
export HARNESS_WORKSPACE=<integration workspace> HARNESS_PROJECT=<harness>/projects/<name>.toml
python3 template_harness/checkpoint/checkpoint.py init     # clone (or adopt a clean clone) and mark the tree
```

`init` marks the tree (`git config harness.checkpoint-tree true`). Every
other command refuses an unmarked tree, so a worker's clone is never folded
into, reset or pushed from.

## The cycle

```sh
python3 template_harness/checkpoint/checkpoint.py fold <clone>:<branch> ... --title N=<subject> ...
python3 template_harness/checkpoint/checkpoint.py regenerate <clone>:<branch>   # only when generated files need it
python3 template_harness/checkpoint/checkpoint.py verify
python3 template_harness/checkpoint/checkpoint.py push --dry-run
python3 template_harness/checkpoint/checkpoint.py push
python3 template_harness/checkpoint/checkpoint.py after-merge                   # once the PR has merged
```

| Command | What it does |
|---|---|
| `init [--from URL]` | Clones the project repository into the tree (or `--from URL`), or adopts a clean clone, and marks it |
| `fold <clone>:<branch> ... [--title [N=]TEXT]` | Resets the tree to `<remote>/<base>`, then squashes each branch, fetched from its local clone, into one commit. A branch that does not apply stops the fold, names the files and resets the tree; it is never left half-folded |
| `regenerate <clone>:<branch>` | Records one branch of regenerated files (schemas, digests, inventories) built on the folded head |
| `verify` | Runs the `[checkpoint] verify` command from the workspace root, with `HARNESS_CHECKPOINT_TREE` naming the tree, and records pass or fail against the tree's hash |
| `push [--dry-run]` | Refuses unless `verify` passed on exactly this tree. Pushes one new branch `<branch_prefix><date>-<n>` (never forced), opens one PR with the fold log as its body, and turns on auto-merge |
| `after-merge` | Reports which folded branches `<remote>/<base>` now contains and prints the `git branch -D` commands for them. It deletes nothing |

## Rules that save runs

- **Fold only what is ready:** branches whose worker reported a local pass
  and whose diff the coordinator has read. Waiting a little for a second
  track costs nothing; an extra remote run does.
- **A stack folds as its top branch.** Folding each branch of a stack
  applies the lower ones twice and stops the fold.
- **Two branches that append to the same file conflict.** Join them first,
  in a spare clone, and fold the joined branch.
- **Generated files go in one regeneration branch**, built on the folded
  head and recorded with `regenerate`.
- **`verify` runs everything CI would reject**, cheapest first: the static
  gates (tests of the tools, generated-file checks, house style, lifetime
  rules), the whole suite plain, the state-machine gate over the change,
  and the whole suite under the sanitizers. CI then confirms rather than
  discovers.

## Merging

`push` turns on auto-merge, which needs branch protection with required
checks. A repository without protection (the harness itself) cannot
auto-merge: the coordinator merges it once every job is green.

When a checkpoint fails CI:

1. turn its auto-merge off;
2. cancel its remaining runs (`gh run cancel`), so they stop spending the
   budget;
3. have the owning worker fix it locally;
4. fold, verify and push a new checkpoint, and close the old PR with a
   pointer to the new one.

Never rerun to green ([The CI budget](ci.md#the-ci-budget)).

After the merge, run `after-merge`, tell every worker the new main, and
have workers rebase onto it and delete the branches it lists as contained.

## With the FranSushi plugins

- [SushiComms](plugins/sushicomms.md) carries the workers' handoffs to the
  integrator as typed tickets, and exports them in the integration queue's
  format.
- [SushiBuild](plugins/sushibuild.md) runs the integrator's build and fixes
  small one-file compile errors.
- [SushiCI](plugins/sushici.md) watches the checkpoint's CI job by job and
  fixes known small failure classes. It never merges, reruns or cancels.
