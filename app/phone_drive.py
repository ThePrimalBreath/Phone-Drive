"""Bridge: shows an Android phone's storage to Windows as a WebDAV drive.

File Explorer (P:) -> Windows WebClient -> this script (127.0.0.1 only) -> adb -> phone

Deleted and replaced files are moved to "Phone Drive Trash" on the phone.
Deleting something inside that folder removes it for good.

Part of Phone Drive by Primal Breath. GPL-3.0, see LICENSE and NOTICE.md.
"""
import argparse
import ctypes
import hashlib
import json
import logging
import re
import shlex
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid
from email.utils import formatdate, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

ROOT = "/storage/emulated/0"
CACHE_SECONDS = 10
CHUNK = 256 * 1024
STALL = 60  # seconds without any data before a transfer is given up
CHECK_SECONDS = 30  # how long a phone stays trusted before it must prove itself again
LAST_DATE = 4102444800  # the year 2100. Windows cannot use dates before 1970 or far ahead
KEY_FILE = "/data/local/tmp/.phone_drive_key"  # private to adb, apps cannot read it
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Windows cannot show these. The last few would also break the listing into lines,
# and U+FFFD stands for a name that is not valid text.
BAD_NAME = re.compile('[<>:"\\\\|?*\x00-\x1f\x7f-\x9f\u2028\u2029\ufffd]|[ .]$')
NOTE = "_Hidden files in this folder.txt"
END = "__PHONE_DRIVE_END__"
TRASH = ROOT + "/Phone Drive Trash"
TEMP = ROOT + "/.phone_drive_tmp"
# Shell function: move $1 to the trash, keeping its folder path and older copies.
TRASH_FN = (
    f'trash() {{ r="${{1#{ROOT}/}}"; t="{TRASH}/$r"; '
    f'[ -e "$t" ] && t="{TRASH}/older-$(date +%Y%m%d-%H%M%S)-$$/$r"; '
    f'mkdir -p "${{t%/*}}" 2>/dev/null || {{ '
    f't="{TRASH}/older-$(date +%Y%m%d-%H%M%S)-$$/$r"; mkdir -p "${{t%/*}}"; }}; '
    f'touch "{TRASH}/.nomedia"; mv "$1" "$t"; }}; '
)

log = logging.getLogger("phone_drive")


class PhoneOffline(Exception):
    pass


def load_config():
    """Settings the installer saved next to this file."""
    try:
        return json.loads(Path(__file__).with_name("config.json").read_text("utf-8-sig"))
    except FileNotFoundError:
        return {}


def is_phone(name, device):
    """True if an adb name belongs to this phone, by USB or by wireless debugging."""
    return name == device or name.startswith(f"adb-{device}-")


def usable_date(seconds):
    return min(max(int(seconds), 0), LAST_DATE)


