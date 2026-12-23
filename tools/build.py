"""Builds dist/phone-drive-vX.zip. The same files always give the same zip."""
import re
import sys
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
version = re.search(r"^## \[(\d[\d.]*)\]", (root / "CHANGELOG.md").read_text("utf-8"), re.M)[1]
files = ["Install.bat", "install.ps1", "Uninstall.bat", "uninstall.ps1", "app/phone_drive.py",
         "app/phone_copy.py", "README.txt", "LICENSE", "NOTICE.md"]
readme = f"""Phone Drive v{version} by Primal Breath

1. Unzip this folder somewhere.
2. Pair your phone with this PC in adb and accept the question on its screen.
3. Double-click Install.bat.

You need Python 3.11 or newer from python.org and Android's platform-tools (adb).
Full guide: https://github.com/ThePrimalBreath/Phone-Drive
"""
out = root / "dist" / f"phone-drive-v{version}.zip"
out.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for name in files:
        data = readme if name == "README.txt" else (root / name).read_text("utf-8")
        data = data.replace("\r\n", "\n")
        if name.endswith((".bat", ".ps1", ".txt")):
            data = data.replace("\n", "\r\n")
        info = zipfile.ZipInfo(f"phone-drive/{name}", (2026, 1, 1, 0, 0, 0))
        info.compress_type, info.external_attr, info.create_system = zipfile.ZIP_DEFLATED, 0o644 << 16, 3
        z.writestr(info, data)
print(out.name, out.stat().st_size, "bytes")
sys.exit(0)
