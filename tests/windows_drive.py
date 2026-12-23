"""Optional check on a real Windows PC: maps a spare letter to a pretend phone, uses it
like File Explorer would, then disconnects it. Run with: python windows_drive.py Q"""
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from fake_phone import FakePhone, phone_drive

letter = (sys.argv[1:] or ["Q"])[0].upper()
drive = Path(f"{letter}:/")
if drive.exists():
    sys.exit(f"{letter}: is in use, choose another letter")
fake = FakePhone()
fake.install()
seen = set()
guard = phone_drive.Handler.guard


def watch(self, *args, **kwargs):
    seen.update(h for h in ("Origin", "Referer", "Sec-Fetch-Site") if self.headers.get(h))
    seen.add(f"{self.command} outside" if not self.path.startswith("/s3cret") else self.command)
    return guard(self, *args, **kwargs)


phone_drive.Handler.guard = watch
phone_drive.Handler.base = "/s3cret0123456789"
server = phone_drive.Server(("127.0.0.1", 0), phone_drive.Handler)
port = server.server_address[1]
phone_drive.Handler.hosts = (f"127.0.0.1:{port}",)
threading.Thread(target=server.serve_forever, daemon=True).start()
bad = 0


def check(name, ok):
    global bad
    bad += not ok
    print("ok  " if ok else "FAIL", name, flush=True)


try:
    start = time.monotonic()
    done = subprocess.run(["net", "use", f"{letter}:", f"http://127.0.0.1:{port}/s3cret0123456789/",
                           "/persistent:no"], capture_output=True, text=True, timeout=40,
                          stdin=subprocess.DEVNULL)
    check(f"connects at the secret address ({time.monotonic() - start:.0f}s) {done.stderr.strip()}",
          done.returncode == 0)
    if done.returncode == 0:
        data = os.urandom(3_000_000)
        for name in ("plain.txt", "#1 what% & it's.txt", "émoji 🎉.bin"):
            (drive / name).write_bytes(data)
            check(f"copy to the phone: {ascii(name)}", (fake.root / name).exists()
                  and (fake.root / name).read_bytes() == data)
        (fake.root / "from phone #2.bin").write_bytes(data[::-1])
        time.sleep(11)  # longer than the listing cache
        check("copy from the phone", (drive / "from phone #2.bin").read_bytes() == data[::-1])
        check("listing", {"plain.txt", "from phone #2.bin"} <= {p.name for p in drive.iterdir()})
        (drive / "New folder").mkdir()
        os.rename(drive / "plain.txt", drive / "New folder" / "Moved.txt")
        check("move into a new folder", (fake.root / "New folder/Moved.txt").read_bytes() == data)
        os.rename(drive / "New folder/Moved.txt", drive / "New folder/moved.txt")
        check("change of upper and lower case", "moved.txt" in os.listdir(fake.root / "New folder"))
        os.remove(drive / "#1 what% & it's.txt")
        check("delete goes to the trash", (fake.root / "Phone Drive Trash/#1 what% & it's.txt").exists())
        shutil.rmtree(drive / "New folder")
        check("delete a folder", not (fake.root / "New folder").exists())
        check("free space is shown", shutil.disk_usage(drive).total > 0)
    check(f"no browser headers from Windows, saw {sorted(seen)}",
          not seen & {"Origin", "Referer", "Sec-Fetch-Site"})
finally:
    subprocess.run(["net", "use", f"{letter}:", "/delete", "/y"],
                   capture_output=True, stdin=subprocess.DEVNULL)
    server.shutdown()
print("all good" if not bad else f"{bad} failed")
sys.exit(bool(bad))
