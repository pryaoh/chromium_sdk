import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from net import build_linux
import build_posix_sdk


class LinuxDriverTests(unittest.TestCase):
    def test_linux_lock_shares_chromium_and_icu_pins_with_windows(self):
        windows = build_linux.combined_lock("Windows")
        linux = build_linux.combined_lock("Linux")
        linux_repos = {r["name"]: r for r in linux["repositories"]}
        self.assertEqual(len(linux_repos), len(linux["repositories"]))
        for repo in windows["repositories"]:
            selected = linux_repos[repo["name"]]
            self.assertEqual(selected["revision"], repo["revision"])
            self.assertTrue(set(repo["paths"]).issubset(selected["paths"]))
        self.assertIn("lss", linux_repos)
        self.assertIn("dbus", linux["repositories"][0]["paths"])
        self.assertNotIn("dbus", windows["repositories"][0]["paths"])

    def test_pinned_installers_use_the_selected_source_and_work_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "src"
            source.mkdir()
            (source / "DEPS").write_text("'gn_version': 'git_revision:fixture'")
            with zipfile.ZipFile(work / "gn.zip", "w") as archive:
                archive.writestr("gn", b"gn")
            with patch.object(build_posix_sdk, "run") as run:
                build_linux.install_tools("Linux", source=source, work=work)
            self.assertTrue(run.call_args_list[0].args[-1].endswith("/linux-amd64/+/git_revision:fixture"))
            self.assertEqual([c.args[1] for c in run.call_args_list[1:]],
                             ["tools/clang/scripts/update.py", "tools/rust/update_rust.py"])
            self.assertTrue(all(c.kwargs["cwd"] == source for c in run.call_args_list))
            self.assertEqual((work / "gn").read_bytes(), b"gn")

    def test_reuse_requires_locked_sources_and_current_overlays(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "src"
            source.mkdir()
            (source / "DEPS").write_text("locked")
            lock = {"repositories": [{"revision": "pinned"}]}
            overlay = Path(directory) / "overlay"
            overlay.mkdir()
            (overlay / "BUILD.gn").write_text("net")
            (source / "BUILD.gn").write_text("net")
            inventory = dict(schema=1, revision="pinned", lock=lock,
                             files={p.name: build_linux.sha256(p) for p in source.iterdir()})
            (source / build_linux.INVENTORY).write_text(json.dumps(inventory))
            with self.assertRaisesRegex(ValueError, "--reuse"):
                build_linux.prepare_source(source, directory, lock, overlay, False)
            build_linux.prepare_source(source, directory, lock, overlay, True)
            (overlay / "BUILD.gn").write_text("updated")
            with self.assertRaisesRegex(ValueError, "overlay"):
                build_linux.prepare_source(source, directory, lock, overlay, True)
            (overlay / "BUILD.gn").write_text("net")
            (source / "DEPS").write_text("modified")
            with self.assertRaisesRegex(ValueError, "DEPS"):
                build_linux.prepare_source(source, directory, lock, overlay, True)

    def test_build_orders_generated_headers_before_both_export_probes(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            gn = source / "gn"
            targets = "gen/perfetto/table.h: stamp\ngen/rust/bridge.h: action\nobj/net.o: cxx\n"
            with patch.object(build_linux.subprocess, "run") as run, \
                 patch.object(build_linux.subprocess, "check_output", return_value=targets):
                build = build_linux.configure_and_build(source, gn, 3)
            commands = [c.args[0] for c in run.call_args_list]
            gn_command, headers, probes = commands
            self.assertIn("--ide=json", gn_command)
            self.assertIn("is_component_build=true", " ".join(map(str, gn_command)))
            self.assertIn("gen/perfetto/table.h", headers)
            self.assertIn("gen/rust/bridge.h", headers)
            self.assertNotIn("obj/net.o", headers)
            self.assertIn("keeprsp", probes)
            self.assertEqual(probes[-2:], ["base_consumer", "net_consumer"])
            self.assertIn(build, probes)
            self.assertIn("3", probes)

    def test_incompatible_existing_output_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            build = source / "out/net-shared"
            build.mkdir(parents=True)
            args = build / "args.gn"
            args.write_text("is_component_build=false\n")
            with self.assertRaisesRegex(ValueError, "different GN arguments"):
                build_linux.configure_and_build(source, source / "gn", 1)
            self.assertEqual(args.read_text(), "is_component_build=false\n")


if __name__ == "__main__":
    unittest.main()
