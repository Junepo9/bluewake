#!/usr/bin/env python3
"""The on-device PGO run's launch settings and its app; no device or game."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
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

    def test_a_bundle_s_base_apk_is_the_one_the_module_is_in(self):
        answer = ("package:/data/app/~~abc==/dev.bluewake.BlueWake/split_config.arm64_v8a.apk\n"
                  "package:/data/app/~~abc==/dev.bluewake.BlueWake/base.apk\n")
        self.assertEqual(pgo.installed_apk(answer), "/data/app/~~abc==/dev.bluewake.BlueWake/base.apk")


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


FAKE_ADB = '''#!/usr/bin/env python3
"""A phone, as far as scripts/android/pgo_run.py asks: its paths, its hashes, one session log."""
import os
import sys
from pathlib import Path

state = Path(os.environ["FAKE_STATE"])
command = " ".join(sys.argv[3:])  # drop the adb executable, -s and the serial
(state / "log").open("a", encoding="utf-8").write(command + "\\n")
if command.startswith("push "):
    sys.exit(0)
text = command[len("shell "):] if command.startswith("shell ") else ""
path = text[text.index("/sdcard"):] if "/sdcard" in text else ""
files = path.split("/files")[0] + "/files" if "/Android/data/" in path else ""
if text == f"ls {files}/game/main.dol":
    print(f"{files}/game/main.dol")
elif text.startswith("pm path "):
    installed = os.environ.get("FAKE_INSTALLED", "")
    if not installed:
        sys.exit(1)
    print("package:" + installed)
elif text.startswith("sha256sum ") or text.startswith("md5sum "):
    digest = os.environ.get("FAKE_SHA256" if text.startswith("sha256sum ") else "FAKE_MD5", "")
    if not digest:
        sys.exit(1)
    print(f"{digest}  {text.split()[1]}")
elif text.startswith("ls ") and text.endswith("/logs"):
    seen = state / "logs"
    count = int(seen.read_text()) if seen.exists() else 0
    seen.write_text(str(count + 1))
    print("boot.log" if count == 0 else "session-1.log")
elif text.startswith("cat ") and text.endswith("session-1.log"):
    print("[android] retrace=10")
    print("[android] optimization profile written (0)")
'''


class PreFlight(unittest.TestCase):
    """The pre-flight as the script runs it, not just its helpers: `pm path`, the
    phone's own hash of the installed APK, and the comparison with the training
    APK beside the build. A fake adb stands in for the phone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "build/android/pgo-sea"
        self.out.mkdir(parents=True)
        (self.out.parent / "BuilderProvenance.json").write_text(
            json.dumps({"package": "dev.bluewake.BlueWake", "cpu": "cortex-a73"}))
        self.training = self.out.parent / pgo.TRAINING_APK
        self.write_training_apk(b"\x7fELF....bluewake_profile_write....__llvm_profile_write_file")
        self.adb = self.root / "adb"
        self.adb.write_text(FAKE_ADB, encoding="utf-8")
        self.adb.chmod(0o755)
        self.state = self.root / "state"
        self.state.mkdir()

    def write_training_apk(self, module):
        with zipfile.ZipFile(self.training, "w") as apk:
            apk.writestr(f"lib/arm64-v8a/{pgo.ab.MODULE}", module)

    def training_digest(self):
        return hashlib.sha256(self.training.read_bytes()).hexdigest()

    def run_script(self, installed="/data/app/~~abc==/dev.bluewake.BlueWake/base.apk", sha256=None, md5="",
                   preflight=False, doctor=False, sdk=None):
        if sha256 is None:
            sha256 = self.training_digest() if self.training.exists() else "f" * 64
        env = dict(os.environ, FAKE_STATE=str(self.state), FAKE_INSTALLED=installed,
                   FAKE_SHA256=sha256, FAKE_MD5=md5)
        command = [sys.executable, str(REPO / "scripts/android/pgo_run.py"),
                   "--adb", str(self.adb), "--serial", "FAKE", "--out", str(self.out)]
        if preflight:
            command.append("--preflight")
        if doctor:
            command.append("--doctor")
        if sdk is not None:
            command += ["--sdk", str(sdk)]
        return subprocess.run(command, capture_output=True, text=True, env=env, cwd=REPO, timeout=180)

    def adb_commands(self):
        return (self.state / "log").read_text().splitlines()

    def test_the_training_apk_installed_gets_past_the_check_to_the_run(self):
        done = self.run_script()
        self.assertIn("the installed APK is the training build", done.stdout)
        self.assertIn(", sha256)", done.stdout)
        # The scene was started, and the run ended on the device's answer, not the check.
        self.assertIn("no profile in", done.stderr)
        commands = self.adb_commands()
        self.assertTrue(any(c.startswith("shell pm path ") for c in commands))
        self.assertTrue(any(c.startswith("shell sha256sum ") for c in commands))
        self.assertEqual([c for c in commands if c.startswith("pull ")], [],
                         "nothing is pulled over adb")

    def test_the_session_log_says_which_build_the_counts_came_from(self):
        self.run_script()
        log = (self.out / "session.log").read_text()
        self.assertTrue(log.startswith(f"# build: {pgo.TRAINING_APK} sha256={self.training_digest()}\n"), log)
        # The header is a header: the device's own log follows it.
        self.assertIn("[android] optimization profile written", log.split("\n", 1)[1])

    def test_another_apk_on_the_phone_stops_the_run_before_the_scene(self):
        done = self.run_script(sha256="0" * 64)
        self.assertIn("is not WindWakerRecomp-training.apk", done.stderr)
        self.assertNotIn("the installed APK is the training build", done.stdout)
        self.assertEqual([c for c in self.adb_commands() if "am start" in c], [], "no scene is started")

    def test_the_phone_s_md5_stands_in_without_sha256sum(self):
        done = self.run_script(sha256="", md5=hashlib.md5(self.training.read_bytes()).hexdigest())
        self.assertIn("the installed APK is the training build", done.stdout)
        self.assertIn(", md5)", done.stdout)
        log = (self.out / "session.log").read_text()
        self.assertTrue(
            log.startswith(f"# build: {pgo.TRAINING_APK} md5={hashlib.md5(self.training.read_bytes()).hexdigest()}\n"),
            log)

    def test_a_phone_that_cannot_hash_its_apk_is_refused(self):
        done = self.run_script(sha256="", md5="")
        self.assertIn("could not hash", done.stderr)
        self.assertNotIn("the installed APK is the training build", done.stdout)

    def test_an_app_that_is_not_installed_is_refused(self):
        done = self.run_script(installed="")
        self.assertIn("is not installed on the device", done.stderr)

    def test_a_training_apk_of_the_real_module_is_refused(self):
        self.write_training_apk(b"\x7fELF....libgGZLE01_recomp....bluewake_host_main")
        done = self.run_script()
        self.assertIn("does not hold the instrumented module", done.stderr)
        self.assertEqual([c for c in self.adb_commands() if c.startswith("shell pm path")], [])

    def test_without_a_training_apk_there_is_nothing_to_compare(self):
        self.training.unlink()
        done = self.run_script()
        self.assertIn("the training APK is not there", done.stderr)
        self.assertEqual([c for c in self.adb_commands() if c.startswith("shell pm path")], [])

    def test_preflight_stops_after_the_checks_without_starting_a_scene(self):
        done = self.run_script(preflight=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("preflight OK", done.stdout)
        commands = self.adb_commands()
        self.assertTrue(any(c.startswith("shell pm path ") for c in commands))
        self.assertTrue(any(c.startswith("shell sha256sum ") for c in commands))
        self.assertEqual([c for c in commands if "am start" in c], [], "no scene is started")
        self.assertEqual([c for c in commands if c.startswith("pull ")], [], "nothing is pulled over adb")
        self.assertFalse((self.out / "session.log").exists(), "no scene, so no session log")

    def test_preflight_refuses_another_apk_on_the_phone(self):
        done = self.run_script(sha256="0" * 64, preflight=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("is not WindWakerRecomp-training.apk", done.stderr)
        self.assertNotIn("preflight OK", done.stdout)

    def test_preflight_refuses_a_phone_that_cannot_hash(self):
        done = self.run_script(sha256="", md5="", preflight=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("could not hash", done.stderr)

    def make_fake_sdk(self):
        host = "linux-x86_64"
        if sys.platform == "darwin":
            host = "darwin-x86_64"
        elif sys.platform.startswith("win"):
            host = "windows-x86_64"
        ndk = self.root / "sdk" / "ndk" / "1.0" / "toolchains" / "llvm" / "prebuilt" / host / "bin"
        ndk.mkdir(parents=True)
        tool = ndk / ("llvm-profdata.exe" if sys.platform.startswith("win") else "llvm-profdata")
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        return self.root / "sdk"

    def test_doctor_passes_with_local_tooling(self):
        sdk = self.make_fake_sdk()
        done = self.run_script(doctor=True, sdk=sdk)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("preflight OK", done.stdout)
        self.assertIn("doctor OK", done.stdout)

    def test_doctor_refuses_when_local_tooling_is_missing(self):
        done = self.run_script(doctor=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("the Android NDK was not found", done.stderr)
        self.assertNotIn("doctor OK", done.stdout)

    def test_doctor_still_runs_the_phone_checks(self):
        sdk = self.make_fake_sdk()
        done = self.run_script(sha256="0" * 64, doctor=True, sdk=sdk)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("is not WindWakerRecomp-training.apk", done.stderr)
        self.assertNotIn("doctor OK", done.stdout)

    def test_sigint_restores_and_cleans_up(self):
        import signal
        import time
        # A phone that never reports a completed profile, so the run stays in
        # its polling loop long enough to be interrupted.
        fake = self.root / "adb_sigint"
        fake.write_text('''#!/usr/bin/env python3
import os, sys
from pathlib import Path
state = Path(os.environ["FAKE_STATE"])
command = " ".join(sys.argv[3:])
(state / "log").open("a", encoding="utf-8").write(command + "\\n")
if command.startswith("push "):
    sys.exit(0)
text = command[len("shell "):] if command.startswith("shell ") else ""
path = text[text.index("/sdcard"):] if "/sdcard" in text else ""
files = path.split("/files")[0] + "/files" if "/Android/data/" in path else ""
if text == f"ls {files}/game/main.dol":
    print(f"{files}/game/main.dol")
elif text.startswith("pm path "):
    print("package:" + os.environ.get("FAKE_INSTALLED", ""))
elif text.startswith("sha256sum "):
    print(os.environ.get("FAKE_SHA256", "") + "  " + text.split()[1])
elif text.startswith("ls ") and text.endswith("/logs"):
    seen = state / "logs"
    count = int(seen.read_text()) if seen.exists() else 0
    seen.write_text(str(count + 1))
    print("boot.log" if count == 0 else "session-1.log")
elif text.startswith("cat ") and text.endswith("session-1.log"):
    print("[android] retrace=5")
elif text.startswith("pidof "):
    print("1234")
''', encoding="utf-8")
        fake.chmod(0o755)
        env = dict(os.environ, FAKE_STATE=str(self.state), FAKE_INSTALLED="/data/app/~~abc==/dev.bluewake.BlueWake/base.apk",
                   FAKE_SHA256=self.training_digest(), FAKE_MD5="")
        proc = subprocess.Popen([sys.executable, str(REPO / "scripts/android/pgo_run.py"),
                                 "--adb", str(fake), "--serial", "FAKE", "--out", str(self.out)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=REPO)
        time.sleep(3)
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130, stderr)
        commands = (self.state / "log").read_text().splitlines()
        self.assertTrue(any("rm -f" in c and "launch.env" in c for c in commands),
                        "launch.env restored on interrupt")
        self.assertTrue(any(c.startswith("shell rm -rf") and "pgo/sea" in c for c in commands),
                        "scratch dir removed on interrupt")


if __name__ == "__main__":
    unittest.main()
