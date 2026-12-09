"""Build and export the pinned Chromium net and base shared SDK on Linux x86_64."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "base/scripts"))

from base.scripts.export_sdk import is_header
from build_posix_sdk import install_tools
from net.sync_source import combined_lock
from sdk_metadata import parse_args
from sync_source import INVENTORY, safe_path, sha256, synchronize


GN_ARGS = ("is_debug=false", "is_component_build=true", "symbol_level=0",
           "use_remoteexec=false", "use_clang_modules=false", "use_sysroot=false",
           "use_mold=false", "use_glib=false", "use_gio=false", "use_udev=false",
           "icu_use_data_file=false")


def prepare_source(source, cache, lock, overlay, reuse):
    if not source.exists():
        synchronize(lock, source, cache, overlay)
        return
    if not reuse:
        raise ValueError(f"Source already exists: {source}. Pass --reuse to continue the same build.")
    inventory = json.loads((source / INVENTORY).read_text(encoding="utf-8"))
    if (inventory.get("schema") != 1 or inventory.get("lock") != lock or
            inventory.get("revision") != lock["repositories"][0]["revision"] or not inventory.get("files")):
        raise ValueError(f"Snapshot does not match the pinned Linux net lock: {source}")
    files = inventory["files"]
    for path in overlay.rglob("*"):
        if path.is_file() and files.get(path.relative_to(overlay).as_posix()) != sha256(path):
            raise ValueError(f"Snapshot has an outdated GN overlay: {path.relative_to(overlay)}")
    # The pinned updaters install LLVM and Rust inside the tree after sync.
    # Verify the archived inputs independently of those tool installations.
    root = source.resolve()
    for name, digest in files.items():
        path = source / safe_path(name)
        if not path.resolve().is_relative_to(root) or not path.is_file() or sha256(path) != digest:
            raise ValueError(f"Pinned Linux net source changed: {name}")


def configure_and_build(source, gn, jobs):
    build = source / "out/net-shared"
    # Compare canonical paths so Windows 8.3 short names do not look like links.
    if build.resolve() != source.resolve() / "out/net-shared":
        raise ValueError(f"Build directory resolves to a different path: {build}")
    if build.exists() and any(build.iterdir()):
        args = build / "args.gn"
        if not args.is_file() or parse_args(args.read_text()) != parse_args("\n".join(GN_ARGS)):
            raise ValueError(f"Existing build uses different GN arguments: {build}")
    subprocess.run([gn, "gen", build, "--args=" + " ".join(GN_ARGS),
                    "--ide=json", "--fail-on-unused-args"], cwd=source, check=True)
    targets = subprocess.check_output(["ninja", "-C", build, "-t", "targets", "all"], text=True)
    headers = [name for line in targets.splitlines()
               if (name := line.rpartition(": ")[0]).startswith("gen/") and is_header(name)]
    ninja = ["ninja", "-d", "keeprsp", "-C", build, "-j", str(jobs)]
    # This revision consumes generated Rust bridge and Perfetto headers without
    # a complete set of ordering edges. Bound each command's argument length.
    for start in range(0, len(headers), 100):
        subprocess.run([*ninja, *headers[start:start + 100]], check=True)
    subprocess.run([*ninja, "base_consumer", "net_consumer"], check=True)
    return build


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, default=ROOT / "out/net-linux",
                        help="directory for GN and the default source tree")
    parser.add_argument("--source", type=Path, help="snapshot directory (default: <work-dir>/src)")
    parser.add_argument("--destination", type=Path, default=ROOT / "out/net-linux-sdk")
    parser.add_argument("--cache", type=Path, default=ROOT / ".cache/standalone")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--reuse", action="store_true", help="verify and resume an existing source/build")
    args = parser.parse_args(argv)
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        parser.error("Requires native Linux x86_64")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    work, cache, sdk = args.work_dir.resolve(), args.cache.resolve(), args.destination.resolve()
    source = (args.source or work / "src").resolve()
    if (sdk.exists() or args.destination.is_symlink() or sdk.is_relative_to(source) or
            sdk.is_relative_to(cache) or source.is_relative_to(sdk) or
            work.is_relative_to(sdk) or cache.is_relative_to(sdk)):
        parser.error(f"Use a fresh SDK destination outside the source and cache: {sdk}")
    if work.is_relative_to(source) or cache.is_relative_to(source) or source.is_relative_to(cache):
        parser.error("Keep the source tree separate from the GN tools and Git cache")
    import fcntl
    from net.export_linux import export
    work.mkdir(parents=True, exist_ok=True)
    source.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as guards:
        # A different --work-dir can still point at the same --source.
        for path in (work / ".net-linux.lock", source.with_name(source.name + ".net-linux.lock")):
            guard = guards.enter_context(path.open("a+b"))
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.error(f"Another Linux net build holds {path}")
        if not args.reuse and any((work / name).exists() for name in ("gn", "gn.zip")):
            parser.error("GN is already present in --work-dir. Use a fresh directory or pass --reuse.")
        with tempfile.TemporaryDirectory() as temporary:
            overlay = Path(temporary)
            for path in (ROOT / "standalone", ROOT / "net/standalone"):
                shutil.copytree(path, overlay, dirs_exist_ok=True)
            prepare_source(source, cache, combined_lock("Linux"), overlay, args.reuse)
        install_tools("Linux", work=work, source=source)
        build = configure_and_build(source, work / "gn", args.jobs)
        sdk.parent.mkdir(parents=True, exist_ok=True)
        export(source, build, sdk)
    print(f"Exported Linux x86_64 SDK: {sdk}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Linux net SDK failed: {error}")
