#!/usr/bin/env python3
"""route_live: add the live-job steps (LIVE_JOBS.md) to the NUC-routed jobs of a workflow.

  route_live.py list WORKFLOW...         the routed jobs and their step counts
  route_live.py apply WORKFLOW...        edit the files in place
  route_live.py apply --check WORKFLOW...   exit 1 if any file would change

A routed job is one whose runs-on names vars.LINUX_X64_RUNNER. In each, it:

  - adds the hand-off as the first step (id gf-live, self-hosted only): a new
    run whose head a held job has adopted reports that job's result instead
    of building (L3);
  - gives every step without an id one (gf-s<N>), so the hold sees every
    step's outcome through toJSON(steps);
  - adds `steps.gf-live.outputs.adopted != 'true'` to every other step's
    condition, so an adopted job skips its own work;
  - adds the failure-only hold as the last step, with the step order: the ids
    of all steps, and of the work steps (GF_LIVE_ORDER): every step but those
    that run only for a failure, a cancel or always() alone (work_condition).
    A held job's green rerun stands for the whole job only when no work step
    comes after the failed one, so a gate under a matrix or outcome condition
    is work, as an unconditional step is.

Editing is textual, keyed on the block structure GitHub's workflows use
(two-space indents, `- ` step items), so comments and layout stay as they
are. A job that already has a gf-live step is left alone. Standard library
only; the edited YAML is checked by the repositories' own workflow lint.
"""

from __future__ import annotations

import re
import sys

BEGIN = """{i}- name: Live-job hand-off (NUC)
{i}  # A held job that adopted this head answers for it (runner/nuc/README.md, "Live jobs").
{i}  id: gf-live
{i}  if: runner.environment == 'self-hosted'
{i}  env:
{i}    GF_LIVE_MATRIX: ${{{{ toJSON(matrix) }}}}
{i}  run: gf-live begin
"""
HOLD = """{i}- name: Hold for a live fix (NUC)
{i}  # Failure only: keeps the container for gf-job shell, resume, adopt (runner/nuc/README.md).
{i}  if: failure() && runner.environment == 'self-hosted' && steps.gf-live.outputs.adopted != 'true'
{i}  env:
{i}    GF_LIVE_STEPS: ${{{{ toJSON(steps) }}}}
{i}    GF_LIVE_MATRIX: ${{{{ toJSON(matrix) }}}}
{i}    GF_LIVE_ALL: {all}
{i}    GF_LIVE_ORDER: {work}
{i}  run: gf-hold
"""
GUARD = "steps.gf-live.outputs.adopted != 'true'"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def significant(line: str) -> bool:
    s = line.strip()
    return bool(s) and not s.startswith("#")


def jobs(lines: list[str]):
    """(name, start, end) of each job under the top-level jobs: key."""
    try:
        top = next(i for i, l in enumerate(lines) if re.match(r"^jobs:\s*(#.*)?$", l))
    except StopIteration:
        return []
    starts = [i for i in range(top + 1, len(lines))
              if significant(lines[i]) and indent_of(lines[i]) == 2 and re.match(r"^  [\w.-]+:", lines[i])]
    end_all = next((i for i in range(top + 1, len(lines)) if significant(lines[i]) and indent_of(lines[i]) == 0),
                   len(lines))
    starts = [s for s in starts if s < end_all]
    out = []
    for n, s in enumerate(starts):
        e = starts[n + 1] if n + 1 < len(starts) else end_all
        out.append((lines[s].strip().rstrip(":").split(":")[0], s, e))
    return out


def steps_of(lines: list[str], start: int, end: int):
    """(steps line, item indent, [(item start, item end)]) of a job, or None."""
    at = next((i for i in range(start, end) if re.match(r"^    steps:\s*(#.*)?$", lines[i])), None)
    if at is None:
        return None
    items, ind = [], None
    stop = end
    for i in range(at + 1, end):
        if not significant(lines[i]):
            continue
        k = indent_of(lines[i])
        if k <= 4:
            stop = i
            break
        if lines[i].lstrip().startswith("- ") and (ind is None or k == ind):
            ind = k
            items.append(i)
    while stop > at and not significant(lines[stop - 1]):
        stop -= 1
    # Comments just above an item belong to that item.
    bounds = []
    for n, s in enumerate(items):
        e = items[n + 1] if n + 1 < len(items) else stop
        while n + 1 < len(items) and e - 1 > s and lines[e - 1].strip().startswith("#"):
            e -= 1
        bounds.append((s, e))
    return at, ind, bounds


