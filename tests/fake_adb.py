"""Just enough adb for the installer test. PHONES is "name=serial=state,..."."""
import os
import sys
from pathlib import Path

key = Path(os.environ["PHONE_DRIVE_TEST"]) / "phone key"
phones = [p.split("=") for p in os.environ["PHONES"].split(",") if p]
args = sys.argv[1:]
if args[:1] == ["devices"]:
    print("List of devices attached")
    for name, _, state in phones:
        print(f"{name}\t{state}")
    print()
elif args[:1] == ["-s"]:
    serial = {n: s for n, s, state in phones if state == "device"}.get(args[1])
    command = args[3]
    if serial is None:
        sys.exit(1)
    if command == "getprop ro.serialno":
        print(serial)
    elif command == "getprop ro.product.model":
        print("Test Phone")
    elif command.startswith("umask 077;"):
        value = command.split("echo ")[1].split(" ")[0]
        key.write_text(value)
        print("" if os.environ.get("KEY_FAILS") else value)
    elif command.startswith("rm -f /data/local/tmp/"):
        key.unlink(missing_ok=True)
