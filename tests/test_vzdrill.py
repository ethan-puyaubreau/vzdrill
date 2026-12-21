"""Unit tests that need no Proxmox: python3 -m unittest discover tests"""
import datetime as dt
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vzdrill")
loader = importlib.machinery.SourceFileLoader("vzdrill", FILE)
sys.dont_write_bytecode = True
v = importlib.util.module_from_spec(importlib.util.spec_from_loader("vzdrill", loader))
loader.exec_module(v)

RUN = "20260101T000000-abcd"
GUEST = v.guest_config({"guest": {}}, "131")
SAFE = """arch: amd64
cores: 2
hostname: web
memory: 1024
net0: name=eth0,bridge=vmbr0,firewall=1,gw=192.0.2.1,hwaddr=BC:24:11:00:00:01,ip=192.0.2.10/24,tag=5,rate=10,type=veth
ostype: debian
rootfs: local-lvm:vm-131-disk-0,size=8G
swap: 512
unprivileged: 1
"""
HOSTILE = SAFE + """dev0: /dev/dri/renderD128,gid=104
features: nesting=1,keyctl=1,fuse=1,mount=nfs;cifs
hookscript: local:snippets/evil.sh
lock: backup
meta: ctime=1,uid=aaaaaaaaaaaaaaaaaaaa
mp0: /srv/live,mp=/data,backup=1
mp1: local-lvm:vm-131-disk-1,mp=/db,backup=1,size=512M,mountoptions=noatime
mp2: local-lvm:vm-131-disk-2,mp=/cache,size=1G
mp3: mp=/sneaky,volume=/etc,backup=1
mp4: /dev/sdb1,mp=/raw,backup=1
onboot: 1
protection: 1
startup: order=1
unused0: local-lvm:vm-131-disk-9
future_option: something
lxc.mount.entry: /etc etc none bind 0 0
lxc.cgroup2.devices.allow: a
lxc.hook.pre-start = /bin/evil
lxc.idmap: u 0 100000 65536
lxc.idmap: g 0 100000 65536
lxc.environment.runtime: TOKEN=secret
this line is garbage

[pve:pending]
mp7: /home,mp=/home,backup=1
[snap1]
hookscript: local:snippets/evil2.sh
"""


def restored(plan, vmid=990000):
    return "".join(f"{key}: local-lvm:vm-{vmid}-disk-{i},size=1G\n" for i, key in enumerate(plan["volumes"]))


