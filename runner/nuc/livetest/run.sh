#!/bin/bash
# The live-job test, end to end, on the build host in a private podman store
# (never the CI user's): the real images, slot script, registry, gf-job and
# agent, with a fake runner (fake_runner.py) and a local git remote.
#
#   runner/nuc/livetest/run.sh BASE_IMAGE_ARCHIVE TOOLCHAIN_VOLUME
#
# BASE_IMAGE_ARCHIVE  an archive of the job image (image/Containerfile, built
#                     once; tagged localhost/gf-slim-ci:24.04 or gf-ci:24.04)
# TOOLCHAIN_VOLUME    a populated toolchain volume (toolchain-volume.sh)
#
# Classes tested (LIVE_JOBS.md, stages L1-L3, and the switch-over):
#   images     gf-images saves the three tags to one archive and loads them back
#   hold       a failed job holds, appears in /jobs, can be entered, releases;
#              the slot starts the next runner while it holds
#   hilltop    two compile errors in two files arrive as one event
#   resume     an in-place fix rebuilds only what changed (ninja -k 0, ccache)
#   publish    one one-file commit per fix, on the PR head, as a bundle
#   handoff    a new run for the published head reports the held job's result
#              and builds nothing
#   adopt      a pushed fix is taken into a held job, which reruns only the
#              affected step (configure skipped) and answers the new run
#   mounts     no keep-id: ccache written through the shared mount by a subuid;
#              podman unshare rsync keeps that owner (the persist units)
set -uo pipefail
base_archive=${1:?base image archive}
volume=${2:?toolchain volume}
here=$(cd "$(dirname "$0")" && pwd)
nuc=$(dirname "$here")
runner=$(dirname "$nuc")
L=${LIVEJOBS:-$HOME/livejobs}
export LIVETEST=$L/t
port=8791
pm=$L/pm
results=()
pass() { results+=("PASS $*"); echo "PASS: $*"; }
fail() { results+=("FAIL $*"); echo "FAIL: $*"; }
check() { local what=$1; shift; if "$@"; then pass "$what"; else fail "$what"; fi; }

mkdir -p "$L"
cat > "$pm" <<EOF
#!/bin/sh
export XDG_RUNTIME_DIR=/run/user/\$(id -u)/livejobs-xdg
mkdir -p -m 700 "\$XDG_RUNTIME_DIR"
exec podman --root "$L/storage" --runroot "\$XDG_RUNTIME_DIR/run" "\$@"
EOF
chmod +x "$pm"
export GF_PODMAN=$pm GF_JOB_NO_SUDO=1 GF_JOBS_URL=http://127.0.0.1:$port/jobs GF_CACHE_SECRET_FILE=$LIVETEST/secret
gfjob() { python3 -I "$nuc/gf-job" "$@"; }

cleanup() {
  # The slot waits in the test mint, which defers its TERM trap: end both.
  [ -n "${slot_pid:-}" ] && kill -9 "$slot_pid" 2>/dev/null
  pkill -f "^/bin/sh $here/mint" 2>/dev/null
  [ -n "${events_pid:-}" ] && kill "$events_pid" 2>/dev/null
  [ -n "${server_pid:-}" ] && kill "$server_pid" 2>/dev/null
  "$pm" ps -aq --filter name=^nuc-9- | xargs -r "$pm" rm -f -t 2 >/dev/null 2>&1
}
trap cleanup EXIT
cleanup
"$pm" unshare rm -rf "$LIVETEST"
mkdir -p "$LIVETEST"/{mint,work,ccache,toolcache/livetest,toolcache/remote/org,actions}

echo "== images"
if ! "$pm" image exists localhost/gf-ci:24.04; then
  "$pm" load -q -i "$base_archive"
  "$pm" image exists localhost/gf-ci:24.04 || "$pm" tag localhost/gf-slim-ci:24.04 localhost/gf-ci:24.04
fi
ctx=$LIVETEST/image
mkdir -p "$ctx" && cp -r "$nuc/image/." "$nuc/live" "$nuc/../gf-pack" "$ctx/"
"$pm" build -q -f "$ctx/Containerfile.runner" -t localhost/gf-ci-runner:24.04 "$ctx" >/dev/null &&
  "$pm" build -q -f "$ctx/Containerfile.runner-cache" -t localhost/gf-ci-runner-cache:24.04 "$ctx" >/dev/null ||
  { fail "image build"; exit 1; }
