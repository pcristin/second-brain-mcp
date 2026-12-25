"""Reject stale peer environments before measuring either library."""
from hashlib import sha256
import json
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
LOCKS = ("package.json", "package-lock.json", "requirements.txt")
RECEIPT = "benchmark-install.json"


def lock_hashes(location=HERE):
    return {name: sha256((location / name).read_bytes()).hexdigest() for name in LOCKS}


def metadata_hash(root, files):
    digest = sha256()
    paths = sorted(files)
    if not paths:
        raise ValueError("missing package metadata")
    for item in paths:
        digest.update(item.relative_to(root).as_posix().encode() + b"\0" + sha256(item.read_bytes()).digest())
    return digest.hexdigest()


def fingerprint(root):
    locks = lock_hashes(root)
    if locks != lock_hashes():
        raise ValueError("different dependency locks")
    return {
        "locks": locks,
        "python_metadata_sha256": metadata_hash(
            root, root.glob(".venv/lib/python3.12/site-packages/*.dist-info/METADATA")),
        "node_metadata_sha256": metadata_hash(root, (root / "node_modules").rglob("package.json")),
    }


def stamp(root):
    receipt = fingerprint(root)
    with (root / RECEIPT).open("x", encoding="utf-8") as file:
        file.write(json.dumps(receipt, sort_keys=True) + "\n")


def verify(root):
    if not root:
        raise ValueError("missing peer installation")
    root = Path(root)
    try:
        expected = json.loads((root / RECEIPT).read_bytes())
        actual = fingerprint(root)
    except OSError:
        raise ValueError("incomplete peer installation") from None
    if actual != expected:
        raise ValueError("installed packages changed")
    return actual


if __name__ == "__main__":
    stamp(Path(sys.argv[1]))