class Allowlist(unittest.TestCase):
    def test_hostile_config_is_cleaned(self):
        plan = v.build_plan(HOSTILE, GUEST, "vzdrill0")
        self.assertIsNone(plan["refused"])
        final = v.final_config(plan, restored(plan), RUN)
        self.assertEqual(v.config_problems(final, 990000, "vzdrill0", RUN), [])
        for word in ("/srv/live", "/etc", "/dev", "evil", "hook", "vmbr0", "tag=", "BC:24:11", "131", "fuse",
                     "mount=", "future", "meta", "lock", "/home", "idmap", "cgroup", "protection", "startup"):
            self.assertNotIn(word, final, word)
        self.assertIn("features: nesting=1,keyctl=1\n", final)
        self.assertIn("onboot: 0\n", final)
        self.assertIn("mp1: local-lvm:vm-990000-disk-1,mp=/db,mountoptions=noatime,backup=1,size=1G\n", final)
        self.assertEqual(plan["not_in_backup"], ["mp0 /data", "mp2 /cache", "mp3 /sneaky", "mp4 /raw"])
        for word in ("dev0", "hookscript", "features.fuse", "features.mount", "future_option", "unused0",
                     "lxc.mount.entry", "lxc.hook.pre-start", "a line that is not understood"):
            self.assertIn(word, plan["dropped"], word)
        self.assertNotIn("secret", json.dumps(plan["dropped"]))

    def test_restore_command(self):
        args = v.restore_args(v.build_plan(HOSTILE, GUEST, "vzdrill0"), 990000, "local-lvm", RUN)
        self.assertEqual(args[:4], ["pct", "restore", "990000", "-"])
        self.assertEqual(args[args.index("--rootfs") + 1], "local-lvm:8")
        self.assertEqual(args[args.index("--mp1") + 1], "local-lvm:0.5,mp=/db,backup=1")
        self.assertEqual(args[args.index("--onboot") + 1], "0")
        self.assertEqual(args[args.index("--protection") + 1], "0")
        self.assertEqual(args[args.index("--unprivileged") + 1], "1")
        for word in ("--unique", "--force", "--mp0", "--mp2", "--mp3", "--mp4"):
            self.assertNotIn(word, args)

    def test_every_unsafe_final_config_is_found(self):
        plan = v.build_plan(SAFE, GUEST, "vzdrill0")
        good = v.final_config(plan, restored(plan), RUN)
        self.assertEqual(v.config_problems(good, 990000, "vzdrill0", RUN), [])
        for extra in ("hookscript: local:snippets/x\n", "dev0: /dev/kvm\n", "lxc.mount.entry: /a b none bind\n",
                      "mp0: /srv,mp=/srv\n", "mp0: local-lvm:vm-131-disk-1,mp=/srv\n", "onboot: 1\n",
                      "net1: name=eth1,bridge=vmbr0\n", "features: fuse=1\n", "unused0: local-lvm:vm-131-disk-0\n",
                      "startup: order=1\n", "[pve:pending]\nonboot: 1\n", "???\n"):
            self.assertTrue(v.config_problems(good + extra, 990000, "vzdrill0", RUN), extra)
        self.assertTrue(v.config_problems(good, 990000, "vzdrill1", RUN))
        self.assertTrue(v.config_problems(good, 990000, "vzdrill0", "other"))
        self.assertTrue(v.config_problems(good.replace("onboot: 0\n", ""), 990000, "vzdrill0", RUN))

    def test_refusals(self):
        for extra, word in (("template: 1\n", "template"), ("lxc.idmap: u 0 200000 65536\n", "idmap"),
                            ("unprivileged: 0\n", "privileged"), ("rootfs: /srv/root\n", "host path")):
            self.assertIn(word, v.build_plan(SAFE + extra, GUEST, "b")["refused"], extra)
        self.assertIn("privileged", v.build_plan(SAFE.replace("unprivileged: 1\n", ""), GUEST, "b")["refused"])
        allowed = v.build_plan(SAFE + "unprivileged: 0\n", {**GUEST, "allow_privileged": True}, "b")
        self.assertIsNone(allowed["refused"])
        self.assertEqual(allowed["keep"]["unprivileged"], "0")

    def test_bad_values(self):
        plan = v.build_plan(SAFE + "hostname: a b;c\ncores: many\n", GUEST, "b")
        self.assertNotIn("cores", plan["keep"])
        self.assertIn("hostname (unexpected value)", plan["dropped"])
        for line in ("mp0: local-lvm:x,mp=/a/../../etc,backup=1,size=1G\n", "mp0: local-lvm:x,mp=/a,backup=1\n",
                     "rootfs: local-lvm:x\n"):
            with self.assertRaises(v.Stop):
                v.build_plan(SAFE + line, GUEST, "b")

    def test_network(self):
        net = v.props(v.drill_net(2, "name=lan,bridge=vmbr9,ip=dhcp,ip6=auto,tag=3,mtu=9000", "b0", "M"), "name")
        self.assertEqual(net, {"name": "lan", "bridge": "b0", "hwaddr": "M", "ip": "198.51.100.12/24",
                               "type": "veth"})
        net = v.props(v.drill_net(0, "name=eth0,bridge=x,ip=192.0.2.5/24,gw=192.0.2.1,ip6=2001:db8::2/64,"
                                     "gw6=2001:db8::1", "b0", "M"), "name")
        self.assertEqual((net["ip"], net["gw"], net["ip6"], net["gw6"]),
                         ("192.0.2.5/24", "192.0.2.1", "2001:db8::2/64", "2001:db8::1"))
        self.assertEqual(v.drill_net(0, "name=../x,bridge=x,ip=1;2", "b0", "M"),
                         "name=eth0,bridge=b0,hwaddr=M,type=veth")

    def test_sizes_and_room(self):
        self.assertEqual([v.size_bytes(s) for s in ("512M", "8G", "1.5G", "1T", "4096K")],
                         [512 << 20, 8 << 30, 3 << 29, 1 << 40, 4 << 20])
        for bad in (None, "", "0", "big"):
            with self.assertRaises(v.Stop):
                v.size_bytes(bad)
        cfg = {"storage": "s", "storage_reserve_percent": 10, "memory_reserve_mb": 1000}
        status = {"total": 100 << 30, "avail": 20 << 30}
        self.assertIsNone(v.room_problem(10 << 30, 500, status, 1500, cfg))
        self.assertIn("room", v.room_problem((10 << 30) + 1, 500, status, 1500, cfg))
        self.assertIn("memory", v.room_problem(1, 501, status, 1500, cfg))
        self.assertEqual(v.build_plan(SAFE, {**GUEST, "memory_mb": 256}, "b")["keep"]["memory"], "256")
        self.assertEqual(v.build_plan(SAFE, {**GUEST, "memory_mb": 4096}, "b")["keep"]["memory"], "1024")


