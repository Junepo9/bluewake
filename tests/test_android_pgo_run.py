#!/usr/bin/env python3
"""The on-device PGO run's launch settings and its app; no device or game."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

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


class Cpu(unittest.TestCase):
    """The rebuild is named with the -mcpu the build beside the run was made with."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "build/android/pgo-sea"

    def write_provenance(self, record):
        provenance = self.out.parent / "BuilderProvenance.json"
        provenance.parent.mkdir(parents=True, exist_ok=True)
        provenance.write_text(json.dumps(record))

    def test_the_build_s_cpu_names_the_rebuild(self):
        self.write_provenance({"package": "dev.bluewake.BlueWake", "cpu": "cortex-a73"})
        self.assertEqual(pgo.resolve_cpu(None, self.out), "cortex-a73")

    def test_an_explicit_cpu_wins(self):
        self.write_provenance({"cpu": "cortex-a73"})
        self.assertEqual(pgo.resolve_cpu("cortex-a78", self.out), "cortex-a78")

    def test_without_a_build_the_builder_s_own_default_applies(self):
        self.assertIsNone(pgo.resolve_cpu(None, self.out))

    def test_a_build_without_a_cpu_leaves_it_to_the_builder(self):
        self.write_provenance({"package": "dev.bluewake.BlueWake"})
        self.assertIsNone(pgo.resolve_cpu(None, self.out))


class InstalledModule(unittest.TestCase):
    """The module the app has installed is checked before the scene, not when the
    run ends with no profile to write and the scene wasted."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.apk = Path(self.tmp.name) / "app.apk"

    def write_apk(self, module):
        with zipfile.ZipFile(self.apk, "w") as apk:
            if module is not None:
                apk.writestr(f"lib/arm64-v8a/{pgo.ab.MODULE}", module)

    def test_the_training_apk_s_module_is_instrumented(self):
        # profile_flush.c's writer, which only the -fprofile-instr-generate build adds.
        self.write_apk(b"\x7fELF....bluewake_profile_write....__llvm_profile_write_file")
        self.assertTrue(pgo.module_is_instrumented(self.apk))

    def test_the_real_apk_s_module_is_not(self):
        self.write_apk(b"\x7fELF....libgGZLE01_recomp....bluewake_host_main")
        self.assertFalse(pgo.module_is_instrumented(self.apk))

    def test_an_apk_without_the_game_module_is_not_instrumented(self):
        self.write_apk(None)
        self.assertFalse(pgo.module_is_instrumented(self.apk))

    def test_pm_path_s_answer_is_the_apk_the_package_runs_from(self):
        answer = "package:/data/app/~~abc==/dev.bluewake.BlueWake-def/base.apk\n"
        self.assertEqual(pgo.installed_apk(answer), "/data/app/~~abc==/dev.bluewake.BlueWake-def/base.apk")

    def test_no_answer_is_not_installed(self):
        self.assertIsNone(pgo.installed_apk(""))


class TrainingApk(unittest.TestCase):
    """The training APK beside the build is the one the phone must have installed,
    so nothing large is pulled over adb to look inside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "build/android/pgo-sea"

    def test_the_build_s_training_apk_beside_the_run_is_used(self):
        apk = self.out.parent / pgo.TRAINING_APK
        apk.parent.mkdir(parents=True)
        apk.write_bytes(b"")
        self.assertEqual(pgo.find_training_apk(None, self.out), apk)

    def test_an_explicit_apk_wins(self):
        self.assertEqual(pgo.find_training_apk("/tmp/other.apk", self.out), Path("/tmp/other.apk"))

    def test_without_one_there_is_nothing_to_compare(self):
        self.assertIsNone(pgo.find_training_apk(None, self.out))


class Digest(unittest.TestCase):
    """The phone hashes its own copy of the APK; the training APK is hashed here."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "app.apk"
        self.file.write_bytes(b"apk" * 1000)

    def test_a_sha256sum_answer_is_read(self):
        digest = hashlib.sha256(b"apk" * 1000).hexdigest()
        self.assertEqual(pgo.parse_digest(f"{digest}  /data/app/base.apk\n"), ("sha256", digest))

    def test_an_md5sum_answer_is_read(self):
        digest = hashlib.md5(b"apk" * 1000).hexdigest()
        self.assertEqual(pgo.parse_digest(f"{digest} /data/app/base.apk\n"), ("md5", digest))

    def test_an_answer_that_is_not_a_digest_is_not_read(self):
        self.assertIsNone(pgo.parse_digest(""))
        self.assertIsNone(pgo.parse_digest("/system/bin/sh: sha256sum: not found"))

    def test_the_local_file_is_hashed_the_way_the_phone_hashes_its_own(self):
        self.assertEqual(pgo.file_digest(self.file, "sha256"), hashlib.sha256(b"apk" * 1000).hexdigest())
        self.assertEqual(pgo.file_digest(self.file, "md5"), hashlib.md5(b"apk" * 1000).hexdigest())


if __name__ == "__main__":
    unittest.main()
