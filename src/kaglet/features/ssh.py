"""VS Code Remote-SSH and plain ssh, through our own connection (ADR-0007). Opt-in."""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..agent.link import AgentLink
from ..config import Config, slug
from ..errors import KagletError, UsageError
from ..state import home, private_dir, write_atomic
from . import jobs

PORT = 22022

_SERVER = r"""
set -e
if [ ! -x /usr/sbin/sshd ]; then
  echo "Installing the SSH server..."
  export DEBIAN_FRONTEND=noninteractive
  dpkg --configure -a >/dev/null 2>&1 || true  # an earlier try may have been cut off
  APT="apt-get -qq -o DPkg::Lock::Timeout=60"
  $APT update && $APT install -y --no-install-recommends openssh-server >/dev/null
fi
D=/tmp/kaglet/ssh; mkdir -p "$D" /run/sshd ~/.ssh; chmod 700 "$D" ~/.ssh
printf '%s\n' "$KAGLET_KEY" > "$D/authorized_keys"; chmod 600 "$D/authorized_keys"
[ -f "$D/host" ] || ssh-keygen -q -t ed25519 -N '' -f "$D/host"
VARS=$(env | grep -E '^(KAGGLE|CUDA|LD_LIBRARY_PATH|PATH|PYTHONPATH|TPU)' | grep -v '["\\]' | sed 's/^\([^=]*\)=\(.*\)$/"\1=\2"/' | tr '\n' ' ')
cat > "$D/config" <<EOF
Port $KAGLET_PORT
ListenAddress 127.0.0.1
HostKey $D/host
PidFile $D/pid
AuthorizedKeysFile $D/authorized_keys
AuthenticationMethods publickey
PasswordAuthentication no
PermitRootLogin prohibit-password
StrictModes no
AllowTcpForwarding local
Subsystem sftp internal-sftp
SetEnv $VARS
EOF
if [ -f "$D/pid" ] && kill -0 "$(cat "$D/pid")" 2>/dev/null; then kill "$(cat "$D/pid")"; sleep 0.3; fi
setsid /usr/sbin/sshd -f "$D/config"
echo "host key: $(cut -d" " -f1,2 "$D/host.pub")"
"""


def host_name(config: Config) -> str:
    return f"kaggle-{slug(config.root.name)}"


def key_file() -> Path:
    folder = private_dir(private_dir(home()) / "ssh")
    key = folder / "id_ed25519"
    if not key.exists():
        tool = shutil.which("ssh-keygen")
        if tool is None:
            raise UsageError("OpenSSH is not installed on this machine (ssh-keygen was not found).")
        subprocess.run([tool, "-q", "-t", "ed25519", "-N", "", "-C", "kaglet", "-f", str(key)], check=True)
        if sys.platform == "win32":  # Windows' ssh refuses a key that others could read
            me = f"{os.environ.get('USERDOMAIN', '.')}\\{getpass.getuser()}"
            subprocess.run(
                ["icacls", str(key), "/inheritance:r", "/grant:r", f"{me}:F"], check=True, capture_output=True
            )
    return key


def _known_hosts(config: Config) -> Path:
    return private_dir(private_dir(home()) / "ssh") / f"{host_name(config)}.known"


def write_config(config: Config) -> Path:
    """One small ssh config per project, in the private store."""
    key = key_file()
    python = f'"{sys.executable}" -m kaglet --project "{config.root}" ssh-proxy'
    text = "\n".join(
        [
            f"Host {host_name(config)}",
            "  HostName kaggle-runtime",
            "  User root",
            f'  IdentityFile "{key.as_posix()}"',
            "  IdentitiesOnly yes",
            f"  ProxyCommand {python}",
            "  # Every session is a new machine; kaglet reads its key over its own connection and writes it here.",
            f"  HostKeyAlias {host_name(config)}",
            f'  UserKnownHostsFile "{_known_hosts(config).as_posix()}"',
            "  StrictHostKeyChecking yes",
            "  LogLevel ERROR",
            "",
        ]
    )
    path = key.parent / f"{host_name(config)}.conf"
    write_atomic(path, text.encode())
    return path


def include(path: Path) -> bool:
    """Add one Include line to ~/.ssh/config. Everything else there is left as it is. False if already there."""
    main = Path.home() / ".ssh" / "config"
    line = f'Include "{path.parent.as_posix()}/*.conf"'
    before = main.read_text("utf-8") if main.exists() else ""
    if line in before.splitlines():
        return False
    private_dir(main.parent) if not main.parent.exists() else None
    if before:
        shutil.copy2(main, main.with_name("config.before-kaglet"))
    write_atomic(main, f"{line}\n\n{before}".encode())  # Include must come before any Host block
    if os.name != "nt":
        main.chmod(0o600)
    return True


async def start_server(agent: AgentLink, config: Config) -> None:
    """Install it if needed, start it, and remember which key it has."""
    public = key_file().with_suffix(".pub").read_text("utf-8").strip()
    env = {"KAGLET_KEY": public, "KAGLET_PORT": str(PORT)}
    job = await jobs.start(agent, _SERVER, cwd="/", env=env, name="ssh server")
    follow, said = jobs.Follow(agent, job["id"]), b""
    async for piece in follow:
        said += piece
    lines = said.decode("utf-8", "replace").strip().splitlines() or ["no output"]
    key = lines[-1].partition("host key: ")[2]
    if follow.exit != 0 or not key:
        raise KagletError(
            f"The SSH server did not start: {lines[-1]}",
            code="ssh",
            hint="Installing it needs internet switched on in the notebook's settings.",
        )
    write_atomic(_known_hosts(config), f"{host_name(config)} {key}\n".encode())