class Ownership(unittest.TestCase):
    state = {"run": RUN, "step": "guest"}

    def test_marker(self):
        self.assertTrue(v.is_ours(f"#vzdrill run={RUN}\narch: amd64\n", self.state))
        self.assertFalse(v.is_ours("arch: amd64\n", self.state))
        self.assertFalse(v.is_ours(f"#vzdrill run={RUN}x\n", self.state))
        self.assertFalse(v.is_ours(f"arch: amd64\n[snap]\n#vzdrill run={RUN}\n", self.state))

    def test_half_made_guest(self):
        state = {"run": RUN, "step": "restore", "identity": "uid=a"}
        self.assertTrue(v.is_ours("lock: create\nmeta: uid=a\n", state))
        self.assertFalse(v.is_ours("lock: create\nmeta: uid=b\n", state))
        self.assertFalse(v.is_ours("lock: create\nmeta: uid=a\nrootfs: s:vm-1-disk-0\n", state))
        self.assertFalse(v.is_ours("lock: create\nmeta: uid=a\n", {**state, "identity": None}))
        self.assertTrue(v.is_ours("lock: create\n", {**state, "identity": None}))      # no identity before 9.2
        self.assertFalse(v.is_ours("meta: uid=a\n", state))
        self.assertFalse(v.is_ours("lock: create\nmeta: uid=a\n", {**state, "step": "guest"}))

    def test_volumes(self):
        for volid in ("local-lvm:vm-990000-disk-0", "local:990000/vm-990000-disk-0.raw", "zfs:subvol-990000-disk-1"):
            self.assertTrue(v.own_volume(volid, 990000), volid)
        for volid in ("local-lvm:vm-131-disk-0", "/srv", "local-lvm:vm-9900001-disk-0",
                      "local:131/vm-990000-disk-0.raw", ""):
            self.assertFalse(v.own_volume(volid, 990000), volid)


