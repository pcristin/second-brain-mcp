#!/usr/bin/env python3
"""Install one pinned local inference model outside the memory vault."""
import argparse
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from second_brain_mcp import local_discovery, local_reader, local_reranker, local_translation


def install(destination, source=None, *, assets=local_reranker):
    if destination.is_symlink():
        raise ValueError("expected a dedicated directory")
    if destination.exists():
        for filename in assets.FILES:
            local_reranker.checked_bytes(destination / filename, assets.FILES)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        staging = Path(tmp) / "model"
        staging.mkdir(mode=0o700)
        for filename, (size, _) in assets.FILES.items():
            target = staging / filename
            if source:
                shutil.copyfile(source / filename, target)
            else:
                relative = "onnx/" + filename if filename.endswith(".onnx") else filename
                url = f"https://huggingface.co/{assets.MODEL}/resolve/{assets.REVISION}/{relative}"
                with urlopen(url, timeout=120) as response, target.open("xb") as output:
                    remaining = size + 1
                    while remaining > 0 and (data := response.read(min(remaining, 1024 * 1024))):
                        output.write(data)
                        remaining -= len(data)
            local_reranker.checked_bytes(target, assets.FILES)
            target.chmod(0o400)
        staging.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    models = parser.add_mutually_exclusive_group()
    models.add_argument("--reader", action="store_true", help="Install the local extractive reader")
    models.add_argument("--search", action="store_true", help="Install the local multilingual encoder")
    models.add_argument("--translation", action="store_true", help="Install the local Russian keyword model")
    parser.add_argument("--from-dir", type=Path, help="Local, flat directory with ONNX weights and tokenizer.json")
    args = parser.parse_args()
    assets = local_reader if args.reader else local_reranker
    if args.search:
        assets = local_discovery
    if args.translation:
        assets = local_translation
    install(args.destination.absolute(), args.from_dir, assets=assets)
    print(f"Verified {assets.MODEL} at revision {assets.REVISION}")


if __name__ == "__main__":
    main()
