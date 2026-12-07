#!/usr/bin/env python3
"""Run a scene on the phone with the training APK, and take its optimization profile.

    python scripts/android/pgo_run.py [--serial SERIAL] [--retraces 9000] [--timeout 90]

The builder's own training (scripts/android/build.py --device) plays the opening
headless and unpaced. This runs a scene the player plays, drawn and at the game's
own pace, so the counts are of the code the phone runs while playing. The
training APK it needs is the one --instrument-only builds and installs:

    python scripts/android/build.py DISC --out build/android --device SERIAL --instrument-only

In order: a scratch directory in the app's files (files/pgo/sea, opened up for
the app), a launch.env naming the profile file and a retrace budget, the app
started over the lock screen, the run watched until the host returns at the
budget and the profile is written (the app is never force-stopped: that loses
the counts), the counts pulled, merged with the NDK's llvm-profdata, and the
scratch directory and launch.env taken away again. Before any of that the app on
the phone is checked: the training APK beside the build must hold the
instrumented module (it exports bluewake_profile_write), and the phone's copy of
the installed APK must hash the same as that file, hashed on the phone itself so
a large APK never comes over adb. An uninstrumented module only says so when the
run ends, with no profile written and the scene wasted.

The launch.env sets nothing but the profile file and the budget, so the scene is
the player's own: their settings, their memory card, drawn and paced. Load a save
from the menu once the game starts. The game closes itself when the budget is
reached (that is when the profile is written): save before then, since progress
after the last save is not kept.

Then compile the real module with the merged profile, as the builder would after
its own training:

    python scripts/android/build.py DISC --out build/android --profile build/android/pgo-sea/composite.profdata

The rebuild is named with the -mcpu the app's build beside it (OUT's
BuilderProvenance.json) was made with, not one assumed.

The profile is made from the game: it stays in build/android/pgo-sea and is
never shared.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install  # noqa: E402  (find_adb, pick_serial)

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("bluewake_android_build", Path(__file__).with_name("build.py"))
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)
ACTIVITY = ab.ACTIVITY
POLL_SECONDS = 10
# The training APK build.py's --instrument-only packages in its OUT (the run's
# --out is a directory inside that OUT).
TRAINING_APK = "WindWakerRecomp-training.apk"


def launch_env(remote, retraces, extra=()):
    """What a hand-played run sets: where the instrumented module writes its
    counts, and the budget that ends the run. BLUEWAKE_MAX_RETRACES: the host
    returns at the cap and the shim then writes the profile (android_entry.c).
    Nothing else, so the scene is the player's own."""
    return [f"LLVM_PROFILE_FILE={remote}/%m-%p.profraw", f"BLUEWAKE_MAX_RETRACES={retraces}", *extra]


def build_provenance(out):
    """The build beside the run's directory (OUT/../BuilderProvenance.json), which
    is what the run follows: the package it was installed as and the -mcpu the
    module was named with. {} when there is no build record."""
    provenance = Path(out).parent / "BuilderProvenance.json"
    if not provenance.exists():
        return {}
    try:
        record = json.loads(provenance.read_text())
    except ValueError:
        return {}
    return record if isinstance(record, dict) else {}


def resolve_package(explicit, out):
    """The app the run talks to is the one the build was made as (--package)."""
    return explicit or build_provenance(out).get("package") or install.DEFAULT_PACKAGE


def resolve_cpu(explicit, out):
    """The -mcpu the rebuilt module is named with: --cpu, else the one the build
    beside the run's directory was made with, else None (the builder's own
    default: the run cannot know the phone better than the build that ran on it)."""
    return explicit or build_provenance(out).get("cpu") or None


def installed_apk(paths):
    """`pm path`'s answer: the APK the package is installed from, or None when it
    is not installed (an empty answer). A bundle lists its base APK and its split
    APKs, and the game module is in the base."""
    found = [line.split(":", 1)[1].strip() for line in paths.splitlines() if line.startswith("package:")]
    for path in found:
        if path.endswith("/base.apk"):
            return path
    return found[0] if found else None


MARKER = b"bluewake_profile_write"


def module_is_instrumented(apk):
    """Whether the game module in an APK is the instrumented build's: it exports
    profile_flush.c's bluewake_profile_write, which only a module compiled with
    -fprofile-instr-generate (--instrument-only) defines. A stripped module keeps
    its dynamic symbols, so the name is in the file the APK stores; it is read
    through in chunks rather than held whole, since the module is large."""
    try:
        with zipfile.ZipFile(apk) as archive, archive.open(f"lib/arm64-v8a/{ab.MODULE}") as module:
            carried = b""
            for chunk in iter(lambda: module.read(1 << 20), b""):
                if MARKER in carried + chunk:
                    return True
                carried = chunk[-len(MARKER):]
    except (KeyError, OSError, RuntimeError, zipfile.BadZipFile):
        return False
    return False


