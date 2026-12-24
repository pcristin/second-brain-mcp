"""Initialize the two private Compose volumes, then run the unprivileged viewer."""
import fcntl
import os
from pathlib import Path
import secrets
import sys
from tempfile import NamedTemporaryFile


KEY = Path("/state/viewer.key")
SOCKET = Path("/run/viewer/viewer.sock")
USER = 10001


def main():
    # Docker creates named volumes as root. Give only these two directories
    # to the reader before dropping all privileges and opening any files.
    for directory in (KEY.parent, SOCKET.parent):
        os.chown(directory, USER, USER)
    os.setgroups([])
    os.setgid(USER)
    os.setuid(USER)
    os.umask(0o077)
    KEY.parent.chmod(0o700)
    SOCKET.parent.chmod(0o750)
    if sys.argv[1:] == ["key"]:
        if not sys.stdout.isatty():
            raise SystemExit("Display the key in a private terminal only.")
        print(KEY.read_text(encoding="ascii").strip())
        return
    if sys.argv[1:] == ["rotate-key"]:
        with NamedTemporaryFile(mode="w", dir=KEY.parent, delete=False) as replacement:
            replacement.write(secrets.token_hex(32) + "\n")
        os.replace(replacement.name, KEY)
        print("Restart the viewer to revoke existing sessions and apply the new key.")
        return

    # Keep the lock across exec so a second instance cannot replace a live socket.
    lock = os.open(SOCKET.parent / "owner.lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(lock, True)
    if not KEY.exists():
        with KEY.open("x", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32) + "\n")
    # A hard stop may have left a socket in this single-instance volume.
    if SOCKET.is_socket():
        SOCKET.unlink()
    os.execv(sys.executable, [
        sys.executable, "-I", "-B", "-S", "/app/scripts/view_wiki.py",
        "--https-origin", os.environ["VIEWER_ORIGIN"], "--socket", str(SOCKET),
        "--key-file", str(KEY), *sys.argv[1:],
    ])


if __name__ == "__main__":
    main()
