#!/usr/bin/env bash
# Run a command with no network except loopback, a cleared environment and
# throw-away state. Fails closed: if isolation cannot be established and
# proven, nothing runs.
#
#   scripts/titan_offline.sh <python> -m pytest ...
#
# The first argument is the interpreter; its directory becomes the only extra PATH entry.
#
# TITAN_RUN_AS=<uid>:<gid> (only when started as root, e.g. under sudo on a CI
# runner): root is used for nothing but creating the network namespace and
# bringing loopback up. The process then sets no_new_privs (so no setuid
# program - sudo, su, newgrp - can raise it again), drops to that uid/gid with
# no supplementary groups and no capabilities, and refuses to run if the docker
# socket is still usable, all before any test code runs.
set -euo pipefail
[[ $# -ge 1 ]] || { echo "usage: $0 <python> [args...]" >&2; exit 64; }
py=$(readlink -f "$(command -v "$1")"); pybin=$(dirname "$(command -v "$1")"); shift
repo=$(cd "$(dirname "$0")/.." && pwd)
run_as=${TITAN_RUN_AS:-}
if [[ -n $run_as ]]; then
  [[ $run_as =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] \
    || { echo "titan_offline: TITAN_RUN_AS must be a non-root <uid>:<gid>" >&2; exit 64; }
  [[ $(id -u) == 0 ]] || { echo "titan_offline: TITAN_RUN_AS needs root to set up isolation" >&2; exit 64; }
fi
state=${TITAN_STATE_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/titan-state.XXXXXX")}
mkdir -p "$state"/{home,tmp,athlete,anchors}
chmod 700 "$state" "$state"/{home,tmp,athlete,anchors}
[[ -n $run_as ]] && chown -R "$run_as" "$state"
command -v unshare >/dev/null || { echo "titan_offline: unshare is required; refusing to run without network isolation" >&2; exit 70; }
# Inside the new network namespace: bring loopback up, prove nothing else is
# reachable, drop privileges if asked, then drop every inherited variable
# (tokens included) before the command.
exec unshare --net -- "$py" -I -c '
import errno, fcntl, os, socket, struct, sys
s = socket.socket()
flags = struct.unpack("16sH", fcntl.ioctl(s, 0x8913, struct.pack("16sH", b"lo", 0)))[1]
fcntl.ioctl(s, 0x8914, struct.pack("16sH", b"lo", flags | 1))
s.close()
names = sorted(name for _, name in socket.if_nameindex())
if names != ["lo"]:
    sys.exit(f"titan_offline: unexpected network interfaces {names}; refusing to run")
# Prove it: outbound IPv4 and IPv6 connects must fail before they leave the host.
for family, addr in ((socket.AF_INET, ("1.1.1.1", 443)), (socket.AF_INET6, ("2606:4700:4700::1111", 443))):
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.settimeout(3)
            probe.connect(addr)
    except OSError as exc:
        if exc.errno not in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
            sys.exit(f"titan_offline: outbound probe to {addr[0]} failed oddly ({exc}); refusing to run")
    else:
        sys.exit(f"titan_offline: outbound connection to {addr[0]} succeeded; refusing to run")
state, pybin, repo, py, run_as = sys.argv[1:6]
if run_as:
    import ctypes
    uid, gid = (int(x) for x in run_as.split(":"))
    libc = ctypes.CDLL(None, use_errno=True)
    PR_SET_NO_NEW_PRIVS, PR_GET_NO_NEW_PRIVS = 38, 39
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 or libc.prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0) != 1:
        sys.exit("titan_offline: could not set no_new_privs; refusing to run")
    os.setgroups([]); os.setgid(gid); os.setuid(uid)
    if os.getuid() != uid or os.geteuid() != uid or os.getgid() != gid:
        sys.exit("titan_offline: could not drop privileges; refusing to run")
    try:
        os.setuid(0)
    except PermissionError:
        pass
    else:
        sys.exit("titan_offline: root could be regained; refusing to run")
    for sock in ("/var/run/docker.sock", "/run/docker.sock", "/run/containerd/containerd.sock"):
        if os.path.exists(sock) and os.access(sock, os.W_OK):
            sys.exit(f"titan_offline: {sock} is usable after the drop; refusing to run")
env = {
    "PATH": f"{pybin}:/usr/bin:/bin", "HOME": f"{state}/home", "TMPDIR": f"{state}/tmp",
    "TZ": "UTC", "RUNSPECTOR_TZ": "UTC", "RUNSPECTOR_HOME": f"{state}/athlete",
    "RUNSPECTOR_RECOVERY_ANCHOR_DIR": f"{state}/anchors",
    "PYTHONDONTWRITEBYTECODE": "1", "TITAN_OFFLINE": "1",
}
os.chdir(repo)
os.execve(os.path.join(pybin, "python"), ["python", *sys.argv[6:]], env)
' "$state" "$pybin" "$repo" "$py" "$run_as" "$@"
