"""A stand-in for GitHub's runner in the live-job test (run.sh): one job from a
spec, run the way the runner runs it. The job-started and job-completed hooks,
the GITHUB_* environment and event file, each run step written to
$RUNNER_TEMP/<guid>.sh and run with bash -e -o pipefail, GITHUB_OUTPUT and
GITHUB_ENV, step conditions (success, failure, always; the routing's
adopted guard), toJSON(steps) for the hold, and RUNNER_TEMP emptied at the end.
"""
import json
import os
import shutil
import subprocess
import sys
import uuid

n = sys.argv[sys.argv.index("--jitconfig") + 1]
spec = json.load(open("/opt/hostedtoolcache/livetest/job-%s.json" % n))
root = "/home/runner/actions-runner"
work = root + "/_work"
ws = "%s/%s/%s" % (work, spec["repo"].split("/")[1], spec["repo"].split("/")[1])
temp = work + "/_temp"
os.makedirs(ws, exist_ok=True)
os.makedirs(temp + "/_runner_file_commands", exist_ok=True)
os.makedirs(temp + "/_github_workflow", exist_ok=True)
event = temp + "/_github_workflow/event.json"
json.dump(spec["event"], open(event, "w"))
env = dict(os.environ)
env.update({"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": spec["repo"], "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": event, "GITHUB_SHA": spec["sha"], "GITHUB_REF": "refs/pull/%d/merge" % spec["event"]["pull_request"]["number"],
            "GITHUB_REF_NAME": "%d/merge" % spec["event"]["pull_request"]["number"], "GITHUB_JOB": spec["job"],
            "GITHUB_WORKFLOW_REF": "%s/.github/workflows/ci.yml@refs/pull/5/merge" % spec["repo"],
            "GITHUB_RUN_ID": str(1000 + int(n)), "GITHUB_RUN_ATTEMPT": "1", "GITHUB_WORKSPACE": ws,
            "RUNNER_TEMP": temp, "RUNNER_NAME": os.environ.get("GF_JOB_ID", "fake"),
            "RUNNER_ENVIRONMENT": "self-hosted", "CI": "true"})
env.update(spec.get("env", {}))
print("fake-runner: job %s (%s @ %s)" % (n, spec["job"], spec["sha"][:12]), flush=True)
subprocess.run(["bash", os.environ["ACTIONS_RUNNER_HOOK_JOB_STARTED"]], env=env)
outcomes, failed, adopted = {}, False, False
for st in spec["steps"]:
    cond = st.get("if", "success")
    guarded = st["id"] != "gf-live"
    if (guarded and adopted) or (cond == "success" and failed) or (cond == "failure" and not failed):
        outcomes[st["id"]] = {"outcome": "skipped", "conclusion": "skipped", "outputs": {}}
        print("fake-runner: step %s skipped" % st["id"], flush=True)
        continue
    guid = str(uuid.uuid4())
    out, envf, script = (temp + "/_runner_file_commands/set_output_" + guid, temp + "/_runner_file_commands/set_env_" + guid,
                         temp + "/" + guid + ".sh")
    for f in (out, envf):
        open(f, "w").close()
    open(script, "w").write(st["run"] + "\n")
    e = dict(env)
    for k, v in st.get("env", {}).items():
        e[k] = json.dumps(outcomes) if v == "@steps" else v
    e.update({"GITHUB_ACTION": st["id"], "GITHUB_OUTPUT": out, "GITHUB_ENV": envf})
    print("fake-runner: step %s" % st["id"], flush=True)
    rc = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", script], cwd=ws, env=e).returncode
    outputs = dict(l.strip().split("=", 1) for l in open(out) if "=" in l)
    for line in open(envf):
        if "=" in line:
            k, v = line.rstrip("\n").split("=", 1)
            env[k] = v
    if st["id"] == "gf-live" and outputs.get("adopted") == "true":
        adopted = True
    outcomes[st["id"]] = {"outcome": "success" if rc == 0 else "failure",
                          "conclusion": "success" if rc == 0 else "failure", "outputs": outputs}
    failed = failed or rc != 0
print("fake-runner: job %s %s" % (n, "failed" if failed else "succeeded"), flush=True)
open("/home/runner/.gf-live/fake-result", "w").write("failure" if failed else "success")
subprocess.run(["bash", os.environ["ACTIONS_RUNNER_HOOK_JOB_COMPLETED"]], env=env)
# The runner empties RUNNER_TEMP when the job ends.
for name in os.listdir(temp):
    p = os.path.join(temp, name)
    shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
sys.exit(0)
