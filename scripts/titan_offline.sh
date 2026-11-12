#!/usr/bin/env bash
# Run a command with no network except loopback, a cleared environment and
# throw-away state. Fails closed: if isolation cannot be established, nothing runs.
#
#   scripts/titan_offline.sh <python> -m pytest ...
#
# The first argument is the interpreter; its directory becomes the only extra PATH entry.
set -euo pipefail
[[ $# -ge 1 ]] || { echo "usage: $0 <python> [args...]" >&2; exit 64; }
py=$(readlink -f "$(command -v "$1")"); pybin=$(dirname "$(command -v "$1")"); shift
repo=$(cd "$(dirname "$0")/.." && pwd)
state=${TITAN_STATE_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/titan-state.XXXXXX")}
mkdir -p "$state"/{home,tmp,athlete,anchors}
chmod 700 "$state" "$state"/{home,tmp,athlete,anchors}
command -v unshare >/dev/null || { echo "titan_offline: unshare is required; refusing to run without network isolation" >&2; exit 70; }
# Inside the new network namespace: bring loopback up, prove nothing else is
# reachable, then drop every inherited variable (tokens included) before the command.
exec unshare --net -- "$py" -I -c '
import fcntl, os, socket, struct, sys
s = socket.socket()
flags = struct.unpack("16sH", fcntl.ioctl(s, 0x8913, struct.pack("16sH", b"lo", 0)))[1]
fcntl.ioctl(s, 0x8914, struct.pack("16sH", b"lo", flags | 1))
s.close()
names = sorted(name for _, name in socket.if_nameindex())
if names != ["lo"]:
    sys.exit(f"titan_offline: unexpected network interfaces {names}; refusing to run")
state, pybin, repo, py = sys.argv[1:5]
env = {
    "PATH": f"{pybin}:/usr/bin:/bin", "HOME": f"{state}/home", "TMPDIR": f"{state}/tmp",
    "TZ": "UTC", "RUNSPECTOR_TZ": "UTC", "RUNSPECTOR_HOME": f"{state}/athlete",
    "RUNSPECTOR_RECOVERY_ANCHOR_DIR": f"{state}/anchors",
    "PYTHONDONTWRITEBYTECODE": "1", "TITAN_OFFLINE": "1",
}
os.chdir(repo)
os.execve(os.path.join(pybin, "python"), ["python", *sys.argv[5:]], env)
' "$state" "$pybin" "$repo" "$py" "$@"
