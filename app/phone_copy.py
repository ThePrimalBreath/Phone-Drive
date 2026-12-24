"""Copies files of any size between this PC and the phone, without the drive letter.

usage: phone_copy.py send FILE...            into the phone's Download folder
       phone_copy.py get                     choose from the phone's files over 4 GB
       phone_copy.py get PHONE_FILE PC_FILE  copy one file, resuming if it stops

Never replaces a file on either side. Part of Phone Drive by Primal Breath.
"""
import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from phone_drive import NO_WINDOW, Phone, PhoneOffline, load_config

CHUNK = 1024 * 1024
INBOX = "/sdcard/Download"
BIG = 4 * 1024**3 - 1  # the most a mapped drive can copy
SPARE = 500 * 1024**2


class Stop(Exception):
    """A message for the person, instead of an error dump."""


def ask(phone, command, timeout=60):
    """Run a command on the phone. Returns its output, or None if the link dropped."""
    end = uuid.uuid4().hex
    try:
        out = phone._adb("-s", phone.serial(), "exec-out", f"{command}; echo {end}", timeout=timeout)
    except PhoneOffline:
        phone.forget()
        return None
    body, marker, _ = out.rpartition(end)
    if not marker:
        phone.forget()
        return None
    return body.strip("\n")


def pc_name(name):
    """A phone file name turned into one Windows can store."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"[. ]$", "_", name)
    return "_" + name if re.match(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\.|$)", name) else name


def downloads():
    """The Downloads folder, also when OneDrive or the person has moved it."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows"
                            r"\CurrentVersion\Explorer\User Shell Folders") as key:
            path = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0]
            path = Path(winreg.ExpandEnvironmentStrings(path))
            if path.is_dir():
                return path
    except (ImportError, OSError):
        pass
    return Path.home() / "Downloads"


def send(phone, path):
    path = Path(path)
    if not path.is_file():
        raise Stop(f"Skipped, not a file (use the drive letter for folders): {path}")
    size, final = path.stat().st_size, shlex.quote(f"{INBOX}/{path.name}")
    # Only this name is ever written to or removed, so nobody else's file is.
    tmp = f"{INBOX}/.phone-drive-{uuid.uuid4().hex}.part"
    there = ask(phone, f"if [ -e {final} ]; then echo yes; else echo no; fi")
    if there == "yes":
        raise Stop(f"Already in the phone's Download folder, not replacing it: {path.name}")
    if there != "no":
        raise Stop(f"FAILED: the phone did not answer. Nothing was sent: {path.name}")
    row = (ask(phone, f"df -k {INBOX}") or "").splitlines()[-1:]
    free = re.findall(r"\s(\d+)(?=\s)", row[0]) if row else []
    if len(free) >= 3 and size > int(free[2]) * 1024 - SPARE:
        raise Stop(f"Not enough space on the phone for {path.name}")
    print(f"Sending {path.name} ({size / 1e9:.1f} GB). Keep this window open.", flush=True)
    done = None
    try:
        subprocess.run([phone.adb, "-s", phone.serial(), "push", str(path), tmp])
        if ask(phone, f"stat -c %s {tmp} 2>/dev/null") != str(size):
            raise Stop(f"FAILED: the connection dropped before it finished. Send it again: {path.name}")
        done = ask(phone, f"if [ -e {final} ]; then echo EXISTS; else mv {tmp} {final} && echo OK; fi")
        if done == "OK":
            print(f"Done. It is in Download on your phone: {path.name}", flush=True)
        elif done == "EXISTS":
            raise Stop(f"A file with that name appeared on the phone meanwhile, not replacing it: {path.name}")
        else:
            raise Stop(f"FAILED: could not confirm the last step. Check Download on the phone: {path.name}")
    finally:
        if done not in ("OK", None):
            ask(phone, f"rm -f {tmp}")
        elif done is None:
            # Only remove an upload that never got as far as its real name.
            ask(phone, f"[ -e {tmp} ] && rm -f {tmp}")


def big_files(phone):
    out = ask(phone, f"find /sdcard/ -type f -size +{BIG // 1024}k "
              "-exec stat -c '%s|%n' {} + 2>/dev/null", timeout=300)
    if out is None:
        raise Stop("The phone did not answer. Turn on Wireless debugging and try again.")
    rows = [line.partition("|") for line in out.split("\n")]
    return [(int(size), name) for size, bar, name in rows if bar and size.isdigit()]


