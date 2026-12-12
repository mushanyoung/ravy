"""Report OpenSSH's authenticated identity on Herdr's existing bootstrap connection."""

import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

# LogVerbose targets these functions without -v, which would leave the
# background ControlPersist master holding Herdr's stderr pipe open.
TRACE = ",".join(
    name + "():*"
    for name in (
        "ssh.c:load_public_identity_files",
        "sshconnect2.c:input_userauth_pk_ok",
        "sshconnect2.c:userauth_pubkey",
        "sshconnect2.c:ssh_userauth2",
        "mux.c:muxclient",
        "mux.c:mux_client_request_alive",
    )
)
EVENT = re.compile(
    rb"^(debug[123]: )?(?:ssh|sshconnect2|mux)\.c:(\w+)\(\):\d+ "
    rb"\((?:bin=[^,]+, )?pid=(\d+)\): (.*)"
)
IDENTITY = re.compile(r"(.+) (\S+) ((?:SHA256|MD5):\S+)(.*)")


def describe(identity: str, files: set[str]) -> str:
    match = IDENTITY.fullmatch(identity)
    if not match:
        return "unknown"
    path, kind, fingerprint, flags = match.groups()
    if "agent" in flags.split() and path not in files:
        # An agent comment isn't evidence of a private key file.
        return f"agent {kind} {fingerprint}"
    source = ", agent" if "agent" in flags.split() else ""
    return f"{path} ({kind}{source})"


def receipt(path: str, pid: str, identity: str, launch: int) -> str:
    """Bind one private receipt to the actual master, never to a hostname alone."""
    try:
        sock = Path(path)
        if not sock.is_socket():
            return ""
        info = sock.stat()
        master = [pid, info.st_dev, info.st_ino, info.st_ctime_ns]
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        folder = cache / "ravy" / "cloudtop"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        record = folder / hashlib.sha256(os.fsencode(path)).hexdigest()
        if not identity:
            identity = "unknown"
            if record.exists():
                saved = json.loads(record.read_text())
                if saved["master"] == master:
                    if saved["launch"] == launch:
                        return ""
                    identity = saved["identity"]
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
            json.dump(dict(master=master, identity=identity, launch=launch), out)
        os.replace(out.name, record)
        return f"{identity} (reused connection)"
    except (OSError, ValueError, TypeError, KeyError):
        return "unknown (reused connection)"


def relay(stream, output, ssh_pid: int, launch: int) -> None:
    files: set[str] = set()
    candidate = identity = control = ""
    for line in stream:
        match = EVENT.match(line.rstrip(b"\r\n"))
        if not match or int(match[3]) != ssh_pid:
            output.write(line)
            output.flush()
            continue
        debug, function, _, data = match.groups()
        message = data.decode(errors="replace")
        report = ""
        if not debug and not message.startswith("Authenticated to "):
            output.write(data + b"\n")
            output.flush()
            continue
        if function == b"load_public_identity_files":
            file = re.fullmatch(r"identity file (.+) type [0-9]+", message)
            if file:
                files.add(file[1])
        elif function == b"userauth_pubkey":
            if message.startswith("Offering public key: "):
                candidate = ""
            elif message.startswith("Trying private key: "):
                candidate = message[len("Trying private key: ") :]
        elif function == b"input_userauth_pk_ok" and message.startswith(
            "Server accepts key: "
        ):
            candidate = describe(message[len("Server accepts key: ") :], files)
        elif function == b"ssh_userauth2" and message.startswith("Authenticated to "):
            if message.endswith('using "publickey".'):
                identity = candidate or "unknown"
                report = identity
        elif function == b"muxclient" and message.startswith(
            "auto-mux: Trying existing master at '"
        ):
            control = message.split("'", 1)[1].rstrip("'")
        elif function == b"mux_client_request_alive" and message.startswith(
            "done pid = "
        ):
            if control:
                cached = receipt(control, message.split()[-1], identity, launch)
                if not identity:
                    report = cached
        if report:
            safe = "".join(c if c.isprintable() else "?" for c in report)
            output.write(f"[cloudtop] SSH key: {safe}\n".encode())
            output.flush()


def main() -> None:
    ssh_pid, launch = os.getpid(), os.getppid()
    read_fd, write_fd = os.pipe()
    if os.fork() == 0:
        os.close(write_fd)
        os.close(0)
        os.close(1)
        with os.fdopen(read_fd, "rb") as stream:
            relay(stream, sys.stderr.buffer, ssh_pid, launch)
        os._exit(0)
    os.close(read_fd)
    os.dup2(write_fd, 2)
    os.close(write_fd)
    os.execvp("ssh", ["ssh", "-oLogVerbose=" + TRACE, *sys.argv[1:]])


if __name__ == "__main__":
    main()