def listing_limit():
    """The largest folder listing Windows accepts, in bytes."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Services\WebClient\Parameters") as key:
            return winreg.QueryValueEx(key, "FileAttributesLimitInBytes")[0]
    except (ImportError, OSError):
        return 1_000_000


def same_name(a, b):
    """Whether a phone that ignores case or accent form could see one name here."""
    def fold(s):
        return unicodedata.normalize("NFC", unicodedata.normalize("NFD", s).casefold())
    return fold(a) == fold(b)


class Stall:
    """Ends an adb transfer when the phone stops moving data."""
    def __init__(self, proc):
        self.proc, self.since, self.done = proc, None, threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        while not self.done.wait(1):
            since = self.since
            if since and time.monotonic() - since > STALL:
                log.warning("a transfer stalled")
                self.proc.kill()
                return

    def __enter__(self):
        self.since = time.monotonic()

    def __exit__(self, *_):
        self.since = None


class Phone:
    def __init__(self, adb, device, key=None):
        self.key = key
        self._checked = 0
        self._quiet_until = 0
        self._told = None
        self.adb = adb
        self.device = device
        self._hidden = {}
        self._leftovers = []
        self._serial = None
        self._cache = {}
        self._quota = (0, None)
        self._lock = threading.Lock()

    def _adb(self, *args, timeout=20):
        try:
            return subprocess.run(
                [self.adb, *args], capture_output=True, timeout=timeout,
                creationflags=NO_WINDOW, stdin=subprocess.DEVNULL,
            ).stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            raise PhoneOffline("adb timed out")

    def _find(self):
        for line in self._adb("devices").splitlines():
            serial, _, state = line.partition("\t")
            if is_phone(serial, self.device) or serial == self._address:
                if state.strip() == "device":
                    if self._proves(serial):
                        return serial
                else:
                    self._told = f"adb says the phone is {state.strip()}"
        return None

    def _proves(self, serial):
        """Check that this is the phone from the installer, not something posing as it.

        adb lets the phone check the PC, but not the other way around. The phone answers
        a question that needs the key the installer left on it, without sending the key.
        """
        if not self.key:
            return True
        nonce = uuid.uuid4().hex
        out = self._adb("-s", serial, "exec-out",
                        f"{{ echo {nonce}; cat {KEY_FILE}; }} 2>/dev/null | sha256sum")
        wanted = hashlib.sha256(f"{nonce}\n{self.key}\n".encode()).hexdigest()
        if out[:64] == wanted:
            self._checked = time.monotonic()
            return True
        if out.strip():
            self._told = "a phone with the right name failed the identity check, run install.ps1 again"
        return False

    _address = None
    _generation = 0

    def changed(self):
        self._generation += 1
        self._cache.clear()

    def mutate(self, command):
        """Run a changing command once (never retried) and return its output."""
        try:
            out = self._adb("-s", self.serial(), "exec-out",
                            # finish a swap even if the connection drops half way
                            f"trap '' HUP PIPE; {TRASH_FN}{command}; echo {END}", timeout=300)
        finally:
            self.changed()
        body, marker, _rest = out.rpartition(END)
        if not marker:
            self.forget()
            raise PhoneOffline("phone stopped responding")
        return body.strip()

    def delete(self, path):
        q = shlex.quote(path)
        if (path + "/").casefold().startswith((TRASH + "/").casefold()):
            return self.mutate(f"rm -rf {q}; [ -e {q} ] || echo OK")
        return self.mutate(
            f"if [ ! -e {q} ]; then echo MISSING; else "
            f"if [ -d {q} ]; then rmdir {q} 2>/dev/null || trash {q}; "
            f"elif [ -s {q} ]; then trash {q}; else rm -f {q}; fi; "
            f"[ -e {q} ] || echo OK; fi")

    def mkdir(self, path):
        q, parent = shlex.quote(path), shlex.quote(path.rpartition("/")[0])
        return self.mutate(
            f"if [ -e {q} ]; then echo EXISTS; elif [ ! -d {parent} ]; then echo NOPARENT; "
            f"else mkdir {q} && echo OK; fi")

    def move(self, src, dst, overwrite):
        s, d = shlex.quote(src), shlex.quote(dst)
        parent = shlex.quote(dst.rpartition("/")[0])
        if same_name(src, dst):
            # Most phones ignore case. With the file out of the way, anything still
            # at the new name is a different file and must not be replaced here.
            mid = shlex.quote(f"{src}.{uuid.uuid4().hex}")
            result = self.mutate(
                f"mv {s} {mid} && if [ -e {d} ]; then mv {mid} {s}; echo OTHER; "
                f"elif mv {mid} {d}; then echo OK; else mv {mid} {s}; fi")
            if result != "OTHER":
                return result
        clash = f"trash {d}" if overwrite else "echo EXISTS"
        return self.mutate(
            f"if [ ! -e {s} ]; then echo MISSING; elif [ ! -d {parent} ]; then echo NOPARENT; "
            f"else t=; [ -e {d} ] && {clash}; if [ ! -e {d} ]; then "
            f'if mv {s} {d}; then echo OK; elif [ -n "$t" ]; then mv "$t" {d}; fi; fi; fi')

    def create(self, path):
        """Make an empty file, unless something is already there."""
        q, parent = shlex.quote(path), shlex.quote(path.rpartition("/")[0])
        return self.mutate(
            f"if [ -e {q} ]; then echo EXISTS; elif [ ! -d {parent} ]; then echo NOPARENT; "
            f"else : > {q} && echo OK; fi")

    def touch(self, path, when):
        if 0 <= when <= LAST_DATE:
            self.mutate(f"touch -d @{int(when)} {shlex.quote(path)} 2>/dev/null")

    def put(self, path, stream, length):
        """Upload to a temporary file, check its size, then swap it into place."""
        q, parent = shlex.quote(path), shlex.quote(path.rpartition("/")[0])
        ready = self.mutate(
            f"if [ -d {q} ]; then echo ISDIR; elif [ ! -d {parent} ]; then echo NOPARENT; "
            f"else mkdir -p {TEMP} && echo OK; fi; "
            # uploads that were cut off and could not be cleaned up at the time
            f"rm -f {' '.join(self._leftovers)} 2>/dev/null; "
            f"find {TEMP} -type f -mtime +0 -exec rm -f {{}} + 2>/dev/null")
        self._leftovers = []
        if ready != "OK":
            return ready
        tmp = f"{TEMP}/{uuid.uuid4().hex}"
        try:
            if length:
                proc = subprocess.Popen(
                    [self.adb, "-s", self.serial(), "exec-in", f"cat > {tmp}"],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
                stall = Stall(proc)
                try:
                    left = length
                    while left:
                        block = stream.read(min(CHUNK, left))
                        if not block:
                            raise ConnectionError("upload cancelled")
                        with stall:
                            proc.stdin.write(block)
                        left -= len(block)
                    with stall:
                        proc.stdin.close()
                        proc.wait()
                finally:
                    stall.done.set()
                    proc.kill()
                    proc.wait()
            else:
                self.mutate(f": > {tmp}")
            for _ in range(20):
                if self.shell(f"stat -c %s {tmp} 2>/dev/null").strip() == str(length):
                    break
                time.sleep(0.25)
            else:
                return "SHORT"
            return self.mutate(
                f"t=; [ -s {q} ] && trash {q}; if [ ! -s {q} ]; then "
                f'if mv -f {tmp} {q}; then echo OK; elif [ -n "$t" ]; then mv "$t" {q}; fi; fi')
        finally:
            try:
                self.mutate(f"rm -f {tmp}")
            except PhoneOffline:
                self._leftovers.append(tmp)

    def serial(self):
        with self._lock:
            if self._serial and (not self.key or time.monotonic() - self._checked < CHECK_SECONDS):
                return self._serial
            if time.monotonic() < self._quiet_until:
                raise PhoneOffline("phone not reachable")  # searched a moment ago
            known, self._serial, self._told = self._serial, None, None
            found = known if known and self._proves(known) else self._find()
            if not found:
                # The port changes when wireless debugging restarts; look it up again.
                for line in self._adb("mdns", "services").splitlines():
                    parts = line.split()
                    if (len(parts) == 3 and is_phone(parts[0], self.device)
                            and parts[1].startswith("_adb-tls-connect")):
                        self._address = parts[2]
                        self._adb("connect", parts[2])
                        found = self._find()
                        if found:
                            break  # otherwise it was an old address, so try the next
                        self._adb("disconnect", parts[2])
            if not found:
                self._quiet_until = time.monotonic() + 5
                raise PhoneOffline(self._told or "phone not reachable over wireless debugging")
            self._serial = found
            if found != known:
                self.changed()
                log.info("connected")
            return found

    def forget(self):
        with self._lock:
            self._serial = None

    def shell(self, command):
        for _ in range(2):
            out = self._adb("-s", self.serial(), "exec-out", f"{command}; echo {END}")
            body, marker, _rest = out.rpartition(END)
            if marker:
                return body
            self.forget()
        raise PhoneOffline("phone stopped responding")

    def listdir(self, path):
        """Return {name: (is_dir, size, mtime)}, or None if it isn't a folder."""
        hit = self._cache.get(path)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        q = shlex.quote(path)
        generation = self._generation
        # A file name may contain line breaks or look like another entry, so each
        # record is wrapped in a code that nobody can know in advance.
        code = uuid.uuid4().hex
        out = self.shell(
            f"if [ -d {q} ]; then echo DIR; find {q} -mindepth 1 -maxdepth 1 "
            f"-exec stat -c '{code}|%F|%s|%Y|%n|{code}' {{}} + 2>/dev/null; fi"
        )
        first, _, rest = out.partition("\n")
        entries, hidden = None, []
        if first == "DIR":
            entries = {}
            for record in re.findall(rf"{code}\|(.*?)\|{code}(?:\n|$)", rest, re.S):
                kind, size, mtime, full = record.split("|", 3)
                name = full[len(path) + 1:]
                if full == TEMP:
                    continue
                if BAD_NAME.search(name) or "/" in name:
                    hidden.append(name)
                elif kind == "directory" or kind.startswith("regular"):
                    entries[name] = (kind == "directory", int(size), usable_date(mtime))
        if len(self._cache) > 500:
            self._cache.clear()
            self._hidden.clear()
        self._hidden[path] = hidden
        if generation == self._generation:
            self._cache[path] = (time.monotonic(), entries)
        return entries

    def lookup(self, path):
        if path == ROOT:
            return (True, 0, int(time.time()))
        parent, _, name = path.rpartition("/")
        entries = self.listdir(parent) or {}
        if name == NOTE and name not in entries and self._hidden.get(parent):
            return (False, len(self.note(parent)), 0)
        if name in entries:
            return entries[name]
        wanted = name.casefold()
        return next((v for k, v in entries.items() if k.casefold() == wanted), None)

    def note(self, path):
        """Text shown in folders with files that Windows cannot show, or b""."""
        names = self._hidden.get(path)
        if not names:
            return b""
        clean = "".join("  " + re.sub(r"[^ -~\u00a0-\ud7ff]", "?", n) + "\r\n" for n in sorted(names))
        return (f"Windows cannot show {len(names)} item(s) in this folder because of characters "
                "in their names.\r\nThey are still on the phone, but are NOT included when you "
                "copy this folder.\r\nRename them on the phone to see them here:\r\n\r\n"
                f"{clean}").encode("utf-8-sig")

    def stat(self, path):
        """Size and time right now, not from the cached listing. None if missing."""
        out = self.shell(f"stat -c '%s|%Y' {shlex.quote(path)} 2>/dev/null").strip()
        size, bar, mtime = out.partition("|")
        return (int(size), usable_date(mtime)) if bar and size.isdigit() else None

    def quota(self):
        if time.monotonic() - self._quota[0] > 60 or not self._quota[1]:
            row = self.shell(f"df -k {ROOT}").splitlines()[-1].split()
            self._quota = (time.monotonic(), (int(row[2]) * 1024, int(row[3]) * 1024))
        return self._quota[1]

    def open(self, path, start, length):
        cmd = (f"dd if={shlex.quote(path)} bs=1048576 iflag=skip_bytes,count_bytes "
               f"skip={start} count={length} 2>/dev/null")
        return subprocess.Popen(
            [self.adb, "-s", self.serial(), "exec-out", cmd],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
        )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PhoneDrive"
    timeout = 120  # an idle or half-finished request must not stay open for ever
    phone = None
    hosts = ()
    base = ""  # "/<secret>", so other programs and users of this PC cannot use the drive

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def log_message(self, *args):
        pass  # keeps file names out of the log

    def reply(self, code, body=b"", headers=()):
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def guard(self, action, upload=False):
        self.body = b""
        # Only this PC's own drive may use the bridge, never a web page.
        # Browsers add these headers, and Windows' own drive never does.
        web = any(self.headers.get(h) for h in ("Origin", "Referer", "Sec-Fetch-Site"))
        if self.headers.get("Host", "") not in self.hosts or web:
            self.close_connection = True
            return self.reply(403)
        given = self.headers.get("Content-Length") or "0"
        if not re.fullmatch(r"[0-9]{1,15}", given):
            self.close_connection = True
            return self.reply(400)
        length = int(given)
        if upload:
            pass
        elif length > 1_000_000 or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        elif length:
            self.body = self.rfile.read(length)
        try:
            action()
        except PhoneOffline as err:
            log.warning("offline: %s", err)
            self.reply(503)
        except (ConnectionError, BrokenPipeError):
            self.close_connection = True
        except Exception as err:
            log.error("%s failed: %s", self.command, type(err).__name__)
            self.close_connection = True

    def phone_path(self, url=None):
        link = url or self.path
        # A loose "?" or "#", or a leading "//", would point at a different file.
        if "?" in link or "#" in link or link.startswith("//"):
            return None
        link = urlsplit(link).path
        if not (link + "/").startswith(self.base + "/"):
            return None
        parts = [p for p in unquote(link[len(self.base):]).split("/") if p]
        if any(p in (".", "..") or "\0" in p or "\n" in p for p in parts):
            return None
        return "/".join([ROOT, *parts])

    def do_OPTIONS(self):
        self.guard(lambda: self.reply(200, headers=[
            ("DAV", "1,2"), ("MS-Author-Via", "DAV"),
            ("Allow", "OPTIONS, GET, HEAD, PROPFIND, PROPPATCH, "
             "PUT, DELETE, MKCOL, MOVE, LOCK, UNLOCK")]))

    def do_PROPFIND(self):
        self.guard(self._propfind)

    def _propfind(self):
        path = self.phone_path()
        info = path and self.phone.lookup(path)
        if not info:
            return self.reply(404)
        quota = None
        if info[0]:
            try:
                quota = self.phone.quota()
            except PhoneOffline:
                pass  # lets the drive connect before the phone does
        items = [(path, info, quota)]
        if info[0] and self.headers.get("Depth", "1") != "0":
            for name, child in (self.phone.listdir(path) or {}).items():
                items.append((f"{path}/{name}", child, None))
            note = self.phone.note(path)
            if note:
                items.append((f"{path}/{NOTE}", (False, len(note), 0), None))
        xml = ['<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">']
        for full, (is_dir, size, mtime), q in items:
            href = self.base + quote(full[len(ROOT):] or "/") + ("/" if is_dir and full != ROOT else "")
            xml.append(
                f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>"
                f"<D:getlastmodified>{formatdate(mtime, usegmt=True)}</D:getlastmodified>")
            if is_dir:
                xml.append("<D:resourcetype><D:collection/></D:resourcetype>")
            else:
                xml.append(f"<D:resourcetype/><D:getcontentlength>{size}</D:getcontentlength>")
            if q:
                xml.append(f"<D:quota-used-bytes>{q[0]}</D:quota-used-bytes>"
                           f"<D:quota-available-bytes>{q[1]}</D:quota-available-bytes>")
            xml.append("</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")
        xml.append("</D:multistatus>")
        body = "".join(xml).encode()
        if len(body) > 1_000_000 and len(body) > listing_limit():
            log.warning("a folder with %d items is too big for Windows to open, "
                        "run install.ps1 again to raise the limit", len(items) - 1)
        self.reply(207, body,
                   [("Content-Type", 'application/xml; charset="utf-8"')])

    def do_GET(self):
        self.guard(self._get)

    do_HEAD = do_GET

    def _get(self):
        path = self.phone_path()
        info = path and self.phone.lookup(path)
        if not info:
            return self.reply(404)
        is_dir, size, mtime = info
        if is_dir:
            return self.reply(200, b"Phone drive", [("Content-Type", "text/plain")])
        now = self.phone.stat(path)
        if not now:
            note = path.endswith("/" + NOTE) and self.phone.note(path.rpartition("/")[0])
            if note:
                return self.reply(200, note, [("Content-Type", "text/plain; charset=utf-8")])
            self.phone.changed()
            return self.reply(404)
        size, mtime = now
        start, end, code = 0, size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match and any(match.groups()):
            first, last = match.groups()
            if first:
                start, end = int(first), min(int(last or size - 1), size - 1)
            else:
                start = max(size - int(last), 0)
            if start > end:
                return self.reply(416, headers=[("Content-Range", f"bytes */{size}")])
            code = 206
        length = max(end - start + 1, 0)
        proc = None
        if length and self.command == "GET":
            proc = self.phone.open(path, start, length)
            stall = Stall(proc)

        def read(size):
            with stall:
                return proc.stdout.read(size)
        try:
            # Read before answering, so an unreadable file is an error, not an empty file.
            block = read(min(CHUNK, length)) if proc else b""
            if proc and not block:
                self.phone.forget()
                return self.reply(503)
            self.send_response(code)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Last-Modified", formatdate(mtime, usegmt=True))
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            left = length
            while block:
                if len(block) == left and self.phone.stat(path) != now:
                    # Hold back the end, so a mix of old and new is not taken for a copy.
                    log.warning("a file changed while it was being copied")
                    self.close_connection = True
                    return
                self.wfile.write(block)
                left -= len(block)
                block = read(min(CHUNK, left)) if left else b""
            if proc and left:
                log.warning("a transfer was cut short")
                self.phone.forget()
                self.close_connection = True
        finally:
            if proc:
                stall.done.set()
                proc.kill()
                proc.stdout.close()
                proc.wait()

    CODES = {"OK": 201, "MISSING": 404, "EXISTS": 412, "NOPARENT": 409, "ISDIR": 409}

    def changeable(self, path):
        fixed = {p.casefold() for p in (ROOT, ROOT + "/Android", TEMP, TRASH)}
        return bool(path) and path.casefold() not in fixed

    def answer(self, result, ok=201):
        if result != "OK":
            log.warning("%s refused: %s", self.command, result.split("\n")[-1][:20] or "failed")
        self.reply(ok if result == "OK" else self.CODES.get(result, 500))

    def do_PUT(self):
        self.guard(self._put, upload=True)

    def _put(self):
        path = self.phone_path()
        size = self.headers.get("Content-Length")
        self.close_connection = True  # unless the whole upload gets read
        if self.headers.get("Transfer-Encoding"):
            return self.reply(501)
        if self.headers.get("Content-Range"):
            return self.reply(400)
        if size is None:
            return self.reply(411)
        if not self.changeable(path):
            return self.reply(403)
        result = self.phone.put(path, self.rfile, int(size))
        if result == "OK":
            self.close_connection = False
        self.answer(result)

    def do_DELETE(self):
        self.guard(self._delete)

    def _delete(self):
        path = self.phone_path()
        if not self.changeable(path):
            return self.reply(403)
        if path.endswith("/" + NOTE) and self.phone.note(path.rpartition("/")[0]):
            return self.reply(204)  # not a real file, and must not stop a folder delete
        self.answer(self.phone.delete(path), 204)

    def do_MKCOL(self):
        self.guard(self._mkcol)

    def _mkcol(self):
        path = self.phone_path()
        if not self.changeable(path):
            return self.reply(403)
        result = self.phone.mkdir(path)
        self.reply(405) if result == "EXISTS" else self.answer(result)

    def do_MOVE(self):
        self.guard(self._move)

    def _move(self):
        target = self.headers.get("Destination", "")
        src = self.phone_path()
        dst = self.phone_path(target) if urlsplit(target).netloc in self.hosts else None
        if not self.changeable(src) or not self.changeable(dst):
            return self.reply(403)
        a, b = src.casefold() + "/", dst.casefold() + "/"
        if a != b and (a.startswith(b) or b.startswith(a)):
            return self.reply(403)  # a folder cannot move into or over its own parent
        self.answer(self.phone.move(src, dst, self.headers.get("Overwrite", "T") != "F"))

    def do_PROPPATCH(self):
        self.guard(self._proppatch)

    def _proppatch(self):
        path = self.phone_path()
        if not path or not self.phone.lookup(path):
            return self.reply(404)
        match = re.search(rb"Win32LastModifiedTime[^>]*>([^<]+)<", self.body)
        if match and self.changeable(path):
            try:
                self.phone.touch(path, parsedate_to_datetime(match[1].decode()).timestamp())
            except (ValueError, TypeError):
                pass
        names = "".join(f"<Z:{n}/>" for n in (
            "Win32CreationTime", "Win32LastAccessTime",
            "Win32LastModifiedTime", "Win32FileAttributes"))
        self.reply(207, (
            '<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:" '
            'xmlns:Z="urn:schemas-microsoft-com:"><D:response>'
            f"<D:href>{escape(self.path)}</D:href><D:propstat><D:prop>{names}</D:prop>"
            "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response></D:multistatus>"
        ).encode(), [("Content-Type", 'application/xml; charset="utf-8"')])

    def do_LOCK(self):
        self.guard(self._lock)

    def _lock(self):
        # One PC uses this drive, so locks are granted without being tracked.
        path = self.phone_path()
        if not path:
            return self.reply(403)
        code = 200
        if not self.phone.lookup(path):
            if not self.changeable(path):
                return self.reply(403)
            result = self.phone.create(path)
            if result not in ("OK", "EXISTS"):
                return self.answer(result)
            code = 201 if result == "OK" else 200
        held = re.search(r"<(opaquelocktoken:[0-9a-fA-F-]+)>", self.headers.get("If", ""))
        token = held[1] if held else f"opaquelocktoken:{uuid.uuid4()}"
        self.reply(code, (
            '<?xml version="1.0" encoding="utf-8"?><D:prop xmlns:D="DAV:"><D:lockdiscovery>'
            "<D:activelock><D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/>"
            "</D:lockscope><D:depth>0</D:depth><D:timeout>Second-3600</D:timeout>"
            f"<D:locktoken><D:href>{token}</D:href></D:locktoken></D:activelock>"
            "</D:lockdiscovery></D:prop>"
        ).encode(), [("Content-Type", 'application/xml; charset="utf-8"'),
                     ("Lock-Token", f"<{token}>")])

    def do_UNLOCK(self):
        self.guard(lambda: self.reply(204))

    def refuse(self):
        self.guard(lambda: self.reply(403))

    do_COPY = do_POST = refuse


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # a second copy must fail, not share the port


