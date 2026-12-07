#!/usr/bin/env python3
"""The on-device PGO run's launch settings and its app; no device or game."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("android_pgo_run", REPO / "scripts/android/pgo_run.py")
pgo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pgo)


class LaunchEnv(unittest.TestCase):
    def test_the_profile_and_the_budget_are_all_a_hand_run_sets(self):
        remote = "/sdcard/Android/data/dev.bluewake.BlueWake/files/pgo/sea"
        self.assertEqual(pgo.launch_env(remote, 9000),
                         [f"LLVM_PROFILE_FILE={remote}/%m-%p.profraw", "BLUEWAKE_MAX_RETRACES=9000"])

    def test_a_hand_run_is_not_headless_and_not_unpaced(self):
        # The counts are of the scene the player plays: drawing and pacing, at
        # the player's pace, on the player's card.
        env = pgo.launch_env("/sdcard/Android/data/dev.bluewake.BlueWake/files/pgo/sea", 9000)
        self.assertEqual([e for e in env if e.startswith(("BLUEWAKE_RENDERER=", "BLUEWAKE_WALL_PACE=",
                                                          "BLUEWAKE_SETTINGS=", "BLUEWAKE_CARD_PATH="))], [])

    def test_extra_settings_come_after_the_run_s_own(self):
        env = pgo.launch_env("/files/pgo/sea", 600, ["BLUEWAKE_DIRECT_GATE=1"])
        self.assertEqual(env[-1], "BLUEWAKE_DIRECT_GATE=1")
        self.assertEqual(env[1], "BLUEWAKE_MAX_RETRACES=600")


class Package(unittest.TestCase):
    """The app the run talks to is the one the build was made as (--package)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "build/android/pgo-sea"

    def test_the_build_s_package_beside_the_run_directory_is_used(self):
        provenance = self.out.parent / "BuilderProvenance.json"
        provenance.parent.mkdir(parents=True)
        provenance.write_text(json.dumps({"package": "dev.bluewake.Other"}))
        self.assertEqual(pgo.resolve_package(None, self.out), "dev.bluewake.Other")

    def test_an_explicit_package_wins(self):
        provenance = self.out.parent / "BuilderProvenance.json"
        provenance.parent.mkdir(parents=True)
        provenance.write_text(json.dumps({"package": "dev.bluewake.Other"}))
        self.assertEqual(pgo.resolve_package("dev.bluewake.Given", self.out), "dev.bluewake.Given")

    def test_without_a_build_it_is_the_default_package(self):
        self.assertEqual(pgo.resolve_package(None, self.out), pgo.install.DEFAULT_PACKAGE)


if __name__ == "__main__":
    unittest.main()
