import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from net import export_linux as exporter


class LinuxNetExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "src"
        self.build = self.source / "out/component"
        (self.build / "gen/net").mkdir(parents=True)
        (self.build / "gen/net/buildflags.h").write_text("#define NET_FLAG 1\n")
        files = ["net/client.h", "third_party/libc++/src/include/vector", "third_party/libc++abi/src/include/cxxabi.h"]
        for name in files:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        inventory = dict(revision="test", lock={"target": "//net:net"}, files=dict.fromkeys(files, "test"))
        (self.source / ".chromium-source.json").write_text(json.dumps(inventory))
        (self.build / "args.gn").write_text("is_debug = false\nis_component_build = true\n")
        target = dict(include_dirs=["//", "//out/component/gen"], defines=["COMPONENT_BUILD"],
                      cflags=["-fno-rtti"], cflags_cc=["-std=c++20"])
        targets = {f"//sdk_probe:{name}_consumer": target for name in ("base", "net")}
        (self.build / "project.json").write_text(json.dumps(dict(targets=targets)))
        elf_header = b"\x7fELF\x02\x01" + b"\0" * 10 + b"\x03\0\x3e\0"
        for name in ("base", "base_i18n", "net", "private"):
            (self.build / f"lib{name}.so").write_bytes(elf_header)
        (self.build / "resources").mkdir()
        (self.build / "resources/icudtl.dat").write_bytes(b"icu")
        (self.build / "base_consumer.runtime_deps").write_text("./base_consumer\nlibbase.so\n")
        (self.build / "net_consumer.runtime_deps").write_text(
            "./net_consumer\nlibnet.so\nlibbase_i18n.so\nlibbase.so\nlibprivate.so\nresources/icudtl.dat\n")
        self.compdb = []
        for name, links in (("base", "libbase.so"), ("net", "libnet.so libbase_i18n.so libbase.so")):
            probe = name + "_consumer"
            (self.build / (probe + ".rsp")).write_text(probe + ".o " + links + " -ldl")
            self.compdb.append(dict(output=probe, file=probe + ".o", command=f"clang++ @{probe}.rsp"))
        self.sdk = self.root / "export"

    def export(self):
        def command(*args, **kwargs):
            return "clang version test\n" if args[-1] == "--version" else json.dumps(self.compdb)
        with patch.object(exporter.posix, "output", side_effect=command):
            return exporter.export(self.source, self.build, self.sdk)

    def test_exports_public_and_runtime_only_libraries_and_generated_headers(self):
        self.assertEqual(self.export(), self.sdk)
        config = (self.sdk / "lib/cmake/ChromiumNet/ChromiumNetConfig.cmake").read_text()
        link_section = config.partition("function(chromium_net_deploy_runtime")[0]
        self.assertIn("ChromiumBase::base", link_section)
        self.assertIn("libbase_i18n.so", link_section)
        self.assertNotIn("libprivate.so", link_section)
        self.assertNotIn(str(self.build), config)
        manifest = json.loads((self.sdk / "sdk-manifest.json").read_text())
        self.assertIn("lib/libprivate.so", manifest["runtime_files"])
        self.assertNotIn("lib/libprivate.so", manifest["link_inputs"])
        self.assertEqual((self.sdk / "share/chromium-net/resources/icudtl.dat").read_bytes(), b"icu")
        self.assertTrue((self.sdk / "include/generated/net/buildflags.h").is_file())

    def test_required_libraries_and_containment(self):
        (self.build / "net_consumer.rsp").write_text("net_consumer.o libnet.so libbase.so")
        with self.assertRaisesRegex(ValueError, "link dependency"):
            self.export()
        self.assertFalse(self.sdk.exists())
        (self.build / "net_consumer.runtime_deps").write_text("../outside\n")
        with self.assertRaisesRegex(ValueError, "escapes"):
            self.export()
        self.assertFalse(self.sdk.exists())

    @unittest.skipUnless(platform.system() == "Linux" and all(shutil.which(tool) for tool in
                         ("clang++", "ld.lld", "ninja", "cmake", "readelf")), "requires Linux Clang, LLD, Ninja and CMake")
    def test_relocated_consumer_uses_origin_for_transitive_dso_and_deploys_data(self):
        clang = shutil.which("clang++")
        def compile_library(name, body, dependencies=()):
            path = self.root / (name + ".cc")
            path.write_text(body)
            subprocess.run([clang, "-shared", "-fPIC", path, "-o", self.build / f"lib{name}.so",
                            f"-Wl,-soname,lib{name}.so", "-Wl,-rpath,$ORIGIN", f"-L{self.build}",
                            *("-l" + lib for lib in dependencies)], check=True)
        compile_library("base", 'extern "C" int base_value() { return 3; }')
        compile_library("base_i18n", 'extern "C" int init() { return 5; }')
        compile_library("private", 'extern "C" int private_value() { return 7; }')
        compile_library("net", 'extern "C" int private_value(); extern "C" int net_value() { return private_value(); }',
                        ["private"])
        self.export()
        sdk = self.root / "SDK with spaces"
        self.sdk.rename(sdk)
        app = self.root / "sample"
        app.mkdir()
        (app / "main.cc").write_text('#include "net/buildflags.h"\nextern "C" int base_value(), net_value(), init();\n'
                                     'int main() { return NET_FLAG + base_value() + net_value() + init() == 16 ? 0 : 1; }')
        (app / "CMakeLists.txt").write_text('cmake_minimum_required(VERSION 3.25)\nproject(sample LANGUAGES CXX)\n'
            'find_package(ChromiumNet CONFIG REQUIRED)\nadd_executable(sample main.cc)\n'
            'target_link_libraries(sample PRIVATE ChromiumNet::net)\nchromium_net_deploy_runtime(sample)\n')
        output = self.root / "cmake-build"
        subprocess.run(["cmake", "-S", app, "-B", output, "-G", "Ninja", f"-DCMAKE_PREFIX_PATH={sdk}",
                        f"-DCMAKE_CXX_COMPILER={clang}"], check=True)
        subprocess.run(["cmake", "--build", output], check=True)
        deployed = self.root / "run"
        output.rename(deployed)
        sdk.rename(self.root / "sdk-unavailable")
        self.build.rename(self.root / "gn-unavailable")
        env = os.environ.copy()
        env.pop("LD_LIBRARY_PATH", None)
        subprocess.run([deployed / "sample"], cwd=deployed, env=env, check=True)
        dynamic = subprocess.check_output(["readelf", "-d", deployed / "sample"], text=True)
        self.assertIn("[$ORIGIN]", dynamic)
        self.assertNotIn(str(sdk), dynamic)
        self.assertEqual((deployed / "resources/icudtl.dat").read_bytes(), b"icu")


if __name__ == "__main__":
    unittest.main()