class Config(unittest.TestCase):
    def test_spec_example(self):
        with open(os.path.join(os.path.dirname(FILE), "examples", "vzdrill.toml"), encoding="utf-8") as f:
            cfg = v.parse_config(f.read())
        self.assertEqual(cfg["guest"]["131"]["max_age"], 48 * 3600)
        self.assertEqual([p["type"] for p in cfg["guest"]["106"]["probe"]], ["tcp", "fresh", "exec"])

    def test_errors(self):
        base = 'storage = "s"\n'
        self.assertEqual(v.parse_config(base)["vmid_range"], [990000, 990099])
        for text in ("", "storage = 1", base + "typo = 1", base + "vmid_range = [5, 1]", base + 'boot_timeout = "3"',
                     base + "[guest.1]\nmaxage = '1h'", base + "[guest.1.probe]\ntype = 'tcp'\nport = 1",
                     base + "[[guest.1.probe]]\ntype = 'tcp'", base + "[[guest.1.probe]]\ntype = 'ping'",
                     base + "[[guest.1.probe]]\ntype = 'tcp'\nport = 1\nexpect_boddy = 'x'",
                     base + "[[guest.1.probe]]\ntype = 'http'\nurl = 'file:///etc/passwd'",
                     base + "[[guest.1.probe]]\ntype = 'exec'\ncommand = 'ls'", base + "guest = 3",
                     base + "memory_reserve_mb = -1", base + "bridge = 'a/b'", base + "notify_on = ['OOPS']", "x ="):
            with self.assertRaises(v.Stop, msg=text) as caught:
                v.parse_config(text)
            self.assertEqual(caught.exception.verdict, "ERROR")


def make_tar(names=("etc/vzdump/pct.conf", "var/lib/app/data.db", "var/lib/app/old.db"), big=300000):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for i, name in enumerate(names):
            data = SAFE.encode() if name.endswith("pct.conf") else os.urandom(big)
            info = tarfile.TarInfo("./" + name)
            info.size, info.mtime = len(data), 1000 - i
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def squeeze(tool, data):
    return subprocess.run(tool, input=data, capture_output=True, check=True).stdout


