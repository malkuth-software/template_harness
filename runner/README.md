# runner: local Actions cache for the self-hosted runner

`gf_cache_server.py` serves the GitHub Actions cache to jobs on the self-hosted
runner box (Python 3 standard library only). On a cache hit the job reads from
the box. Nothing is downloaded from GitHub. The cache persists between jobs and
is shared by every job on the box. GitHub-hosted runners don't use this server
and keep GitHub's cache.

## How jobs reach it

The runner normally sets `ACTIONS_RESULTS_URL` to GitHub's results service for
each job. Our runner build patches `Runner.Worker.dll` to rename that string
literal, so the worker no longer sets the variable. The job image
`localhost/gf-ci-runner:24.04` sets these values instead:

    ACTIONS_RESULTS_URL=http://host.containers.internal:8790/
    ACTIONS_CACHE_SERVICE_V2=True

As a result, every `actions/cache` v4 call (`@actions/cache` cache service v2)
reaches this server. If the patch is missing, the worker's value wins and jobs
go to GitHub's cache.

## What it serves

- **Twirp `github.actions.results.api.v1.CacheService`** (JSON):
  - methods: `CreateCacheEntry`, `FinalizeCacheEntryUpload` and
    `GetCacheEntryDownloadURL`;
  - any other method gets a Twirp `bad_route` error.
- **Matching** follows GitHub:
  - in each readable scope, the server tries the exact key and version first;
  - then each restore key as a prefix, newest entry first.
- **Scope:**
  - the repository and refs come from the bearer token's claims (decoded, not
    verified): `repository_id`, and `ac`, which looks like
    `[{"Scope":"refs/heads/x","Permission":3}]` where Permission bit 1 is read
    and bit 2 is write;
  - a job writes to its writable ref;
  - it reads from that ref, the other readable refs, and `--default-branch`;
  - a token that can't be parsed goes to namespace `unknown` and is logged
    with `!!!`.
- **Blob endpoints** at `/blob/c/<id>?perm=&exp=&sig=` (HMAC-SHA256 over id,
  r/w and expiry):
  - Azure Put Blob, Put Block, Put Block List, and GET (with Range) / HEAD;
  - this is enough for `@azure/storage-blob`'s `uploadFile` and the cache
    client's plain GET download.
- **Pass-through:** any other request goes unchanged to `--upstream`. That
  includes `actions/upload-artifact` and `download-artifact` (the
  `ArtifactService`).

## The live-job registry

`/jobs` on the same port is the NUC's live-job registry (`gf_jobs.py`): what
each job is, its phases and structured errors, its log tail and its hold, with
`/jobs/events` as a server-sent event stream and a hand-off endpoint for new
runs. `nuc/README.md`, "Live jobs", describes it and the tools around it.

## Test packs

`/packs` is the test-pack store (`gf_packs.py`, on with `--packs-root`): files
a job built for a target this host cannot run, put with the job's own token
(`gf-pack put`) and read by the test host from a second, read-only listener
(`--packs-listen`, `gf-pack get`). `nuc/README.md`, "Cross targets and the
test host", describes it.

## Storage

- Files live under `--root` (`/srv/gf-cache/actions`):
  - `index.sqlite3` holds the index;
  - `entries/<id>` holds finalized payloads;
  - `uploads/<id>/` holds uploads in progress.
- Uploads are written to temp files, fsynced and renamed. Only finalized
  entries are ever served.
- Least-recently-used entries are evicted past `--cap` (default 12 GiB), and
  also when free space runs short.
- Unfinalized uploads older than `--stale-upload-hours` (default 6) are
  dropped.
- Persisting the tmpfs to disk is handled elsewhere.

## Running

`gf-cache-server.service` is a systemd user unit for `gfci`. The comments at
the top of the unit show how to install it. The URL-signing secret is read
from `/etc/gf-runner/cache.secret` (16 bytes or more).

Tests: `python3 -B -m unittest -v test_gf_cache_server test_gf_jobs test_gf_packs`. Run them on the
runner box, not on a laptop.
