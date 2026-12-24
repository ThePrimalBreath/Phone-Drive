"""Run with: python -m unittest discover tests"""
import contextlib
import http.client
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote, unquote

from fake_phone import WINDOWS, FakePhone, phone_copy, phone_drive

TRASH = "Phone Drive Trash"


class Drive(unittest.TestCase):
    def setUp(self):
        self.fake = FakePhone()
        self.phone = self.fake.install()
        self.server = phone_drive.Server(("127.0.0.1", 0), phone_drive.Handler)
        self.port = self.server.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        phone_drive.Handler.hosts, phone_drive.Handler.base = (self.host,), ""
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def req(self, method, path, body=None, raw=False, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        c.request(method, path if raw else quote(path), body, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        try:
            data = r.read()
        except http.client.IncompleteRead:
            data = None
        c.close()
        return r.status, data

    def move(self, a, b, overwrite="T"):
        return self.req("MOVE", a, Destination=f"http://{self.host}{quote(b)}", Overwrite=overwrite)[0]

    def names(self, path="/"):
        xml = self.req("PROPFIND", path, Depth="1")[1].decode()
        found = [unquote(h).rstrip("/").rpartition("/")[2] for h in re.findall("<D:href>([^<]*)<", xml)]
        return sorted(found[1:])

    def put(self, name, text):
        path = self.fake.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        self.phone.changed()

    def read(self, name):
        path = self.fake.root / name
        return path.read_bytes().decode() if path.exists() else None

    def trashed(self):
        return sorted(p.read_bytes().decode() for p in (self.fake.root / TRASH).rglob("*")
                      if p.is_file() and p.name != ".nomedia")

    # --- everyday use ---
    def test_upload_download_and_odd_names(self):
        for name in ("plain.txt", "it's $(id) `x` & ; %41 #1.txt", "-rf", "émoji 🎉.txt"):
            with self.subTest(name):
                self.assertEqual(self.req("PUT", "/" + name, name.encode())[0], 201)
                self.assertEqual(self.read(name), name)
                self.assertEqual(self.req("GET", "/" + name), (200, name.encode()))
        self.assertEqual(self.req("GET", "/plain.txt", Range="bytes=2-4"), (206, b"ain"))
        self.assertEqual(self.req("PUT", "/empty.txt", b"")[0], 201)
        self.assertEqual(self.req("GET", "/empty.txt"), (200, b""))

    def test_replaced_and_deleted_files_go_to_the_trash(self):
        self.put("a/x.txt", "one")
        self.assertEqual(self.req("PUT", "/a/x.txt", b"two")[0], 201)
        self.assertEqual(self.req("DELETE", "/a/x.txt")[0], 204)
        self.assertEqual(self.trashed(), ["one", "two"])
        self.assertEqual(self.req("DELETE", f"/{TRASH}/a/x.txt")[0], 204)
        self.assertEqual(self.trashed(), ["two"])

    def test_delete_when_the_trash_has_a_file_where_a_folder_is_needed(self):
        self.put("d/x", "file")
        self.req("DELETE", "/d/x")
        self.put("d/x/in.txt", "inner")
        self.assertEqual(self.req("DELETE", "/d/x/in.txt")[0], 204)
        self.assertEqual(self.trashed(), ["file", "inner"])

    # --- moving ---
    def test_move(self):
        self.put("a.txt", "A"), self.put("b.txt", "B")
        self.assertEqual(self.move("/a.txt", "/b.txt", "F"), 412)
        self.assertEqual((self.read("a.txt"), self.read("b.txt")), ("A", "B"))
        self.assertEqual(self.move("/a.txt", "/b.txt"), 201)
        self.assertEqual((self.read("a.txt"), self.read("b.txt"), self.trashed()), (None, "A", ["B"]))

    def test_case_only_rename(self):
        self.put("Name.txt", "N")
        self.assertEqual(self.move("/Name.txt", "/name.txt"), 201)
        self.assertEqual(os.listdir(self.fake.root).count("name.txt"), 1)
        self.assertEqual((self.read("name.txt"), self.trashed()), ("N", []))

    def test_lookalike_names_do_not_replace_each_other(self):
        self.put("straße.txt", "ONE"), self.put("strasse.txt", "TWO")
        self.assertEqual(self.move("/straße.txt", "/strasse.txt", "F"), 412)
        self.assertEqual((self.read("straße.txt"), self.read("strasse.txt")), ("ONE", "TWO"))
        self.assertEqual(self.move("/straße.txt", "/strasse.txt"), 201)
        self.assertEqual((self.read("strasse.txt"), self.trashed()), ("ONE", ["TWO"]))

    def test_folder_cannot_move_into_or_over_its_parent(self):
        self.put("dir/child/f.txt", "f"), self.put("dir/other.txt", "o")
        self.assertEqual(self.move("/dir/child", "/dir"), 403)
        self.assertEqual(self.move("/dir", "/dir/child/new"), 403)
        self.assertEqual((self.read("dir/child/f.txt"), self.read("dir/other.txt")), ("f", "o"))

    # --- broken connections and changing files ---
    def test_cut_off_upload_keeps_the_old_file_and_cleans_up_later(self):
        self.put("f.txt", "old")
        self.fake.on("^cat >", "offline")
        with contextlib.suppress(http.client.HTTPException, OSError):
            self.req("PUT", "/f.txt", b"new" * 1000)
        self.fake.online, self.phone._quiet_until = True, 0
        self.assertEqual(self.read("f.txt"), "old")
        self.assertEqual(self.req("PUT", "/g.txt", b"g")[0], 201)
        self.assertEqual(list((self.fake.root / ".phone_drive_tmp").iterdir()), [])

    def test_short_upload_is_refused(self):
        self.put("f.txt", "old")
        self.fake.on("^cat >", 3)
        self.assertEqual(self.req("PUT", "/f.txt", b"longer text")[0], 500)
        self.assertEqual((self.read("f.txt"), self.trashed()), ("old", []))

    def test_file_that_grew_after_listing_downloads_whole(self):
        self.put("v.mp4", "short")
        self.names()
        (self.fake.root / "v.mp4").write_text("much longer now")
        self.assertEqual(self.req("GET", "/v.mp4"), (200, b"much longer now"))

    def test_file_that_changes_during_download_is_not_a_full_copy(self):
        self.put("v.mp4", "AAAA")
        self.fake.on("^dd ", lambda: (self.fake.root / "v.mp4").write_text("BBBBBB"))
        self.assertIsNone(self.req("GET", "/v.mp4")[1])

    def test_lock_does_not_blank_a_new_file(self):
        self.names()
        (self.fake.root / "new.txt").write_text("JUST SAVED")
        self.assertIn(self.req("LOCK", "/new.txt")[0], (200, 201))
        self.assertEqual((self.read("new.txt"), self.trashed()), ("JUST SAVED", []))
        self.assertEqual(self.req("LOCK", "/made.txt")[0], 201)
        self.assertEqual(self.read("made.txt"), "")

    # --- names Windows cannot show ---
    def listing(self, *records):
        """Make the phone answer a listing with exactly these (kind, size, name)."""
        real = self.phone.shell

        def shell(command):
            code = re.search(r"-c '([0-9a-f]{32})\|", command)
            if not code or not command.startswith("if [ -d"):
                return real(command)
            c = code[1]
            return "DIR\n" + "".join(f"{c}|{k}|{s}|5|{phone_drive.ROOT}/{n}|{c}\n" for k, s, n in records)
        self.phone.shell = shell

    def test_hidden_names_are_announced(self):
        self.listing(("regular file", 1, "ok.txt"), ("regular file", 1, "Rec 12:30.m4a"),
                     ("regular file", 1, "a\nb.txt"), ("regular file", 1, "a\u2028b"))
        self.assertEqual(self.names(), [phone_drive.NOTE, "ok.txt"])
        status, note = self.req("GET", "/" + phone_drive.NOTE)
        self.assertEqual(status, 200)
        self.assertIn("3 item(s)", note.decode("utf-8-sig"))
        self.assertIn("Rec 12:30.m4a", note.decode("utf-8-sig"))
        self.assertEqual(self.req("DELETE", "/" + phone_drive.NOTE)[0], 204)

    def test_a_name_cannot_forge_another_entry(self):
        fake = f"x\nregular file|999|5|{phone_drive.ROOT}/bank.pdf"
        self.listing(("regular file", 3, "a"), ("regular file", 1, "a\nb.txt"), ("regular file", 1, fake))
        self.assertEqual(self.names(), [phone_drive.NOTE, "a"])
        self.assertEqual(self.phone.lookup(phone_drive.ROOT + "/a")[1], 3)

    @unittest.skipIf(WINDOWS, "Windows cannot make these files")
    def test_hidden_names_for_real(self):
        for name in ("a", "a\nb.txt", "Rec 12:30.m4a", "what?"):
            self.put(name, "123")
        self.assertEqual(self.names(), ["Download", phone_drive.NOTE, "a"])
        self.assertEqual(self.req("GET", "/a"), (200, b"123"))

    # --- who may use it, and bad requests ---
    def test_web_pages_are_refused(self):
        self.put("a.txt", "A")
        for extra in ({"Host": "evil.example"}, {"Origin": "http://evil.example"},
                      {"Referer": "http://evil.example/"}, {"Sec_Fetch_Site": "cross-site"}):
            with self.subTest(extra):
                self.assertEqual(self.req("GET", "/a.txt", **extra)[0], 403)

    def test_bad_requests_change_nothing(self):
        self.put("a", "A"), self.put("x", "X")
        for path in ("/a#b.txt", "/a?b", "/a#", "/a?", "//foo/a", "/../a", "/Download/%2e%2e/a", "/a%0Ab"):
            with self.subTest(path):
                self.assertIn(self.req("DELETE", path, raw=True)[0], (400, 403, 404))
        self.assertEqual(self.req("PUT", "/a", b"5\r\nhello\r\n0\r\n\r\n", Transfer_Encoding="chunked",
                                  Content_Length="15")[0], 501)
        self.assertEqual(self.req("PUT", "/a", b"XY", Content_Range="bytes 2-3/10")[0], 400)
        self.assertEqual(self.req("PUT", "/a", b"", Content_Length="-5")[0], 400)
        self.assertEqual((self.read("a"), self.read("x"), self.trashed()), ("A", "X", []))
        for path in ("/", "/Android", f"/{TRASH}"):
            self.assertEqual(self.req("DELETE", path)[0], 403)

    def test_only_the_secret_address_works(self):
        self.put("a.txt", "A")
        phone_drive.Handler.base = "/s3cret"
        for path in ("/", "/a.txt", "/s3cre/a.txt", "/s3cretx/a.txt", "/S3CRET/a.txt"):
            for method in ("GET", "PROPFIND", "DELETE"):
                self.assertIn(self.req(method, path)[0], (403, 404), (method, path))
        self.assertEqual(self.req("GET", "/s3cret/a.txt"), (200, b"A"))
        self.assertIn(b"<D:href>/s3cret/a.txt</D:href>", self.req("PROPFIND", "/s3cret/", Depth="1")[1])
        self.assertEqual(self.move("/s3cret/a.txt", "/s3cret/b.txt"), 201)
        self.assertEqual((self.move("/s3cret/b.txt", "/c.txt"), self.read("b.txt")), (403, "A"))

    def test_a_phone_that_cannot_prove_itself_gets_nothing(self):
        self.phone.key = "k" * 32
        self.put("a.txt", "A")
        self.assertEqual(self.req("PUT", "/b.txt", b"private")[0], 503)
        self.assertIsNone(self.read("b.txt"))
        self.put(".key", "k" * 32 + "\n")
        self.phone._quiet_until = 0
        self.assertEqual(self.req("PUT", "/b.txt", b"private")[0], 201)
        # swapped for another phone later on
        self.put(".key", "other\n")
        self.phone._checked = -999
        self.assertEqual(self.req("PUT", "/c.txt", b"private")[0], 503)
        self.assertIsNone(self.read("c.txt"))

    def test_old_addresses_are_skipped(self):
        self.put("a.txt", "A")
        self.fake.online, self.fake.adverts, self.fake.good = False, ["1.1.1.1:1", "2.2.2.2:2"], ["2.2.2.2:2"]
        self.assertEqual(self.req("GET", "/a.txt"), (200, b"A"))

    def test_strange_dates_do_not_break_the_folder(self):
        self.listing(("regular file", 1, "a.txt"))
        real = self.phone.shell
        for date in ("-99999999", "0", "48000000000"):
            self.phone.shell = lambda c, d=date: real(c).replace("|5|", f"|{d}|")
            self.phone.changed()
            self.assertEqual(self.names(), ["a.txt"], date)
        before = len(self.fake.commands)
        self.phone.touch("/x", -5), self.phone.touch("/x", 48000000000)
        self.assertEqual(len(self.fake.commands), before)

    def test_a_stalled_transfer_ends(self):
        self.put("a.txt", "A")
        ended, old = threading.Event(), phone_drive.STALL
        proc = type("P", (), {"kill": lambda s: ended.set()})()
        phone_drive.STALL = 0.5
        try:
            with phone_drive.Stall(proc):
                self.assertTrue(ended.wait(5))
        finally:
            phone_drive.STALL = old

    def test_phone_offline(self):
        self.fake.online = False
        self.assertEqual(self.req("PROPFIND", "/Download", Depth="1")[0], 503)
        self.assertEqual(self.req("PUT", "/a", b"A")[0], 503)


class Copy(unittest.TestCase):
    def setUp(self):
        self.fake = FakePhone()
        self.phone = self.fake.install()
        self.pc = Path(tempfile.mkdtemp())
        phone_copy.time = type("T", (), {"sleep": staticmethod(lambda s: None), "monotonic": time.monotonic})
        self.inbox = self.fake.root / "Download"

    def send(self, name="n.txt", text="PC"):
        (self.pc / name).write_text(text)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                phone_copy.send(self.phone, self.pc / name)
            except phone_copy.Stop as err:
                print(err)
        return out.getvalue()

    def get(self, name, target=None):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                phone_copy.get(self.phone, f"/sdcard/{name}", self.pc / (target or name), wait=0)
            except phone_copy.Stop as err:
                print(err)
        return out.getvalue()

    def inside(self):
        return {p.name: p.read_text() for p in self.inbox.iterdir()}

    def test_send(self):
        self.assertIn("Done", self.send("it's [1] $x.txt"))
        self.assertEqual(self.inside(), {"it's [1] $x.txt": "PC"})
        self.assertIn("not replacing", self.send("it's [1] $x.txt", "other"))
        self.assertEqual(self.inside(), {"it's [1] $x.txt": "PC"})

    def test_send_never_replaces_or_removes_phone_files(self):
        (self.inbox / "n.txt").write_text("PRECIOUS"), (self.inbox / "m.txt.part").write_text("OTHER APP")
        self.fake.on(r"\[ -e", "before")
        self.assertIn("FAILED", self.send())
        self.fake.on("^push", 1)
        self.assertIn("FAILED", self.send("m.txt"))
        self.assertIn("Done", self.send("m.txt"))
        self.assertEqual(self.inside(), {"n.txt": "PRECIOUS", "m.txt.part": "OTHER APP", "m.txt": "PC"})

    def test_send_when_the_name_appears_meanwhile_or_the_rename_fails(self):
        self.fake.on("^push", lambda: (self.inbox / "n.txt").write_text("NEW ON PHONE"))
        self.assertIn("not replacing", self.send())
        self.assertEqual(self.inside(), {"n.txt": "NEW ON PHONE"})
        self.fake.on("then echo EXISTS", "before")
        self.assertNotIn("Done", self.send("r.txt"))

    def test_get_resumes_and_matches(self):
        (self.fake.root / "big.bin").write_bytes(data := os.urandom(300000))
        self.fake.on("^dd ", 100000)
        out = self.get("big.bin")
        self.assertIn("dropped at 33%", out)
        self.assertIn("DONE", out)
        self.assertEqual((self.pc / "big.bin").read_bytes(), data)
        self.assertEqual([p.name for p in self.pc.iterdir()], ["big.bin"])
        self.assertIn("not replacing", self.get("big.bin"))

    def test_get_gives_up_on_a_file_the_phone_will_not_send(self):
        (self.fake.root / "bad.bin").write_bytes(b"x" * 1000)
        for sent in [0] * 9 + [400] + [0] * 10:  # progress in between starts the count again
            self.fake.on("^dd ", sent)
        self.assertIn("not sending this file", self.get("bad.bin"))
        self.assertEqual(self.fake.rules, [])
        self.assertFalse((self.pc / "bad.bin").exists())
        self.assertIn("DONE", self.get("bad.bin"))

    def test_get_leaves_other_partial_files_alone(self):
        (self.fake.root / "s.bin").write_bytes(b"right" * 100)
        (self.pc / "s.bin.part").write_text("someone else's")
        (self.pc / "s.bin.phonedrive-part").write_text("from a different file")
        (self.pc / "s.bin.phonedrive-info").write_text(json.dumps({"source": "/other", "state": "1|1"}))
        self.assertIn("DONE", self.get("s.bin"))
        self.assertEqual((self.pc / "s.bin").read_bytes(), b"right" * 100)
        self.assertEqual((self.pc / "s.bin.part").read_text(), "someone else's")

    def test_get_stops_when_the_file_changes(self):
        (self.fake.root / "c.bin").write_bytes(b"A" * 1000)
        self.fake.on("^dd ", 10)
        self.fake.on("^dd ", lambda: (self.fake.root / "c.bin").write_bytes(b"B" * 1200))
        self.assertNotIn("DONE", self.get("c.bin"))
        self.assertFalse((self.pc / "c.bin").exists())

    def test_get_needs_a_real_checksum(self):
        (self.fake.root / "k.bin").write_bytes(b"k" * 50)
        self.fake.on("^sha256sum", "lost")
        self.assertIn("DONE", self.get("k.bin"))

    def test_names_windows_cannot_store(self):
        self.assertEqual(phone_copy.pc_name("Rec 12:30?.bin"), "Rec 12_30_.bin")
        self.assertEqual(phone_copy.pc_name("dot."), "dot_")
        self.assertEqual(phone_copy.pc_name("con.txt"), "_con.txt")
        self.assertIn("cannot store", self.get("x", "Rec 12:30.bin"))
        self.assertIn("not on the phone", self.get("missing.bin"))

    def test_device_names(self):
        for name, ok in (("TEST123", True), ("adb-TEST123-abc._adb-tls-connect._tcp", True),
                         ("adb-TEST1234-abc._adb-tls-connect._tcp", False), ("TEST1234", False)):
            self.assertEqual(phone_drive.is_phone(name, "TEST123"), ok, name)


if __name__ == "__main__":
    unittest.main()
