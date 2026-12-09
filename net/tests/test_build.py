import json
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from net import build, sync_source


class NetBuildTests(TestCase):
    def test_combined_source_extends_pinned_base_lock(self):
        base = json.loads((ROOT / "source.lock.json").read_text())
        net = sync_source.combined_lock()
        self.assertEqual(net["target"], "//net:net")
        self.assertEqual(net["repositories"][0]["revision"], base["repositories"][0]["revision"])
        inputs = set(net["repositories"][0]["paths"])
        self.assertTrue(set(base["repositories"][0]["paths"]).issubset(inputs))
        self.assertTrue({"net", "url", "crypto"}.issubset(inputs))
        for original in base["repositories"][1:]:
            self.assertIn(original, net["repositories"])

    def test_net_plan_uses_same_args_and_output_as_base(self):
        source = ROOT / "vendor/chromium-net"
        plan = build.chromium_base.make_plan(source, "chromium", linkage="shared",
                                             output_dir=source / "out/sh")
        with patch("builtins.print") as output:
            self.assertEqual(build.main(["plan"]), 0)
        self.assertEqual(json.loads(output.call_args.args[0]), dict(target="//net:net", **plan))

    def test_generated_headers_are_built_before_net(self):
        plan = dict(source="src", output="src/out/sh")
        report = dict(ninja="ninja.exe")
        targets = "gen/net/http/static_pins.h: action\n"
        targets += "".join(f"gen/perfetto/h{i}.h: phony\n" for i in range(150))
        targets += "gen/net/data.cc: phony\nobj/net/a.obj: cxx\nnet: phony\n"

        def ninja(command, **kwargs):
            if command[-2:] == ["targets", "all"]:
                return targets
            return "clang-cl /c tool.cc /Fotool.obj\n" if "static_pins" in command[-1] else "python gen.py\n"

        with patch.object(build.subprocess, "check_output", side_effect=ninja) as listing, \
             patch.object(build.chromium_base, "build") as run:
            build.build_net(plan, report, 4)
        self.assertEqual(listing.call_args_list[0].args[0][:4], ["ninja.exe", "-C", "src/out/sh", "-t"])
        batches = [c.kwargs["target"] for c in run.call_args_list]
        self.assertEqual([len(b) for b in batches[:-1]], [100, 50, 1])
        self.assertEqual(batches[0][0], "gen/perfetto/h0.h")
        self.assertEqual(batches[-2], ["gen/net/http/static_pins.h"])
        self.assertEqual(batches[-1], "net")
        self.assertTrue(all(name.endswith(".h") for b in batches[:-1] for name in b))
        self.assertTrue(all(c.kwargs["jobs"] == 4 for c in run.call_args_list))