def get(phone, source, target, wait=60):
    """Copy one file to the PC, resuming after dropped connections, then compare it."""
    if target.name != pc_name(target.name):
        raise Stop(f"Windows cannot store a file with this name: {target.name}")
    if target.exists():
        raise Stop(f"Already there, not replacing it: {target}")
    part = target.with_name(target.name + ".phonedrive-part")
    about = target.with_name(target.name + ".phonedrive-info")
    src, wanted, waiting, seen, stuck = shlex.quote(source), None, False, time.monotonic(), 0

    while True:
        answer = None
        try:
            answer = ask(phone, f"if [ -e {src} ]; then stat -c '%s|%Y' {src}; else echo MISSING; fi")
        except PhoneOffline:
            pass
        if answer == "MISSING":
            raise Stop("That file is not on the phone.")
        if not answer or not re.fullmatch(r"\d+\|-?\d+", answer):
            if not waiting:
                print("Waiting for the phone. Turn on Wireless debugging.", flush=True)
                waiting = True
            if time.monotonic() - seen > wait * 60:
                raise Stop("Gave up waiting. Run this again to carry on from here.")
            time.sleep(5)
            continue
        waiting, seen, now = False, time.monotonic(), {"source": source, "state": answer}
        if wanted and now != wanted:
            raise Stop("The file changed on the phone while copying. Run this again to start over.")
        if not wanted:
            wanted = now
            try:
                known = json.loads(about.read_text("utf-8"))
            except (OSError, ValueError):
                known = None
            if known != now:  # not a part of this exact file, so start from nothing
                part.unlink(missing_ok=True)
                about.write_text(json.dumps(now), "utf-8")
        size = int(answer.partition("|")[0])
        done = part.stat().st_size if part.exists() else 0
        if done > size:
            part.unlink()
            continue
        if done == size and part.exists():
            break
        before = done
        print(f"Copying from {done / 1e9:.2f} of {size / 1e9:.2f} GB", flush=True)
        try:
            proc = subprocess.Popen(
                [phone.adb, "-s", phone.serial(), "exec-out",
                 f"dd if={src} bs=1048576 iflag=skip_bytes skip={done} 2>/dev/null"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
        except PhoneOffline:
            continue
        shown = time.monotonic()
        try:
            with open(part, "ab") as out:
                while done < size and (block := proc.stdout.read(min(CHUNK, size - done))):
                    out.write(block)
                    done += len(block)
                    if time.monotonic() - shown > 60:
                        shown = time.monotonic()
                        print(f"  {done * 100 // size}%", flush=True)
        except OSError as err:
            raise Stop(f"Could not write to this PC ({err.strerror}). If the disk is full, free "
                       "some space and run this again to carry on.")
        finally:
            proc.kill()
            proc.wait()
        if done < size:
            stuck = stuck + 1 if done == before else 0
            if stuck == 10:
                raise Stop("The phone answers but is not sending this file, so it may be damaged or "
                           "locked. Run this again to carry on from here.")
            print(f"Connection dropped at {done * 100 // size}%", flush=True)
            phone.forget()
            time.sleep(3)

    print("Checking the copy", flush=True)
    with open(part, "rb") as f:
        mine = hashlib.file_digest(f, "sha256").hexdigest()
    for _ in range(60):
        try:
            theirs = re.match(r"\\?([0-9a-f]{64})\s", ask(phone, f"sha256sum {src}", timeout=3600) or "")
        except PhoneOffline:
            theirs = None
        if theirs:
            break
        time.sleep(5)
    else:
        raise Stop(f"Copied, but could not check it against the phone. Run this again: {part}")
    if mine != theirs[1]:
        part.unlink()
        about.unlink(missing_ok=True)
        raise Stop("The copy did not match the original, so it was removed. Run this again.")
    part.rename(target)  # on Windows this refuses to replace a file
    about.unlink(missing_ok=True)
    print(f"DONE, exact copy: {target}", flush=True)


def menu(phone, folder):
    files = big_files(phone)
    if not files:
        print("No files over 4 GB on the phone. Use the drive letter for everything else.")
        return
    for i, (size, name) in enumerate(files, 1):
        print(f"{i}. {size / 1024**3:.1f} GB  {name.rpartition('/')[2]}")
    pick = input("Number to copy (Enter to cancel): ").strip()
    if not pick.isdigit() or not 1 <= int(pick) <= len(files):
        print("Cancelled.")
        return
    size, name = files[int(pick) - 1]
    if shutil.disk_usage(folder).free < size + SPARE:
        raise Stop(f"Not enough space in {folder}")
    get(phone, name, folder / pc_name(name.rpartition("/")[2]))


def main():
    saved = load_config()
    parser = argparse.ArgumentParser(description="Copy files of any size to or from the phone")
    parser.add_argument("--device", default=saved.get("device"), help="the phone's serial number")
    parser.add_argument("--adb", default=saved.get("adb") or shutil.which("adb"))
    parser.add_argument("--wait", type=float, default=60, help="minutes to wait for the phone")
    parser.add_argument("--pause", action="store_true", help="keep the window open at the end")
    sub = parser.add_subparsers(dest="job", required=True)
    sub.add_parser("send").add_argument("files", nargs="*")
    getter = sub.add_parser("get")
    getter.add_argument("source", nargs="?")
    getter.add_argument("target", nargs="?", type=Path)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    failed = False
    try:
        if sys.version_info < (3, 11):
            raise Stop("Phone Drive needs Python 3.11 or newer.")
        if not args.device or not args.adb:
            raise Stop("Run install.ps1 first, or give --device and --adb.")
        phone = Phone(args.adb, args.device, saved.get("phone_key"))
        if args.job == "send":
            if not args.files:
                raise Stop("Right-click a file, then choose Send to > Phone.")
            for path in args.files:
                try:
                    send(phone, path)
                except Stop as err:
                    print(err, flush=True)
                    failed = True
        elif args.source:
            get(phone, args.source, args.target or downloads() / pc_name(args.source.rpartition("/")[2]),
                args.wait)
        else:
            menu(phone, downloads())
    except Stop as err:
        print(err, flush=True)
        failed = True
    except PhoneOffline:
        print("Phone not found. Turn on Wireless debugging, or plug it in, and try again.")
        failed = True
    except KeyboardInterrupt:
        print("Stopped. Run it again to carry on.")
        failed = True
    if args.pause:
        input("Press Enter to close")
    sys.exit(failed)


if __name__ == "__main__":
    main()
