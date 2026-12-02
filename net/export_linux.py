#!/usr/bin/env python3
"""Export a Linux x64 Release component build as ChromiumNet and ChromiumBase CMake packages."""

import argparse
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "base/scripts"))
import build_posix_sdk as posix
from export_sdk import check_destination, cmake_quote, contained
from sdk_metadata import parse_args
from sync_source import safe_path


def runtime_files(build, component):
    """Map deployed paths relative to the executable to their corresponding GN outputs."""
    probe = component + "_consumer"
    files = {}
    for entry in (build / (probe + ".runtime_deps")).read_text().splitlines():
        path = contained(build / entry, build)
        relative = safe_path(Path(entry).as_posix())
        if path == build / probe:
            continue
        paths = sorted(path.rglob("*")) if path.is_dir() else [path]
        for child in paths:
            if child.is_dir():
                continue
            if not child.is_file():
                raise FileNotFoundError(f"Missing GN runtime dependency: {child}")
            # Use the original SONAME (possibly a symlink) as the deployed DSO name.
            name = (relative / child.relative_to(path)).as_posix()
            if re.search(r"\.so(?:\.\d+)*$", name):
                name = Path(name).name
            if name in files and files[name] != child:
                raise ValueError(f"Conflicting GN runtime dependencies: {name}")
            files[name] = contained(child, build)
    if f"lib{component}.so" not in files:
        raise ValueError(f"Missing lib{component}.so in {probe}.runtime_deps")
    return files


def stage_runtime(stage, files):
    libs, data = [], []
    for name, path in files.items():
        if re.search(r"\.so(?:\.\d+)*$", name):
            with path.open("rb") as stream:
                header = stream.read(20)
            if header[:6] != b"\x7fELF\x02\x01" or header[16:20] != b"\x03\0\x3e\0":
                raise ValueError(f"Expected a Linux x86-64 ELF shared object: {path}")
            output = stage / "lib" / name
            libs.append(name)
        else:
            output = stage / "share/chromium-net" / name
            data.append(name)
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, output)
    return libs, data


def link_inputs(entry, build, source, stage, runtime_libs, llvm):
    probe_object = (build / entry["file"]).resolve()
    local, system = [], []
    for token in posix.link_tokens(entry, build):
        if token.startswith("-"):
            if re.fullmatch(r"-l[\w+.-]+", token):
                system.append(token)
            continue
        path = build / token
        if path.name in runtime_libs:
            local.append("lib/" + path.name)
        elif path.suffix in (".o", ".a", ".rlib") and path.resolve() != probe_object:
            path = contained(path, source)
            if path.is_relative_to(build):
                name = Path("lib/objects") / path.relative_to(build)
            else:
                name = Path("lib/toolchain") / path.relative_to(source)
            output = stage / name
            if not output.is_file():
                output.parent.mkdir(parents=True, exist_ok=True)
                with path.open("rb") as stream:
                    thin = stream.read(8) == b"!<thin>\n"
                if thin:
                    posix.merge_library([path], output.parent, name=output.name, llvm=llvm)
                else:
                    shutil.copy2(path, output)
            local.append(name.as_posix())
        elif re.search(r"\.so(?:\.\d+)*$", token):
            raise ValueError(f"GN link library absent from runtime dependencies: {token}")
    return local, system


def deployment(libs, data):
    lines = [
        "function(chromium_net_deploy_runtime target)",
        '  if(NOT TARGET "${target}")',
        '    message(FATAL_ERROR "Unknown executable target: ${target}")',
        "  endif()",
        '  get_target_property(_type "${target}" TYPE)',
        '  if(NOT _type STREQUAL "EXECUTABLE")',
        '    message(FATAL_ERROR "chromium_net_deploy_runtime expects an executable")',
        "  endif()",
        # Include caller-specified install search paths in addition to the deployed directory.
        '  set_property(TARGET "${target}" APPEND PROPERTY INSTALL_RPATH "$ORIGIN")',
        '  set_property(TARGET "${target}" PROPERTY BUILD_WITH_INSTALL_RPATH TRUE)',
        '  get_filename_component(_root "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../../.." ABSOLUTE)',
        '  add_custom_command(TARGET "${target}" POST_BUILD',
        '    COMMAND "${CMAKE_COMMAND}" -E copy_if_different',
    ]
    lines.extend('      "${_root}/lib/' + cmake_quote(name)[1:] for name in libs)
    lines += ['      "$<TARGET_FILE_DIR:${target}>" VERBATIM)']
    for name in data:
        directory = cmake_quote(Path(name).parent.as_posix())
        name = cmake_quote(name)
        lines += ['  add_custom_command(TARGET "${target}" POST_BUILD',
                  '    COMMAND "${CMAKE_COMMAND}" -E make_directory "$<TARGET_FILE_DIR:${target}>/' + directory[1:],
                  '    COMMAND "${CMAKE_COMMAND}" -E copy_if_different',
                  '      "${_root}/share/chromium-net/' + name[1:],
                  '      "$<TARGET_FILE_DIR:${target}>/' + name[1:] + ' VERBATIM)']
    return lines + ["endfunction()"]


