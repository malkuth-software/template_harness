# BASH_ENV of every NUC job container (the image sets it): non-interactive bash
# reads this file first. For a step script the runner wrote (_temp/<guid>.sh),
# it keeps a copy of the script, its environment, its directory and its step
# id, so a held job can run that step again in place (gf-live resume --step,
# adopt). Anything else returns at once. It prints nothing, changes no
# option and never fails the shell.
case "$0" in
*/_temp/*.sh)
    if [ -n "${GF_JOB_ID:-}" ] && [ -z "${GF_LIVE_RERUN:-}" ] && [ -n "${GITHUB_ACTION:-}" ]; then
        __gf_live_d="${GF_LIVE_STATE:-/home/runner/.gf-live}/steps/$(date +%s%N 2>/dev/null)-${0##*/}"
        { mkdir -p "$__gf_live_d" &&
          cp "$0" "$__gf_live_d/script.sh" &&
          env -0 > "$__gf_live_d/env" &&
          pwd > "$__gf_live_d/cwd" &&
          printf '%s\n' "$GITHUB_ACTION" > "$__gf_live_d/action" &&
          chmod -R go-rwx "$__gf_live_d"; } >/dev/null 2>&1 || true
        unset __gf_live_d
    fi
    ;;
esac