class Stream(unittest.TestCase):
    def walk(self, data, patterns=(), stream=False, size=None, digest=None):
        """The same calls as a drill, with a buffer in place of pct."""
        with tempfile.TemporaryFile() as f:
            f.write(data)
            f.seek(0)
            source = v.Source(f.fileno())
            archive = v.Archive(source.proc.stdout)
            sink, newest = io.BytesIO(), {}
            raw = archive.config()
            if raw is None:
                while source.proc.stdout.read(v.CHUNK):
                    pass
            else:
                newest = archive.rest(sink, patterns)
            code = source.finish()
            source.proc.stdout.close()
            source.log.close()
        ok = None if digest is None else digest == source.sha.hexdigest()
        self.assertEqual(source.count, len(data))
        return raw, sink.getvalue(), newest, v.archive_verdict(
            stream, source.read_error, code, source.leftover, archive.broken, source.count, size, ok)

    def test_replay_is_identical(self):
        tar = make_tar()
        for data in (tar, squeeze(["zstd", "-qc"], tar), squeeze(["gzip", "-c"], tar)):
            raw, sent, newest, bad = self.walk(data, ["/var/lib/app/*", "/none"],
                                                 digest=hashlib.sha256(data).hexdigest())
            self.assertIsNone(bad)
            self.assertEqual(raw, SAFE)
            self.assertEqual(sent, tar)
            self.assertEqual(newest, {"/var/lib/app/*": 999})

    def test_truncated(self):
        tar = make_tar()
        for data in (tar, squeeze(["zstd", "-qc"], tar)):
            for cut in (300, len(data) // 2, len(data) - (10240 if data is tar else 5)):
                short = data[:cut]
                self.assertEqual(self.walk(short)[3][0], "FAIL", cut)
                self.assertEqual(self.walk(short, stream=True)[3][0], "ERROR", cut)
                self.assertEqual(self.walk(short, stream=True, size=len(data))[3][0], "ERROR", cut)
                self.assertEqual(self.walk(short, stream=True, size=cut)[3][0], "FAIL", cut)

    def test_cut_between_two_members(self):
        # GNU tar accepts this without a word, so vzdrill has to see it.
        tar = make_tar(big=512)
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            offset = t.getmembers()[2].offset
        self.assertEqual(self.walk(tar[:offset])[3][0], "FAIL")

    def test_flipped_byte(self):
        tar = make_tar(big=3 << 20)
        data = bytearray(squeeze(["zstd", "-qc"], tar))
        data[len(data) // 2] ^= 1
        self.assertEqual(self.walk(bytes(data))[3][0], "FAIL")
        plain = bytearray(tar)
        plain[len(plain) // 2] ^= 1      # only a hash can see this one
        self.assertIsNone(self.walk(bytes(plain))[3])
        self.assertEqual(self.walk(bytes(plain), digest=hashlib.sha256(tar).hexdigest())[3][0], "FAIL")
        header = bytearray(tar)
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            header[t.getmembers()[1].offset + 3] ^= 1
        self.assertEqual(self.walk(bytes(header))[3][0], "FAIL")

    def test_large_sparse_member(self):
        # What GNU tar writes for a sparse file with more than 8 GiB of data, at a small scale.
        out = io.BytesIO(make_tar(["etc/vzdump/pct.conf"]).rstrip(b"\0"))
        out.seek(0, 2)
        out.write(bytes(-out.tell() % 512))
        stored = b"1\n8192\n1024\n".ljust(512, b"\0") + b"x" * 1024
        with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as tar:
            info = tarfile.TarInfo("./GNUSparseFile.0/disk")
            info.size = len(stored)
            info.pax_headers = {"GNU.sparse.major": "1", "GNU.sparse.minor": "0", "GNU.sparse.name": "./disk",
                                "GNU.sparse.realsize": "9216", "size": str(len(stored))}
            tar.addfile(info, io.BytesIO(stored))
            last = tarfile.TarInfo("./after")
            last.mtime = 77
            tar.addfile(last)
        _, sent, newest, bad = self.walk(out.getvalue(), ["/after"])
        self.assertIsNone(bad)
        self.assertEqual((sent, newest), (out.getvalue(), {"/after": 77}))

    def test_hard_links_count(self):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as tar:
            conf = tarfile.TarInfo("./etc/vzdump/pct.conf")
            conf.size = len(SAFE)
            tar.addfile(conf, io.BytesIO(SAFE.encode()))
            link = tarfile.TarInfo("./b.db")
            link.type, link.linkname, link.mtime = tarfile.LNKTYPE, "./a.db", 5
            tar.addfile(link)
        self.assertEqual(self.walk(out.getvalue(), ["/b.db"])[2], {"/b.db": 5})

    def test_config_not_first(self):
        with self.assertRaises(v.Stop) as caught:
            self.walk(make_tar([f"f{i}" for i in range(16)] + ["etc/vzdump/pct.conf"], big=10))
        self.assertEqual(caught.exception.verdict, "ERROR")
        with self.assertRaises(v.Stop) as caught:
            self.walk(b"VMA\0" + bytes(20000))
        self.assertEqual(caught.exception.verdict, "SKIPPED")

    def test_verdict_table(self):
        def verdict(stream=False, read_error=None, code=0, leftover=0, tar=None, count=9, size=None, ok=None):
            return (v.archive_verdict(stream, read_error, code, leftover, tar, count, size, ok) or [None])[0]
        self.assertIsNone(verdict())
        self.assertIsNone(verdict(stream=True, size=9, ok=True))
        self.assertEqual(verdict(ok=False), "FAIL")
        self.assertEqual(verdict(read_error="I/O error", code=1), "ERROR")
        self.assertEqual(verdict(code=-9), "ERROR")
        self.assertEqual(verdict(code=1), "FAIL")
        self.assertEqual(verdict(stream=True, code=1), "ERROR")
        self.assertEqual(verdict(stream=True, code=1, leftover=5), "FAIL")
        self.assertEqual(verdict(stream=True, tar="x", size=9), "FAIL")
        self.assertEqual(verdict(stream=True, size=10), "ERROR")
        self.assertEqual(verdict(stream=True, size=8), "ERROR")


class Probes(unittest.TestCase):
    def serve(self, answer):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def loop():
            try:
                conn, _ = server.accept()
                conn.recv(4096)
                conn.sendall(answer)
                conn.close()
            except OSError:
                pass
        threading.Thread(target=loop, daemon=True).start()
        return server.getsockname()[1]

    def http(self, answer, **kw):
        probe = {"type": "http", "url": f"http://127.0.0.1:{self.serve(answer)}/x", "expect_status": 200,
                 "expect_body": None, **kw}
        return v.net_probe(probe)

    def test_http(self):
        ok = b"HTTP/1.0 200 OK\r\n\r\nall ok"
        self.assertIsNone(self.http(ok))
        self.assertIsNone(self.http(ok, expect_body="ok"))
        self.assertIn("body", self.http(ok, expect_body="green"))
        self.assertIn("503", self.http(b"HTTP/1.0 503 No\r\n\r\n"))

    def test_tcp(self):
        self.assertIsNone(v.net_probe({"type": "tcp", "host": "127.0.0.1", "port": self.serve(b"")}))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            with self.assertRaises(OSError):
                v.net_probe({"type": "tcp", "host": "127.0.0.1", "port": s.getsockname()[1]})

    def test_tcp_answers(self):
        port = self.serve(b"")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            refused = s.getsockname()[1]
        self.assertEqual(v.tcp_answers(["127.0.0.1"], [port], 0.2), {"127.0.0.1"})
        self.assertEqual(v.tcp_answers(["127.0.0.1"], [refused], 0.2), {"127.0.0.1"})
        with mock.patch.object(socket.socket, "connect_ex", return_value=101):     # no route
            self.assertEqual(v.tcp_answers(["192.0.2.1"], [22], 0), set())

    def test_exec_and_fresh(self):
        probe = {"expect_output": "ok"}
        self.assertIsNone(v.exec_problem(probe, 0, "ok\n", ""))
        self.assertTrue(v.exec_problem(probe, 0, "not ok\n", ""))
        self.assertTrue(v.exec_problem(probe, 1, "ok\n", ""))
        fresh = {"path": "/x", "within": 3600}
        self.assertIsNone(v.fresh_problem(fresh, 10000, 13600))
        self.assertTrue(v.fresh_problem(fresh, 10000, 13601))
        self.assertTrue(v.fresh_problem(fresh, None, 1))

    def test_openrc(self):
        self.assertTrue(v.openrc_settled(["openrc", "default"]))
        for words in (["openrc"], ["openrc", "boot"], ["openrc", "sysinit"], ["openrc", "default", "starting"]):
            self.assertFalse(v.openrc_settled(words), words)


class Reports(unittest.TestCase):
    entries = [{"guest": "1", "verdict": "PASS", "time": 10, "restore_s": 5},
               {"guest": "1", "verdict": "FAIL", "time": 20},
               {"guest": "2", "verdict": "PASS", "time": 15}]

    def test_next(self):
        found = {"1": "a", "2": "b", "3": "c"}
        runs = v.last_runs(self.entries)
        self.assertEqual(v.next_archive(found, runs), "c")
        del found["3"]
        # Guest 1 has the older PASS, but it was drilled last: no guest may take every night.
        self.assertEqual(v.next_archive(found, runs), "b")
        self.assertIsNone(v.next_archive({}, runs))

    def test_metrics(self):
        text = v.metrics(self.entries)
        self.assertIn('vzdrill_last_run_timestamp_seconds{guest="1"} 20\n', text)
        self.assertIn('vzdrill_last_pass_timestamp_seconds{guest="1"} 10\n', text)
        self.assertIn('vzdrill_last_verdict{guest="1",verdict="FAIL"} 1\n', text)
        self.assertIn('vzdrill_last_verdict{guest="1",verdict="PASS"} 0\n', text)

    def test_names_and_dates(self):
        guest, date = v.archive_name("/x/vzdump-lxc-131-2026_01_02-03_04_05.tar.zst")
        self.assertEqual((guest, date.replace(tzinfo=None)), ("131", dt.datetime(2026, 1, 2, 3, 4, 5)))
        self.assertEqual(v.archive_name("backup.tar"), (None, None))
        self.assertIsNone(v.parse_date("yesterday"))
        self.assertEqual(v.parse_date("2026-01-02T00:00:00+00:00").timestamp(), 1767312000)

    def test_exit_codes(self):
        self.assertEqual([v.exit_code({"verdict": x}) for x in v.EXIT], [0, 1, 2, 3, 4])
        self.assertEqual(v.exit_code({"verdict": "PASS", "notify_error": "x"}), 2)
        self.assertEqual(v.exit_code({"verdict": "FAIL", "notify_error": "x"}), 1)

    def test_a_leftover_is_never_a_pass(self):
        with mock.patch.object(v.Drill, "drill", return_value="PASS"), \
                mock.patch.object(v.Drill, "cleanup", lambda self: self.report["leftovers"].append("guest 1")):
            report = v.Drill({}, mock.Mock(name="args")).execute()
        self.assertEqual(report["verdict"], "ERROR")

    def test_a_crash_never_exits_with_the_code_of_fail(self):
        with mock.patch.object(v, "load_config", side_effect=PermissionError("x")), mock.patch.object(v, "say"):
            self.assertEqual(v.main(["status"]), 2)

    def test_next_without_its_disk_is_reported(self):
        cfg = v.parse_config('storage = "s"\narchive_dirs = ["/nonexistent"]')
        args = v.parser().parse_args(["run", "--next"])
        report = v.Drill(cfg, args).execute()
        self.assertEqual(report["verdict"], "ERROR")
        self.assertIn("cannot list", report["detail"])
        json.dumps(report)

    def test_history_skips_what_it_cannot_use(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(v, "STATE_DIR", folder):
            with open(folder + "/history.jsonl", "w") as f:
                f.write('{"guest": null, "verdict": "ERROR", "time": 1}\nnot json\n{"guest": "1"}\n'
                        '{"guest": "1", "verdict": "PASS", "time": 5}\n')
            self.assertEqual([e["time"] for e in v.history()], [5])

    def test_a_renamed_file_has_no_date(self):
        cfg = v.parse_config('storage = "s"\n[guest.1]\nmax_age = "2d"')
        with tempfile.NamedTemporaryFile() as f:
            args = v.parser().parse_args(["run", f.name, "--name", "1"])
            self.assertIn("--date", v.Drill(cfg, args).execute()["detail"])

    def test_a_guest_on_another_node_is_a_leftover(self):
        state = {"run": RUN, "vmid": 990000, "step": "guest", "storage": "s", "bridge": "none0"}
        with mock.patch.object(v, "cluster_guests", return_value={"990000"}):
            self.assertIn("not touched", v.remove(state, 990000, 990099)[0])

    def test_a_slow_node_is_not_a_bad_backup(self):
        drill = v.Drill({"boot_timeout": 0.01}, mock.Mock())
        with mock.patch.object(v, "sh", return_value=(124, "", "timed out")), mock.patch.object(v, "pause"):
            with self.assertRaises(v.Stop) as caught:
                drill.settle(990000)
        self.assertNotIn("stopped", caught.exception.detail)

    def test_a_bug_is_an_error(self):
        with mock.patch.object(v.Drill, "drill", side_effect=KeyError("x")):
            self.assertEqual(v.Drill({}, mock.Mock()).execute()["verdict"], "ERROR")


if __name__ == "__main__":
    unittest.main()
