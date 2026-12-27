# Rename the runner's ACTIONS_RESULTS_URL literal (UTF-16 in Runner.Worker.dll) to a name
# of the same length, so the job image's own ACTIONS_RESULTS_URL (the NUC cache server)
# is what actions/cache and the artifact actions see. Fails unless exactly one match.
import sys
path = sys.argv[1]
old, new = "ACTIONS_RESULTS_URL".encode("utf-16-le"), "GF_UPSTREAM_RES_URL".encode("utf-16-le")
assert len(old) == len(new)
data = open(path, "rb").read()
if data.count(old) != 1:
    sys.exit(f"expected one {old!r} in {path}, found {data.count(old)}")
open(path, "wb").write(data.replace(old, new))
print("patched", path)