def find_training_apk(explicit, out):
    """The training APK --instrument-only packaged, beside the run's build
    (OUT/../WindWakerRecomp-training.apk), or None when it is not there."""
    if explicit:
        return Path(explicit)
    training = Path(out).parent / TRAINING_APK
    return training if training.exists() else None


def parse_digest(answer):
    """`sha256sum` or `md5sum`'s answer for one file: (algorithm, digest), or None
    when the phone answered neither."""
    parts = answer.split()
    if parts and all(c in "0123456789abcdef" for c in parts[0].lower()):
        digest = parts[0].lower()
        if len(digest) == 64:
            return "sha256", digest
        if len(digest) == 32:
            return "md5", digest
    return None


def file_digest(path, algorithm):
    """A local file's digest, with the algorithm the phone hashed its own copy
    with (sha256 or md5)."""
    digest = hashlib.new(algorithm)
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_profdata(explicit, ndk, sdk):
    """The NDK's llvm-profdata, which is what the module's counts were compiled
    against (as the builder's own training merges with)."""
    if explicit:
        return explicit
    if ndk is None:
        sdk = sdk or ab.first_existing(os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
                                       Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk",
                                       Path.home() / "Library/Android/sdk")
        ndks = sorted((sdk / "ndk").glob("*"), key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)]) \
            if sdk else []
        ndk = ndks[-1] if ndks else None
    if ndk is None:
        sys.exit("the Android NDK was not found: pass --ndk DIR (its llvm-profdata merges the counts)")
    tool = ndk / f"toolchains/llvm/prebuilt/{ab.NDK_HOST}/bin/llvm-profdata{ab.EXE}"
    if not tool.exists():
        sys.exit(f"no llvm-profdata in {tool.parent}: pass --llvm-profdata PATH")
    return tool


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--serial", help="adb serial of the device (default: the one phone connected)")
    parser.add_argument("--adb", type=Path, help="adb executable")
    parser.add_argument("--package", help="the app to run (default: the one the build in --out's parent was built as, "
                                            "else " + install.DEFAULT_PACKAGE + ")")
    parser.add_argument("--out", type=Path, default=ROOT / "build/android/pgo-sea",
                        help="where the counts, the session log and the merged profile go")
    parser.add_argument("--name", default="sea", help="the run's scratch directory on the device (files/pgo/NAME)")
    parser.add_argument("--retraces", type=int, default=9000,
                        help="the retrace budget that ends the run (default 9000: about 12 minutes of the title's "
                             "sea at the phone's 12-14 FPS, less on a scene that runs faster)")
    parser.add_argument("--timeout", type=int, default=90, help="minutes to wait for the run (default 90)")
    parser.add_argument("--env", action="append", default=[], metavar="NAME=VALUE",
                        help="more launch settings for the run, such as BLUEWAKE_DIRECT_GATE=1 (repeat)")
    parser.add_argument("--ndk", type=Path, help="the Android NDK (default: the newest in the SDK)")
    parser.add_argument("--sdk", type=Path, help="the Android SDK (default: ANDROID_HOME)")
    parser.add_argument("--llvm-profdata", type=Path, help="llvm-profdata (default: the NDK's)")
    parser.add_argument("--cpu", help="the -mcpu the rebuild is named with (default: the one the build in "
                                       "--out's parent was made with, else the builder's own)")
    parser.add_argument("--apk", type=Path,
                        help=f"the training APK the build made (default: {TRAINING_APK} beside --out's build)")
    parser.add_argument("--keep-remote", action="store_true", help="leave the run's directory on the device")
    parser.add_argument("--preflight", action="store_true",
                        help="run the install, digest and module checks and stop: confirm the phone is set up, "
                             "without starting a scene")
    parser.add_argument("--doctor", action="store_true",
                        help="like --preflight, but also checks the local tooling (adb, llvm-profdata) the "
                             "run and rebuild need")
    args = parser.parse_args()
    if not (args.preflight or args.doctor) and args.retraces <= 0:
        parser.error("--retraces must be a retrace count: the run ends when the host reaches it")

    package = resolve_package(args.package, args.out)
    cpu = resolve_cpu(args.cpu, args.out)
    adb = install.find_adb(args.adb)
    serial = install.pick_serial(adb, args.serial)
    files = f"/sdcard/Android/data/{package}/files"
    remote = f"{files}/pgo/{args.name}"
    profile = args.out / "composite.profdata"
    args.out.mkdir(parents=True, exist_ok=True)

    def adb_run(*command, check=True):
        return subprocess.run([adb, "-s", serial, *[str(c) for c in command]], check=check,
                              capture_output=True, text=True, encoding="utf-8", errors="replace").stdout

    def shell(command, check=True):
        return adb_run("shell", command, check=check)

    if not shell(f"ls {files}/game/main.dol", False).strip().endswith("main.dol"):
        sys.exit(f"{package} has no game files on the device: run scripts/android/install.py first")

    # Before the scene, not after: a module that is not instrumented says so only
    # when the host returns at the budget, with no profile to write (the counts
    # are written by android_entry.c through the module's own writer). Cheaply,
    # with nothing large over adb: the training APK the build made is beside the
    # run, its module is the instrumented one, and the phone hashes its own copy
    # of the installed APK to say whether that is the APK it has.
    training = find_training_apk(args.apk, args.out)
    if training is None or not training.exists():
        sys.exit(f"the training APK is not there ({training or Path(args.out).parent / TRAINING_APK}): pass "
                 f"--apk PATH, or build one with\n"
                 f"  python3 scripts/android/build.py DISC --device {serial} --instrument-only")
    if not module_is_instrumented(training):
        sys.exit(f"{training} does not hold the instrumented module: build the training APK with\n"
                 f"  python3 scripts/android/build.py DISC --device {serial} --instrument-only")
    apk_path = installed_apk(shell(f"pm path {package}", False))
    if apk_path is None:
        sys.exit(f"{package} is not installed on the device: install the training APK first\n"
                 f"  python3 scripts/android/build.py DISC --device {serial} --instrument-only")
    answer = None
    for tool in ("sha256sum", "md5sum"):
        answer = parse_digest(shell(f"{tool} {apk_path} 2>/dev/null", False))
        if answer is not None:
            break
    if answer is None:
        sys.exit(f"the phone could not hash {apk_path} (neither sha256sum nor md5sum answered): cannot tell "
                 f"whether it is {training.name}")
    algorithm, installed = answer
    if file_digest(training, algorithm) != installed:
        sys.exit(f"the APK {package} has installed is not {training.name} (its {algorithm} is {installed}): "
                 f"install the training APK first\n"
                 f"  python3 scripts/android/build.py DISC --device {serial} --instrument-only")

    if args.preflight or args.doctor:
        print(f"preflight OK: {package} on {serial} has {training.name} installed "
              f"({apk_path}, {algorithm})", flush=True)
        if args.doctor:
            profdata = find_profdata(args.llvm_profdata, args.ndk, args.sdk)
            print(f"doctor OK: local tooling ready ({profdata})", flush=True)
        return

    # The session log travels beside the counts, so it says which build they
    # came from: the APK's name and the digest the phone's copy was verified at.
    header = f"# build: {training.name} {algorithm}={installed}\n"

    def write_session_log(text):
        (args.out / "session.log").write_text(header + text, encoding="utf-8")

    # launch.env is put back as it was, so the run leaves the app as it found it.
    previous_env = shell(f"cat {files}/launch.env 2>/dev/null", False)

    def restore_launch_env():
        if previous_env.strip():
            restore = args.out / "launch.env.previous"
            restore.write_text(previous_env, encoding="utf-8", newline="\n")
            adb_run("push", restore, f"{files}/launch.env", check=False)
        else:
            shell(f"rm -f {files}/launch.env", False)

    shell(f"am force-stop {package}", False)
    shell(f"rm -rf {remote}")
    shell(f"mkdir -p {remote}")
    # One `adb shell mkdir` leaves a directory the app may not write (0770
    # shell:shell), and the profile write then answers Permission denied.
    shell(f"chmod 777 {remote}")
    local_env = args.out / "launch.env"
    local_env.write_text("".join(f"{e}\n" for e in launch_env(remote, args.retraces, args.env)),
                         encoding="utf-8", newline="\n")
    before = set(shell(f"ls {files}/logs", False).split())
    print(f"{package} on {serial}; the counts go to {remote}", flush=True)
    print(f"  the installed APK is the training build ({apk_path}, {algorithm})", flush=True)
    print(f"  play the scene: the run ends itself at retrace {args.retraces}", flush=True)
    completed, raw = False, []
    try:
        adb_run("push", local_env, f"{files}/launch.env")
        shell("input keyevent KEYCODE_WAKEUP")
        shell(f"am start -n {package}/{ACTIVITY} --ez showWhenLocked true")
        log = None
        for _ in range(30):
            new = sorted(n for n in set(shell(f"ls {files}/logs", False).split()) - before
                         if n.startswith("session-") and n.endswith(".log"))
            if new:
                log = new[-1]
                break
            time.sleep(1)
        if log is None:
            sys.exit("the game did not start a session log: is the training APK installed?")

        deadline, last_print = time.time() + args.timeout * 60, 0.0
        text = ""
        while True:
            text = shell(f"cat {files}/logs/{log}", False)
            alive = bool(shell(f"pidof {package}", False).strip())
            # The counts are written after the host returns, and a force-stop
            # during the write loses them: both, and the process gone, end it.
            if "optimization profile written" in text and not alive:
                break
            if not alive:
                write_session_log(text)
                if "LLVM_PROFILE_FILE is set but the module is not instrumented" in text:
                    sys.exit("the installed module is not instrumented: install the training APK first\n"
                             "  python3 scripts/android/build.py DISC --device SERIAL --instrument-only")
                sys.exit(f"the run ended without writing a profile: its session log is {args.out / 'session.log'}")
            found = re.findall(r"retrace=(\d+)", text[-20000:])
            latest = int(found[-1]) if found else 0
            if time.time() - last_print >= 60:
                print(f"  retrace {latest}/{args.retraces}", flush=True)
                last_print = time.time()
            if time.time() > deadline:
                write_session_log(text)
                print(f"  still running after {args.timeout} min, at retrace {latest}", flush=True)
                sys.exit(f"the run has not reached its budget of {args.retraces} retraces; it is still running and "
                         f"will write its profile when it does.\n  Re-run with a smaller --retraces for a shorter run, "
                         f"or take the counts in {remote} yourself.")
            time.sleep(POLL_SECONDS)
        # The counts are files in the run's directory on the device: take them
        # before it is removed.
        for name in [f for f in shell(f"ls {remote}", False).split() if f.endswith(".profraw")]:
            adb_run("pull", f"{remote}/{name}", args.out / name)
            raw.append(args.out / name)
        completed = True
    except KeyboardInterrupt:
        # Leave the phone as we found it: restore launch.env and drop the
        # scratch directory, so an interrupted run is not left half-set-up.
        try:
            restore_launch_env()
        except Exception:
            pass
        if not args.keep_remote:
            try:
                shell(f"rm -rf {remote}", False)
            except Exception:
                pass
        sys.exit(130)
    finally:
        if completed:
            write_session_log(text)
            restore_launch_env()
            if not args.keep_remote:
                shell(f"rm -rf {remote}", False)

    if not raw:
        sys.exit(f"no profile in {remote}: the instrumented module wrote nothing")

    profdata = find_profdata(args.llvm_profdata, args.ndk, args.sdk)
    merged = subprocess.run([str(profdata), "merge", "-o", str(profile), *[str(p) for p in raw]],
                            capture_output=True, text=True)
    if merged.returncode:
        detail = (merged.stderr or merged.stdout).strip().splitlines()
        sys.exit(f"llvm-profdata could not merge {len(raw)} profile(s)" + (f": {detail[-1]}" if detail else "")
                 + "\n  every profile in one directory must come from the same instrumented module")
    stats = subprocess.run([str(profdata), "show", str(profile)], capture_output=True, text=True).stdout
    counted = re.search(r"Total functions: (\d+)", stats)
    total = int(counted[1]) if counted else 0
    hottest = re.search(r"Maximum function count: (\d+)", stats)
    if total == 0:
        sys.exit(f"the merged profile counted nothing ({profile})")
    retraces = re.findall(r"retrace=(\d+)", text)
    print(f"\n{len(raw)} profile(s) from {remote}: {total} functions counted, to retrace "
          f"{retraces[-1] if retraces else '?'}")
    if hottest:
        print(f"  hottest function count: {int(hottest.group(1))}")
    print(f"  merged: {profile}")
    print(f"  session log: {args.out / 'session.log'}")
    rebuild = f"  python3 scripts/android/build.py DISC --out {args.out.parent} --profile {profile}"
    if cpu:
        rebuild += f" --cpu {cpu}"
    print("\ncompile the real module with it (no --device: this is not a training run):")
    print(rebuild)
    print("then put the real APK back on with scripts/android/install.py")


if __name__ == "__main__":
    main()