def key_line(lines: list[str], s: int, e: int, ind: int, key: str):
    """The line of a step's top-level key, and the value's last line."""
    first = lines[s][ind + 2:]
    if re.match(r"^%s:(\s|$)" % key, first):
        at = s
    else:
        at = next((i for i in range(s + 1, e) if indent_of(lines[i]) == ind + 2
                   and re.match(r"^%s:(\s|$)" % key, lines[i].strip())), None)
        if at is None:
            return None
    last = at
    for i in range(at + 1, e):
        if significant(lines[i]) and indent_of(lines[i]) <= ind + 2:
            break
        if significant(lines[i]):
            last = i
    return at, last


def condition_text(lines: list[str], at: int, last: int) -> str:
    head = lines[at].split("if:", 1)[1].strip()
    if head in (">", ">-", "|", "|-", ">+", "|+"):
        body = " ".join(l.strip() for l in lines[at + 1:last + 1] if significant(l))
    else:
        body = " ".join([head] + [l.strip() for l in lines[at + 1:last + 1] if significant(l)])
    body = re.sub(r"\s+#.*$", "", body).strip() if not body.startswith(("'", '"')) else body
    if len(body) >= 2 and body[0] == body[-1] and body[0] in "'\"":
        body = body[1:-1]
    m = re.match(r"^\$\{\{(.*)\}\}$", body, re.S)
    return (m.group(1) if m else body).strip()


def work_condition(condition: str) -> bool:
    """Whether a step under `condition` is work a green job would have run: everything but a step that runs
    only after a failure or a cancel (failure(), cancelled() first) or is guarded by always() alone, none of
    which is a gate of a green result."""
    text = re.sub(r"\s+", " ", condition).strip()
    if text == "always()":
        return False
    if re.match(r"^(failure|cancelled)\(\)(\s*&&|$)", text):
        return False
    return True


def route_job(lines: list[str], start: int, end: int):
    """The job's lines with the live steps, or None if it is not routed or already done."""
    block = lines[start:end]
    if not any("LINUX_X64_RUNNER" in l and "runs-on" in l for l in block):
        return None
    if any(re.search(r"\bid:\s*gf-live\b", l) for l in block):
        return None
    found = steps_of(lines, start, end)
    if found is None:
        return None
    at, ind, bounds = found
    pad = " " * ind
    out = lines[start:at + 1]
    out += BEGIN.format(i=pad).splitlines(keepends=True)
    ids_all, ids_work = [], []
    cursor = at + 1
    for n, (s, e) in enumerate(bounds):
        out += lines[cursor:s]
        item = lines[s:e]
        k = key_line(lines, s, e, ind, "id")
        if k:
            sid = lines[k[0]].split("id:", 1)[1].split("#")[0].strip().strip("'\"")
            new_id = None
        else:
            sid = new_id = "gf-s%d" % (n + 1)
        cond = key_line(lines, s, e, ind, "if")
        ids_all.append(sid)
        if cond is None:
            ids_work.append(sid)
            guard = [pad + "  if: " + GUARD + "\n"]
        else:
            old = condition_text(lines, *cond)
            if work_condition(old):
                ids_work.append(sid)
            guard = [pad + "  if: >-\n", pad + "    %s && (%s)\n" % (GUARD, old)]
        # Normalise the dash line to a plain key line, drop the old condition,
        # then put the id and the guarded condition first and the dash back.
        body = [pad + "  " + item[0][ind + 2:]] + item[1:]
        if cond is not None:
            body = body[:cond[0] - s] + body[cond[1] - s + 1:]
        new_item = ([pad + "  id: %s\n" % new_id] if new_id else []) + guard + body
        new_item[0] = pad + "- " + new_item[0][ind + 2:]
        out += new_item
        cursor = e
    tail_from = cursor
    stop = bounds[-1][1] if bounds else at + 1
    out += lines[tail_from:stop]
    out += HOLD.format(i=pad, all=" ".join(ids_all), work=" ".join(ids_work)).splitlines(keepends=True)
    out += lines[stop:end]
    return out


def route(text: str):
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    out, cursor, routed = [], 0, []
    for name, s, e in jobs(lines):
        new = route_job(lines, s, e)
        if new is None:
            continue
        out += lines[cursor:s] + new
        cursor = e
        routed.append(name)
    out += lines[cursor:]
    return "".join(out), routed


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("list", "apply"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    op, rest = argv[0], argv[1:]
    check = "--check" in rest
    files = [f for f in rest if f != "--check"]
    changed = 0
    for path in files:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if op == "list":
            lines = text.splitlines(keepends=True)
            for name, s, e in jobs(lines):
                block = lines[s:e]
                if any("LINUX_X64_RUNNER" in l and "runs-on" in l for l in block):
                    st = steps_of(lines, s, e)
                    print("%s\t%s\t%d steps" % (path, name, len(st[2]) if st else 0))
            continue
        new, routed = route(text)
        if new != text:
            changed += 1
            if check:
                print("%s: would route %s" % (path, ", ".join(routed)))
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(new)
                print("%s: routed %s" % (path, ", ".join(routed)))
    return 1 if check and changed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
