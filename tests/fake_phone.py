"""A pretend phone: runs the real shell commands on a temporary folder instead of over adb."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import phone_copy  # noqa: E402
import phone_drive  # noqa: E402

REAL = subprocess
SERIAL = "adb-TEST123-abcdef._adb-tls-connect._tcp"
WINDOWS = os.name == "nt"
if WINDOWS:
    git = Path(shutil.which("git")).resolve().parent.parent
    SHELL = [str(next(p for p in (git / "usr/bin/bash.exe", git.parent / "usr/bin/bash.exe") if p.exists())),
             "--noprofile", "--norc"]
    TOOLS = str(Path(SHELL[0]).parent)
else:
    # PHONE_SHELL="mksh" and PHONE_TOOLS=<folder of toybox links> act like Android
    SHELL = [os.environ.get("PHONE_SHELL", "sh")]
    TOOLS = os.environ.get("PHONE_TOOLS") or os.environ["PATH"]


class FakePhone:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="phone")).resolve()
        if WINDOWS:
            import ctypes
            buf = ctypes.create_unicode_buffer(1000)
            ctypes.windll.kernel32.GetShortPathNameW(str(self.root), buf, 1000)
            self.shell_root = "/" + buf.value[0].lower() + buf.value[2:].replace("\\", "/")
        else:
            self.shell_root = str(self.root)
        (self.root / "Download").mkdir()
        self.online, self.rules, self.commands = True, [], []
        self.adverts, self.good, self.key = [], [], None

    # Failure rules: (pattern, what), used once each.
    # what: "before" (command never runs), "lost" (runs, answer lost), int (only that many
    # bytes get through), or a function to call just before the command.
    def on(self, pattern, what):
        self.rules.append((pattern, what))

    def rule(self, command):
        for i, (pattern, what) in enumerate(self.rules):
            if re.search(pattern, command, re.S):
                del self.rules[i]
                return what
        return None

    def sh(self, command, **kwargs):
        for name in (phone_drive.ROOT, "/sdcard"):
            command = command.replace(name, self.shell_root)
        command = command.replace(phone_drive.KEY_FILE, f"{self.shell_root}/.key")
        env = dict(os.environ, PATH=TOOLS, LC_ALL="C.UTF-8")
        script = self.root.parent / f"{self.root.name}-{time.monotonic_ns()}.sh"
        script.write_bytes(command.encode("utf-8") + b"\n")
        return REAL.Popen([*SHELL, str(script).replace("\\", "/")], env=env, **kwargs), script

    def answer(self, args):
        """Returns (output bytes, exit code) for a finished adb command."""
        if args[0] == "devices":
            return (f"List of devices attached\n{SERIAL}\tdevice\n" if self.online else "\n").encode(), 0
        if args[0] == "mdns":
            return "".join(f"adb-TEST123-x\t_adb-tls-connect._tcp\t{a}\n" for a in self.adverts).encode(), 0
        if args[0] == "connect":
            if args[1] in self.good:
                self.online = True
            return b"", 0
        if args[0] == "disconnect":
            return b"", 0
        assert args[0] == "-s" and args[1] == SERIAL, args
        if not self.online:
            return b"", 1
        verb, command = args[2], " ".join(args[3:])
        self.commands.append(command)
        what = self.rule(command if verb != "push" else "push " + command)
        if command.startswith("df "):
            # The real df would look at every drive on this PC, including the one under test.
            end = command.rpartition("echo ")[2]
            return (f"Filesystem 1K-blocks Used Available Use% Mounted on\n"
                    f"/dev/fuse 100000000 40000000 60000000 40% /storage\n{end}\n").encode(), 0
        if callable(what):
            what()
        if what == "before":
            return b"", 1
        if verb == "push":
            data = Path(args[3]).read_bytes()
            target = self.root / args[4].removeprefix("/sdcard/")
            target.write_bytes(data[:what] if isinstance(what, int) else data)
            return b"", int(isinstance(what, int))
        proc, script = self.sh(command, stdin=REAL.DEVNULL, stdout=REAL.PIPE, stderr=REAL.STDOUT)
        out = proc.communicate()[0]
        script.unlink()
        if not command.startswith("dd "):
            out = out.replace(self.shell_root.encode(), b"/sdcard" if b"/sdcard" in command.encode()
                              else phone_drive.ROOT.encode())
        if what == "lost":
            out = b""
        return (out[:what] if type(what) is int else out), 0

    # The parts of the subprocess module that the tools use.
    PIPE, DEVNULL, TimeoutExpired = REAL.PIPE, REAL.DEVNULL, REAL.TimeoutExpired

    def run(self, args, **_):
        out, code = self.answer(args[1:])
        return REAL.CompletedProcess(args, code, out, b"")

    def Popen(self, args, **_):
        if args[3] == "exec-in":
            return Upload(self, args[4])
        import io
        done = REAL.CompletedProcess(args, 0)
        done.poll = lambda: 0
        done.stdout, done.kill, done.wait = io.BytesIO(self.answer(args[1:])[0]), lambda: None, lambda *a: 0
        return done

    def install(self):
        phone_drive.subprocess = phone_copy.subprocess = self
        phone = phone_drive.Phone("adb", "TEST123")
        phone_drive.Handler.phone = phone
        return phone


class Upload:
    """adb exec-in "cat > file", possibly cut off after some bytes."""
    def __init__(self, fake, command):
        self.fake, self.data = fake, bytearray()
        self.what = fake.rule(command)
        self.path = fake.root / command.removeprefix("cat > ").removeprefix(phone_drive.ROOT + "/")
        self.stdin = self

    def write(self, block):
        self.data += block
        if self.what == "offline":
            self.path.write_bytes(self.data)
            self.fake.online = False
            raise BrokenPipeError

    def close(self):
        data = self.data[:self.what] if isinstance(self.what, int) else self.data
        self.path.write_bytes(data)

    def kill(self):
        pass

    def poll(self):
        return None

    def wait(self, *_):
        return 0
