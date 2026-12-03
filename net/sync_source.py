"""Prepare a pinned Chromium snapshot containing the base and net targets."""

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "base/scripts"))
from sync_source import synchronize, validate_lock


def combined_lock(host=None):
    lock = json.loads((ROOT / "source.lock.json").read_text())
    extra = json.loads((ROOT / "net/source-extra.json").read_text())
    if host == "Linux":
        from build_posix_sdk import source_lock

        linux_base = source_lock("Linux")
        by_name = {repo["name"]: repo for repo in extra["repositories"]}
        common = {repo["name"] for repo in lock["repositories"]}
        for repo in linux_base["repositories"]:
            if repo["name"] in common:
                continue
            shared = by_name.get(repo["name"])
            if shared is None:
                extra["repositories"].append(repo)
            else:
                if any(repo[key] != shared[key] for key in ("url", "destination", "revision")):
                    raise ValueError(f"Incompatible Linux dependency: {repo['name']}")
                shared["paths"] = sorted(set(shared["paths"] + repo["paths"]))
        extra["paths"].extend(extra["linux_paths"])
    elif host is not None and host != "Windows":
        raise ValueError(f"Unsupported net source platform: {host}")
    chromium = lock["repositories"][0]
    if extra["revision"] != chromium["revision"]:
        raise ValueError("Update the net source selections for the pinned base revision")
    chromium["paths"] = sorted(set(chromium["paths"] + extra["paths"]))
    lock["repositories"].extend(extra["repositories"])
    lock["target"] = "//net:net"
    validate_lock(lock)
    return lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=ROOT / "vendor/chromium-net")
    parser.add_argument("--cache", type=Path, default=ROOT / ".cache/standalone")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        overlay = Path(directory)
        for source in (ROOT / "standalone", ROOT / "net/standalone"):
            shutil.copytree(source, overlay, dirs_exist_ok=True)
        synchronize(combined_lock(), args.destination, args.cache, overlay)


if __name__ == "__main__":
    main()
