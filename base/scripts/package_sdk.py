"""Package a Chromium SDK and run its CMake sample against the extracted archive."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]


def archive_and_extract(sdk, work, name, linux_net):
    relocated = work / "relocated sdk"
    relocated.mkdir()
    if linux_net:
        archive = work / f"{name}.tar.gz"
        subprocess.run(["tar", "-czf", archive, "-C", sdk, "."], check=True)
        subprocess.run(["tar", "-xzf", archive, "-C", relocated], check=True)
    else:
        archive = work / f"{name}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=4) as package:
            for path in sorted(sdk.rglob("*")):
                if path.is_file():
                    package.write(path, path.relative_to(sdk))
        with zipfile.ZipFile(archive) as package:
            package.extractall(relocated)
    return archive, relocated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=["windows-x64", "linux-x64", "macos-arm64"])
    parser.add_argument("--linkage", choices=["static", "shared"], default="static")
    parser.add_argument("--component", choices=["base", "net"], default="base")
    args = parser.parse_args()
    is_net = args.component == "net"
    if is_net and (args.linkage != "shared" or args.platform == "macos-arm64"):
        parser.error("net requires Windows x64 or Linux x64 and shared linkage")
    native = {("Windows", "amd64"): "windows-x64", ("Linux", "x86_64"): "linux-x64",
              ("Darwin", "arm64"): "macos-arm64"}
    if args.platform != native.get((platform.system(), platform.machine().lower())):
        raise SystemExit("Archive platform must match the native build host")
    output = ROOT / "out/release"
    output.mkdir(parents=True, exist_ok=True)
    sdk = ROOT / "out" / ("net-sdk" if is_net else f"{args.linkage}-sdk")
    package_name = "ChromiumNet" if is_net else "ChromiumBase"
    if not (sdk / "lib/cmake" / package_name / f"{package_name}Config.cmake").is_file():
        raise SystemExit("Missing exported CMake SDK")
    with tempfile.TemporaryDirectory(dir=output) as temp:
        work = Path(temp)
        name = f"chromium-{args.component}-{args.platform}-{args.linkage}"
        archive, relocated = archive_and_extract(sdk, work, name, is_net and args.platform == "linux-x64")
        cmake = shutil.which("cmake")
        env = os.environ.copy()
        build = work / "consumer"
        options = [f"-DCMAKE_PREFIX_PATH={relocated}", "-DCMAKE_BUILD_TYPE=Release"]
        sample = "sse_client" if is_net else "hello_base"
        executable = sample
        if args.platform == "windows-x64":
            executable += ".exe"
            options += [f"-DCMAKE_TOOLCHAIN_FILE={relocated}/lib/cmake/ChromiumBase/chromium-base-toolchain.cmake",
                        f"-DCHROMIUM_BASE_LLVM_ROOT={ROOT}/.tools/chromium-llvm",
                        f"-DCMAKE_MAKE_PROGRAM={ROOT}/.tools/ninja/ninja.exe"]
            build_name = "sh" if args.linkage == "shared" else "s"
            entries = (ROOT / "vendor/chromium/out" / build_name / "environment.x64").read_bytes().decode().split("\0")
            env.update(entry.split("=", 1) for entry in entries if "=" in entry)
        else:
            clang = ROOT / "out/native/src/third_party/llvm-build/Release+Asserts/bin/clang++"
            options.append(f"-DCMAKE_CXX_COMPILER={clang}")
            if args.linkage == "shared":
                # Exercise the consumer's own runtime search paths.
                for key in ("LD_LIBRARY_PATH", "LD_PRELOAD", "DYLD_LIBRARY_PATH",
                            "DYLD_FALLBACK_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES"):
                    env.pop(key, None)
        subprocess.run([cmake, "-S", ROOT / args.component / "samples" / sample, "-B", build,
                        "-G", "Ninja", *options], env=env, check=True)
        subprocess.run([cmake, "--build", build], env=env, check=True)
        if is_net:
            subprocess.run([sys.executable, ROOT / "net/tests/verify_stream.py", build / executable],
                           cwd=work, env=env, check=True)
        else:
            verify_base(build / "bin" / executable, args, relocated, work, env)
        archive.replace(output / archive.name)


def verify_base(program, args, relocated, work, env):
    result = subprocess.check_output([program, "--name=SDK"], cwd=work, env=env, text=True)
    if json.loads(result) != {"greeting": "Hello, SDK!", "upper_name": "SDK"}:
        raise ValueError(f"Unexpected sample output: {result}")
    if args.linkage == "shared" and args.platform == "windows-x64":
        dumpbin = shutil.which("dumpbin.exe", path=env["PATH"])
        if not dumpbin:
            raise SystemExit("Missing dumpbin.exe in the Windows build environment")
        subprocess.run([sys.executable, ROOT / "base/tests/verify_dll_runtime.py",
                        "--sdk", relocated, "--executable", program,
                        "--deployment", work / "deployment", "--dumpbin", dumpbin],
                       env=env, check=True)
    elif args.linkage == "shared":
        if args.platform == "macos-arm64":
            deps = subprocess.check_output(["otool", "-L", program], text=True)
            base_dependency = "@rpath/libbase.dylib"
        else:
            deps = subprocess.check_output(["readelf", "-d", program],
                                           env=dict(env, LC_ALL="C"), text=True)
            base_dependency = "Shared library: [libbase.so]"
        if base_dependency not in deps:
            raise ValueError(f"Sample does not dynamically link Chromium base:\n{deps}")


if __name__ == "__main__":
    main()
