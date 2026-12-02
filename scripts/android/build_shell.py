#!/usr/bin/env python3
"""BlueWake for Android, the app alone: an APK with no disc and no game module.

    python3 scripts/android/build_shell.py [--out build/android]

The player build (scripts/android/build.py) translates the game module from the
player's own disc and packages the app with it. This builds the same app and
packages it without that module: no disc is read at all. The APK is the app's
shell - it plays nothing until a game module is built from a disc - so it holds
no game code and can be built anywhere and shared (the Android CI builds it,
.github/workflows/build-android.yml).

The steps are the player build's 1, 2, 9 and 10, logged under OUT/logs:
  1 tools        the Android NDK and SDK, and a JDK
  2 dependencies the pinned RecompCore (GXRuntime and Aurora)
  9 app          libmain.so: the host, GXRuntime, Aurora (Dawn/Vulkan), SDL3 and the DSP
 10 package      the APK, BlueWake-app-shell.apk, without a game module
"""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("bluewake_android_build", ROOT / "scripts/android/build.py")
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)
wb = ab.wb

die, step = ab.die, ab.step


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "build/android",
                        help="build directory (default build/android; must be git-ignored inside the checkout)")
    parser.add_argument("--jobs", type=int, default=None, help="parallel compile jobs")
    parser.add_argument("--cpu", default="cortex-a78",
                        help="-mcpu for the app (default cortex-a78: any ARMv8.2 phone or headset of the last few years)")
    parser.add_argument("--package", help="the application id (default: the profile's bundle id)")
    parser.add_argument("--label", default=ab.DEFAULT_LABEL, help=f"the app's name on the device (default {ab.DEFAULT_LABEL})")
    parser.add_argument("--ndk", type=Path, help="the Android NDK (default: the newest in the SDK)")
    parser.add_argument("--sdk", type=Path, help="the Android SDK (default: ANDROID_HOME)")
    parser.add_argument("--jdk", type=Path, help="a JDK 17 (default: JAVA_HOME)")
    args = parser.parse_args(argv)
    # The player builder's own checks expect a disc: this build has none, and never reaches a disc step.
    args.disc = None
    args.profile = None
    args.llvm = None
    args.app_only = False
    args.train_app = False
    args.debuggable = False
    args.no_app_profile = False
    args.no_mods = True
    args.jobs_auto = args.jobs is None
    if args.jobs is None:
        args.jobs = wb.default_jobs()
    args.out = args.out.resolve()
    try:
        rel = args.out.relative_to(ROOT)
    except ValueError:
        rel = None
    if rel is not None:
        ignored = subprocess.run(["git", "check-ignore", "-q", str(args.out) + "/"], cwd=ROOT).returncode == 0
        if str(rel) == "." or not ignored:
            parser.error("--out inside this checkout must be git-ignored; use build/android")
    args.out.mkdir(parents=True, exist_ok=True)
    return args


def main():
    args = parse_args()
    builder = ab.AndroidBuilder(args)
    step("1/4 tools")
    builder.check_tools()
    step("2/4 dependencies")
    builder.dependencies()
    step("3/4 build the app (libmain.so)")
    lib = builder.build_app()
    step("4/4 package")
    # package() takes no module: the APK is the app alone. Its record is written here, because
    # the player build's record describes a game module there is none of.
    apk = builder.package(None, lib, apk_name="BlueWake-app-shell.apk", pkg_dir="apk-shell", provenance=False)
    record = {
        "profile": "bluewake-android",
        "package": builder.app_id,
        "containsTranslatedGameCode": False,
        "shell_apk": True,
        "source_commit": builder.git("rev-parse", "HEAD"),
        "source_modified": bool(builder.git("status", "--porcelain")),
        "cpu": args.cpu,
        "compiler": builder.clang_version,
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (args.out / "BuilderProvenance.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"\nAPK (app shell, no game code): {apk}")
    print("  It plays nothing: a playable APK is built from your own disc (docs/ANDROID.md)")


if __name__ == "__main__":
    try:
        main()
    except wb.BuildError as error:
        print(f"\nbuilder: {error}", file=sys.stderr)
        sys.exit(1)