export GF_IMAGE_ARCHIVE=$LIVETEST/images.tar.zst
if [ -z "${LIVETEST_QUICK:-}" ]; then  # LIVETEST_QUICK=1: the image class is skipped
  "$nuc/gf-images" save
  "$pm" rmi localhost/gf-ci-runner-cache:24.04 localhost/gf-ci-runner:24.04 localhost/gf-ci:24.04 >/dev/null
  "$pm" image prune -f >/dev/null
  "$nuc/gf-images" load
  check "images: one archive saves and loads the three tags" "$nuc/gf-images" load
fi
"$pm" build -q -f "$here/Containerfile" -t localhost/gf-livetest:24.04 "$here" >/dev/null || { fail "test image"; exit 1; }

echo "== remote and registry"
head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$LIVETEST/secret"
remote=$LIVETEST/toolcache/remote/org/demo.git
git init -q --bare -b main "$remote"
git -C "$remote" config uploadpack.allowAnySHA1InWant true
dev=$LIVETEST/dev
git init -q -b main "$dev" && cp "$here"/demo/* "$dev/"
g() { git -C "$dev" -c user.name=t -c user.email=t@localhost "$@"; }
g add -A && g commit -qm base && g remote add origin "$remote" && g push -q origin main
g checkout -qb feature
echo 'int a() { return nope; }' > "$dev/a.cpp"
echo 'int b() { return 2 }' > "$dev/b.cpp"
g commit -qam "break a and b" && g push -q origin feature
H1=$(g rev-parse HEAD)
python3 -B "$runner/gf_cache_server.py" --listen 0.0.0.0:$port --root "$LIVETEST/actions" \
  --secret-file "$LIVETEST/secret" --hold-minutes 20 --max-held 2 > "$LIVETEST/server.log" 2>&1 &
server_pid=$!
until curl -fs -o /dev/null "$GF_JOBS_URL"; do sleep 0.2; done
gfjob events > "$LIVETEST/events.ndjson" &
events_pid=$!
"$pm" unshare chown 1001:1001 "$LIVETEST/ccache"

spec() {  # spec N SHA [failing-step-script]
  python3 - "$@" <<'PY'
import json, os, sys
n, sha = sys.argv[1], sys.argv[2]
build = sys.argv[3] if len(sys.argv) > 3 else (
    "cmake -S . -B build -G Ninja -DCMAKE_CXX_COMPILER_LAUNCHER=ccache\n"
    "cmake --build build\nctest --test-dir build --output-on-failure")
steps = [
    {"id": "gf-live", "run": "gf-live begin", "env": {"GF_LIVE_MATRIX": "{}"}},
    {"id": "gf-s1", "run": "git clone -q file:///opt/hostedtoolcache/remote/org/demo.git . && "
                           "git checkout -q " + sha},
    {"id": "build", "run": build},
    {"id": "gf-hold", "if": "failure", "run": "gf-hold",
     "env": {"GF_LIVE_STEPS": "@steps", "GF_LIVE_ALL": "gf-s1 build", "GF_LIVE_ORDER": "gf-s1 build",
             "GF_LIVE_MATRIX": "{}"}},
]
spec = {"repo": "org/demo", "job": "linux", "sha": sha,
        "event": {"pull_request": {"number": 5, "head": {"sha": sha, "ref": "feature",
                                                         "repo": {"full_name": "org/demo"}}}},
        "env": {"CXX": "clang++", "CCACHE_DIR": "/home/runner/.ccache-local"}, "steps": steps}
json.dump(spec, open(os.path.join(os.environ["LIVETEST"], "toolcache/livetest/job-%s.json" % n), "w"))
PY
}
job_of() { gfjob list | python3 -c "
import json,sys
for j in json.load(sys.stdin)['jobs']:
    if j.get('run_id') == '$((1000 + $1))': print(j['id'])" | tail -1; }
state_of() { gfjob show "$1" 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin)['state'])" 2>/dev/null; }
wait_for() {  # wait_for SECONDS CMD...: until CMD succeeds
  local end=$(( $(date +%s) + $1 )); shift
  until "$@"; do [ "$(date +%s)" -lt "$end" ] || return 1; sleep 1; done
}
is_state() { [ "$(state_of "$1")" = "$2" ]; }
container_gone() { ! "$pm" container exists "$1"; }
run_job() {  # run_job N: let the slot take job N; prints its registry id
  touch "$LIVETEST/mint/go-$1"
  local id=""
  wait_for 120 eval '[ -n "$(job_of '"$1"')" ]' || return 1
  job_of "$1"
}

echo "== slot"
GF_SLOT_MINT="$here/mint" GF_JIT_LIB="$nuc/../gf-jit.sh" GF_SLOT_IMAGE=localhost/gf-livetest:24.04 GF_WORK_ROOT=$LIVETEST/work \
  GF_TOOLCHAIN_VOLUME=$volume GF_TOOL_CACHE=$LIVETEST/toolcache GF_CCACHE=$LIVETEST/ccache \
  bash "$nuc/gf-runner-slot" 9 > "$LIVETEST/slot.log" 2>&1 &
slot_pid=$!

echo "== L1/L2: a failing job (a.cpp and b.cpp broken)"
spec 1 "$H1"
J1=$(run_job 1) || { fail "job 1 never registered"; tail -30 "$LIVETEST/slot.log"; exit 1; }
echo "job 1 is $J1"
check "hold: the failed job holds" wait_for 180 is_state "$J1" holding
listed_holding() { gfjob list | python3 -c "
import json,sys
sys.exit(0 if any(j['id'] == '$1' and j['state'] == 'holding' and j['errors'] >= 2 for j in json.load(sys.stdin)['jobs']) else 1)"; }
check "hold: it is listed in /jobs as holding, with its errors" listed_holding "$J1"
check "hold: the slot starts the next runner while it holds" wait_for 30 grep -q "$J1 holds after a failure" "$LIVETEST/slot.log"
sleep 2
python3 - "$LIVETEST/events.ndjson" "$J1" > "$LIVETEST/hilltop1.txt" <<'PY'
import json, sys
evs = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
hill = [e for e in evs if e["type"] == "hilltop" and e["job"] == sys.argv[2]]
files = sorted(e["file"] for e in hill[0]["errors"] if e["kind"] == "compile") if hill else []
print(len(hill), " ".join(files))
PY
check "hilltop: two compile errors in two files arrive as one event" grep -qx "1 a.cpp b.cpp" "$LIVETEST/hilltop1.txt"
cat "$LIVETEST/hilltop1.txt"
wait_for 60 is_state "$J1" holding
out=$(gfjob shell "$J1" -- 'pwd; test -f build/build.ninja && echo NINJA; test -d "$RUNNER_TEMP/_runner_file_commands" && echo TEMP; id -u')
echo "$out"
entered() { grep -q /_work/demo/demo <<<"$out" && grep -q NINJA <<<"$out" && grep -q TEMP <<<"$out" && grep -qx 1001 <<<"$out"; }
check "hold: the held job can be entered (workspace, build tree, kept RUNNER_TEMP, runner uid)" entered

echo "== L2: fix in place, resume"
gfjob shell "$J1" -- sed -i s/nope/1/ a.cpp
gfjob resume "$J1" > "$LIVETEST/resume1.log" 2>&1; rc1=$?
gfjob shell "$J1" -- sed -i 's/return 2 }/return 2; }/' b.cpp
gfjob resume "$J1" > "$LIVETEST/resume2.log" 2>&1; rc2=$?
cat "$LIVETEST/resume1.log" "$LIVETEST/resume2.log" | grep -E "gf-live|Building|Linking|rebuilt|  " | head -40
check "resume: still red after the first fix, green after the second" test "$rc1" != 0 -a "$rc2" = 0
check "resume: the first rerun rebuilds a.cpp and b.cpp only" \
  bash -c "grep -q 'a.cpp.o' '$LIVETEST/resume1.log' && ! grep -qE '(c|main).cpp.o' '$LIVETEST/resume1.log'"
check "resume: the second rebuilds b.cpp and links, nothing else" \
  bash -c "grep -q 'b.cpp.o' '$LIVETEST/resume2.log' && ! grep -qE '(a|c|main).cpp.o' '$LIVETEST/resume2.log' && grep -q 'Linking' '$LIVETEST/resume2.log'"

echo "== L2: publish"
gfjob publish "$J1" > "$LIVETEST/fix.bundle" 2> "$LIVETEST/publish.log"; rcp=$?
cat "$LIVETEST/publish.log"
g fetch -q "$LIVETEST/fix.bundle" HEAD && H2=$(g rev-parse FETCH_HEAD)
check "publish: one one-file commit per fix, on the PR head" \
  bash -c "[ $rcp = 0 ] && [ \"\$(git -C '$dev' rev-list --count $H1..$H2)\" = 2 ] && \
    [ \"\$(git -C '$dev' diff-tree --no-commit-id --name-only -r $H2)\" = b.cpp ] && \
    [ \"\$(git -C '$dev' diff-tree --no-commit-id --name-only -r $H2^)\" = a.cpp ]"
g reset -q --hard "$H2" && g push -q origin feature

echo "== L3: the new run for the published head"
spec 2 "$H2"
J2=$(run_job 2)
echo "job 2 is $J2"
wait_for 240 grep -q "fake-runner: job 2 \(succeeded\|failed\)" "$LIVETEST/slot.log"
grep -E "fake-runner: (job|step).*|gf-live" "$LIVETEST/slot.log" | sed -n '/job 2 /,$p' | head -20
check "handoff: the new run reports the held job's result and builds nothing" \
  bash -c "grep -q 'fake-runner: job 2 succeeded' '$LIVETEST/slot.log' && grep -q 'fake-runner: step build skipped' '$LIVETEST/slot.log'"
check "handoff: the held job is released and its container goes" wait_for 60 container_gone "$J1"
check "adopt: the published head reran the step with configure skipped" \
  grep -q "configure skipped" "$LIVETEST/slot.log"

echo "== L3: adopting a pushed fix"
echo 'int c() { return three; }' > "$dev/c.cpp"; g commit -qam "break c" && g push -q origin feature
H3=$(g rev-parse HEAD)
spec 3 "$H3"
J3=$(run_job 3)
hilltop_c() { python3 -c "
import json,sys
evs=[json.loads(l) for l in open('$LIVETEST/events.ndjson') if l.strip()]
sys.exit(0 if any(e['type']=='hilltop' and e['job']=='$J3' and [x.get('file') for x in e['errors'] if x['kind']=='compile']==['c.cpp'] for e in evs) else 1)"; }
job3_held() { wait_for 180 is_state "$J3" holding && wait_for 10 hilltop_c; }
check "hold: job 3 holds on c.cpp (its hilltop names c.cpp alone)" job3_held
echo 'int c() { return 3; }' > "$dev/c.cpp"; g commit -qam "fix c" && g push -q origin feature
H4=$(g rev-parse HEAD)
spec 4 "$H4"
J4=$(run_job 4)
wait_for 240 grep -q "fake-runner: job 4 \(succeeded\|failed\)" "$LIVETEST/slot.log"
gfjob show "$J3" | python3 -c "import json,sys; r=json.load(sys.stdin)['result']; print(r); print('\n'.join(r.get('rebuilt') or []))" > "$LIVETEST/adopt.txt"
cat "$LIVETEST/adopt.txt"
check "adopt: the new run (pushed fix) reports the held job's green result without building" \
  bash -c "grep -q 'fake-runner: job 4 succeeded' '$LIVETEST/slot.log' && [ \$(grep -c 'fake-runner: step build skipped' '$LIVETEST/slot.log') = 2 ]"
check "adopt: only c.cpp rebuilt (and the links)" \
  bash -c "grep -q 'c.cpp.o' '$LIVETEST/adopt.txt' && ! grep -qE '(a|b|main).cpp.o' '$LIVETEST/adopt.txt'"

echo "== L1: release"
spec 5 "$H4" 'echo failing on purpose; exit 3'
J5=$(run_job 5)
wait_for 120 is_state "$J5" holding
gfjob release "$J5" >/dev/null
check "release: gf-job release ends the hold, the container and its work directory go" \
  bash -c "for i in \$(seq 60); do ! '$pm' container exists '$J5' && [ ! -e '$LIVETEST/work/$J5' ] && exit 0; sleep 1; done; exit 1"

echo "== mounts without keep-id"
owner=$(find "$LIVETEST/ccache" -type f | head -1 | xargs -r stat -c %u)
check "mounts: the jobs wrote the shared ccache as their subuid" bash -c "[ -n '$owner' ] && [ '$owner' != $(id -u) ]"
"$pm" unshare rsync -a --delete "$LIVETEST/ccache/" "$LIVETEST/ccache-copy/"
owner2=$(find "$LIVETEST/ccache-copy" -type f | head -1 | xargs -r stat -c %u)
check "mounts: podman unshare rsync keeps that owner (persist units)" test "$owner" = "$owner2"

echo
printf '%s\n' "${results[@]}"
! printf '%s\n' "${results[@]}" | grep -q '^FAIL'