def name_drive(port, base):
    """Show the drive as "Phone" in File Explorer instead of its address."""
    import winreg
    key = (r"Software\Microsoft\Windows\CurrentVersion\Explorer\MountPoints2"
           rf"\##127.0.0.1@{port}#{base.strip('/') or 'DavWWWRoot'}")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
        winreg.SetValueEx(handle, "_LabelFromReg", 0, winreg.REG_SZ, "Phone")


def map_drive(letter, port, base):
    """Connect the drive letter once, retrying while Windows is still starting."""
    if ctypes.windll.kernel32.GetDriveTypeW(f"{letter}:\\") != 1:
        log.warning("%s: is already in use, so the phone was not connected there", letter)
        return
    problem = ""
    for _ in range(40):
        done = subprocess.run(
            ["net", "use", f"{letter}:", f"http://127.0.0.1:{port}{base}/", "/persistent:no"],
            capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        if done.returncode == 0:
            log.info("connected %s:", letter)
            try:
                name_drive(port, base)
            except OSError:
                pass  # only the name shown in File Explorer
            return
        problem = (re.findall(rb"\d+", done.stderr) or [b"?"])[0].decode()
        time.sleep(5)
    log.warning("could not connect %s: (Windows error %s)", letter, problem)


def main():
    saved = load_config()
    parser = argparse.ArgumentParser(description="Phone Drive by Primal Breath")
    parser.add_argument("--device", default=saved.get("device"), help="the phone's serial number")
    parser.add_argument("--port", type=int, default=saved.get("port", 8765))
    parser.add_argument("--adb", default=saved.get("adb") or shutil.which("adb"))
    parser.add_argument("--map", metavar="LETTER", default=saved.get("letter"),
                        help="drive letter to connect")
    args = parser.parse_args()
    logging.basicConfig(
        handlers=[RotatingFileHandler(Path(__file__).with_name("phone_drive.log"),
                                      maxBytes=262144, backupCount=1, encoding="utf-8")],
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not args.device or not args.adb or not shutil.which(args.adb):
        log.error("adb or the phone's name is missing, run install.ps1 again")
        parser.error("run install.ps1 first, or give --device and --adb")
    Handler.phone = Phone(args.adb, args.device, saved.get("phone_key"))
    Handler.base = "/" + saved["secret"] if saved.get("secret") else ""
    Handler.hosts = (f"127.0.0.1:{args.port}", f"localhost:{args.port}")
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError:
        log.error("port %d is in use, is Phone Drive already running?", args.port)
        raise SystemExit(1)
    log.info("started")
    if args.map:
        threading.Thread(target=map_drive, args=(args.map, args.port, Handler.base), daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