def write_config(component, stage, target, source, build, local, system, libs, data):
    package = "Chromium" + component.capitalize()
    imported = f"{package}::{component}"
    includes, defines, flags = posix.consumer_compile_settings(target, stage, source, build)
    if "COMPONENT_BUILD" not in defines:
        raise ValueError(f"The {component} probe is not a component-build consumer")
    lines = [f"if(TARGET {imported})", "  return()", "endif()"]
    if component == "net":
        lines += ['get_filename_component(_base "${CMAKE_CURRENT_LIST_DIR}/../ChromiumBase" REALPATH)',
                  'if(TARGET ChromiumBase::base)',
                  '  get_target_property(_loaded ChromiumBase::base IMPORTED_LOCATION)',
                  '  get_filename_component(_expected "${_base}/../../../lib/libbase.so" REALPATH)',
                  '  get_filename_component(_loaded "${_loaded}" REALPATH)',
                  '  if(NOT _loaded STREQUAL _expected)',
                  '    message(FATAL_ERROR "ChromiumNet requires its bundled ChromiumBase SDK")',
                  '  endif()', 'else()', '  include("${_base}/ChromiumBaseConfig.cmake")', 'endif()']
    else:
        lines += ['if(NOT CMAKE_SYSTEM_NAME STREQUAL "Linux" OR NOT CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|amd64|AMD64)$")',
                  '  message(FATAL_ERROR "This Chromium SDK requires Linux x64")', 'endif()',
                  'if(NOT CMAKE_CXX_COMPILER_ID STREQUAL "Clang")',
                  '  message(FATAL_ERROR "Use the Chromium clang++ used to build this SDK")', 'endif()']
    lines += ['get_filename_component(_root "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)',
              f"add_library({imported} SHARED IMPORTED GLOBAL)",
              f'set_target_properties({imported} PROPERTIES IMPORTED_LOCATION "${{_root}}/lib/lib{component}.so" SYSTEM FALSE)']
    def add(command, items, paths=False):
        if items:
            lines.append(f"{command}({imported} INTERFACE")
            for item in items:
                quoted = cmake_quote(item)
                lines.append("  " + ('"${_root}/' + quoted[1:] if paths else quoted))
            lines.append(")")
    add("target_include_directories", includes, paths=True)
    add("target_compile_definitions", defines)
    add("target_compile_options", flags)
    add("target_link_options", ["-nostdlib++", "-fuse-ld=lld"])
    add("target_link_libraries", local, paths=True)
    if component == "net":
        add("target_link_libraries", ["ChromiumBase::base"])
    add("target_link_libraries", system)
    if component == "net":
        lines.extend(deployment(libs, data))
    directory = stage / "lib/cmake" / package
    directory.mkdir(parents=True, exist_ok=True)
    (directory / (package + "Config.cmake")).write_text("\n".join(lines) + "\n")


def export(source, build, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    build = contained(build, source / "out")
    check_destination(destination, [source])
    settings = parse_args((build / "args.gn").read_text())
    if (settings.get("is_component_build") is not True or settings.get("is_debug") is not False
            or settings.get("target_cpu", "x64") != "x64" or settings.get("target_os", "linux") != "linux"):
        raise ValueError("Linux net export requires a Linux x64 Release component build")
    targets = json.loads((build / "project.json").read_text())["targets"]
    compdb = json.loads(posix.output("ninja", "-t", "compdb", "link", cwd=build))
    entries = {Path(item["output"]).name: item for item in compdb}
    llvm = source / "third_party/llvm-build/Release+Asserts/bin"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".net-sdk-", dir=destination.parent) as temporary:
        stage = Path(temporary) / "sdk"
        posix.package_headers(stage, "shared", build, source=source)
        runtime = {}
        for component in ("base", "net"):
            for name, file in runtime_files(build, component).items():
                if name in runtime and runtime[name] != file:
                    raise ValueError(f"Conflicting base/net runtime files: {name}")
                runtime[name] = file
        libs, data = stage_runtime(stage, runtime)
        provided, provided_system = set(), set()
        all_inputs = []
        for component in ("base", "net"):
            probe = component + "_consumer"
            local, system = link_inputs(entries[probe], build, source, stage, libs, llvm)
            own = f"lib/lib{component}.so"
            if own not in local or (component == "net" and "lib/libbase_i18n.so" not in local):
                raise ValueError(f"Missing required link dependency of {probe}")
            direct = [p for p in local if p != own and p not in provided]
            write_config(component, stage, targets[f"//sdk_probe:{probe}"], source, build, direct,
                         [lib for lib in system if lib not in provided_system], libs, data)
            provided.update(local)
            provided_system.update(system)
            all_inputs.extend(local)
        manifest_file = stage / "sdk-manifest.json"
        manifest = json.loads(manifest_file.read_text())
        manifest.update(component="net", link_inputs=list(dict.fromkeys(all_inputs)),
                        runtime_files=["lib/" + name for name in libs] + ["share/chromium-net/" + name for name in data])
        manifest_file.write_text(json.dumps(manifest, indent=2) + "\n")
        check_destination(destination, [source])
        stage.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--build-dir", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("Run this exporter on Linux x64")
    try:
        print("Exported Linux SDK:", export(args.source, args.build_dir, args.destination))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"SDK export failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
