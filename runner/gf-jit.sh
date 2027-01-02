# Just-in-time runner registrations through the GitHub App, shared by the
# runner slots of every host (nuc/gf-runner-slot, mac/gf-mac-runner-slot).
# Sourced; reads APP_ID, INSTALLATION_ID, ORG,
# RUNNER_GROUP_ID and LABELS from the caller (the slots read them from their
# app.env) and the key from GF_RUNNER_PEM (default /etc/gf-runner/app.pem).
# The App key never enters a job. GF_SLOT_MINT (tests) names a command that
# prints an encoded jit config instead, and then nothing reaches GitHub.
#
# No token reaches a command line: every Authorization header goes to curl on
# its standard input (-H @-), since on a shared machine every user can read
# every process's arguments.
#
#   mint NAME          prints the encoded jit config of a runner named NAME
#   drop_runner NAME   removes NAME's registration (its job never ran)
GF_RUNNER_PEM=${GF_RUNNER_PEM:-/etc/gf-runner/app.pem}
b64() { openssl base64 -A | tr "+/" "-_" | tr -d "="; }
# bearer TOKEN: the Authorization header line, for curl -H @-.
bearer() { printf 'Authorization: Bearer %s\n' "$1"; }
app_token() {
  local now head body sig
  now=$(date +%s)
  head=$(printf %s "{\"alg\":\"RS256\",\"typ\":\"JWT\"}" | b64)
  body=$(printf %s "{\"iat\":$((now-60)),\"exp\":$((now+540)),\"iss\":\"$APP_ID\"}" | b64)
  sig=$(printf %s "$head.$body" | openssl dgst -sha256 -sign "$GF_RUNNER_PEM" | b64)
  bearer "$head.$body.$sig" | curl -fsS -X POST -H @- -H "Accept: application/vnd.github+json" \
    "https://api.github.com/app/installations/$INSTALLATION_ID/access_tokens" | jq -r .token
}
mint() {
  if [ -n "${GF_SLOT_MINT:-}" ]; then $GF_SLOT_MINT "$1"; return; fi
  local token
  token=$(app_token)
  bearer "$token" | curl -fsS -X POST -H @- -H "Accept: application/vnd.github+json" \
    "https://api.github.com/orgs/$ORG/actions/runners/generate-jitconfig" \
    -d "{\"name\":\"$1\",\"runner_group_id\":$RUNNER_GROUP_ID,\"labels\":$LABELS,\"work_folder\":\"_work\"}" | jq -r .encoded_jit_config
}
# A runner whose job never ran: remove its registration.
drop_runner() {
  [ -n "${GF_SLOT_MINT:-}" ] && return 0
  local t id
  t=$(app_token) || return 0
  id=$(bearer "$t" | curl -fsS -H @- "https://api.github.com/orgs/$ORG/actions/runners?name=$1" | jq -r ".runners[0].id // empty") || true
  [ -n "$id" ] && { bearer "$t" | curl -fsS -X DELETE -H @- "https://api.github.com/orgs/$ORG/actions/runners/$id" >/dev/null; } || true
}
