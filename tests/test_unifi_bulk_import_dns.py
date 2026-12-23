"""
Test suite for unifi_bulk_import_dns.py - standard library only.

    python3 -m unittest discover -s tests -v
"""

import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "unifi_bulk_import_dns.py")
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import unifi_bulk_import_dns as uid  # noqa: E402
from mock_unifi import API_KEY, MockUniFi  # noqa: E402


def parse(text):
    res = uid.ParseResult()
    uid.parse_records_text(text, "t", res)
    uid.finalize_records(res)
    return res


def recs(res):
    return [(r.rtype, r.domain, r.value, r.ttl, r.enabled) for r in res.records]


# ════════════════════════════════════════════════════════════════════════════
#  Parsing
# ════════════════════════════════════════════════════════════════════════════

class TestListParsing(unittest.TestCase):
    def test_hosts_style_multiple_names(self):
        r = parse("192.168.1.10 nas.home.lan nas")
        self.assertEqual(recs(r), [("A", "nas.home.lan", "192.168.1.10", None, True),
                                   ("A", "nas", "192.168.1.10", None, True)])

    def test_name_first_and_ipv6(self):
        r = parse("nas.home.lan 192.168.1.10\nnas.home.lan fd00::10")
        self.assertEqual([x[:3] for x in recs(r)], [("A", "nas.home.lan", "192.168.1.10"),
                                                    ("AAAA", "nas.home.lan", "fd00::10")])

    def test_csv_without_header_with_ttl(self):
        r = parse("nas.home.lan,192.168.1.10,600")
        self.assertEqual(recs(r), [("A", "nas.home.lan", "192.168.1.10", 600, True)])

    def test_explicit_types_and_bind_style(self):
        r = parse("A,nas.home.lan,192.168.1.10\nmedia.home.lan. 300 IN CNAME nas.home.lan.\n"
                  "CNAME git.home.lan nas.home.lan")
        self.assertEqual(recs(r), [("A", "nas.home.lan", "192.168.1.10", None, True),
                                   ("CNAME", "media.home.lan", "nas.home.lan", 300, True),
                                   ("CNAME", "git.home.lan", "nas.home.lan", None, True)])

    def test_two_names_mean_cname_and_arrows(self):
        r = parse("wiki.home.lan -> nas.home.lan")
        self.assertEqual(recs(r), [("CNAME", "wiki.home.lan", "nas.home.lan", None, True)])

    def test_comments_blank_lines_case(self):
        r = parse("# header comment\n\n  NAS.Home.LAN   192.168.1.10   # inline\n// other\n")
        self.assertEqual([x[:3] for x in recs(r)], [("A", "nas.home.lan", "192.168.1.10")])

    def test_semicolon_and_tab_delimiters(self):
        self.assertEqual(len(parse("a.lan;10.0.0.1\nb.lan;10.0.0.2").records), 2)
        self.assertEqual(len(parse("a.lan\t10.0.0.1").records), 1)

    def test_junk_is_not_guessed_as_cname(self):
        r = parse("bad line here\njust words\na.lan b.lan c.lan")
        self.assertEqual(r.records, [])
        self.assertEqual(len(r.invalid), 3)
        self.assertEqual(len(parse("CNAME a.lan b.lan target.lan").records), 2)  # explicit is fine

    def test_disabled_keyword(self):
        self.assertEqual(recs(parse("a.lan 10.0.0.1 disabled"))[0][4], False)

    def test_invalid_entries_reported(self):
        r = parse("999.1.1.1 bad.lan\nbad6.lan fd00::zz::1\nonlyone\n*.wild.lan 10.0.0.1\nA x.lan fd00::1\n"
                  "CNAME c.lan 10.0.0.1\nloop.lan CNAME loop.lan\nbig.lan 10.0.0.1 9999999")
        self.assertEqual(r.records, [])
        reasons = " | ".join(w for _, w in r.invalid)
        for needle in ("isn't a valid one", "couldn't understand", "wildcard", "IPv6 address but the type says A",
                       "must point to a hostname", "point to itself", "above UniFi's maximum"):
            self.assertIn(needle, reasons)

    def test_unsupported_types(self):
        r = parse("MX example.com mail.example.com\nTXT x.lan hello")
        self.assertEqual(len(r.unsupported), 2)

    def test_duplicates_and_conflicts_inside_input(self):
        r = parse("a.lan 10.0.0.1\na.lan 10.0.0.1\nb.lan CNAME x.lan\nb.lan CNAME y.lan\n"
                  "b.lan 10.0.0.9\nc.lan 10.0.0.3\nc.lan CNAME x.lan")
        self.assertEqual(r.duplicates, 1)
        self.assertEqual([x[:3] for x in recs(r)], [("A", "a.lan", "10.0.0.1"),
                                                    ("CNAME", "b.lan", "x.lan"),
                                                    ("A", "c.lan", "10.0.0.3")])
        self.assertEqual(len(r.invalid), 3)

    def test_multiple_ips_same_name_allowed(self):
        self.assertEqual(len(parse("rr.lan 10.0.0.1\nrr.lan 10.0.0.2").records), 2)


class TestCsvHeader(unittest.TestCase):
    def test_template_round_trip(self):
        r = parse(uid.EXAMPLE_CSV)
        self.assertEqual(r.fmt, "CSV with header")
        self.assertEqual(recs(r), [
            ("A", "nas.home.lan", "192.168.1.10", 300, True),
            ("A", "printer.home.lan", "192.168.1.11", 0, True),
            ("AAAA", "nas.home.lan", "fd00::10", None, True),
            ("CNAME", "media.home.lan", "nas.home.lan", 3600, True),
            ("A", "router.home.lan", "192.168.1.1", None, True)])

    def test_ttl_auto_and_numbers(self):
        r = parse("type,domain,value,ttl\nA,a.lan,10.0.0.1,AUTO\nA,b.lan,10.0.0.2,600\nA,c.lan,10.0.0.3,\n")
        self.assertEqual([x[3] for x in recs(r)], [0, 600, None])
        self.assertEqual(uid.parse_ttl_arg("auto"), 0)
        self.assertEqual(uid.parse_ttl_arg("300"), 300)
        for bad in ("-5", "abc", "604801"):
            with self.assertRaises(Exception):
                uid.parse_ttl_arg(bad)
        self.assertEqual(uid.fmt_ttl(0), "auto")
        self.assertEqual(uid.fmt_ttl(300), "300")

    def test_header_aliases_column_order_and_bom(self):
        r = parse("﻿IP Address,Hostname,Notes,Enabled\n10.0.0.1,a.lan,printer,no\n")
        self.assertEqual(recs(r), [("A", "a.lan", "10.0.0.1", None, False)])

    def test_bad_cells(self):
        r = parse("type,domain,value,ttl,enabled\nA,a.lan,10.0.0.1,abc,\nA,b.lan,10.0.0.2,,maybe\n"
                  "SPF,c.lan,10.0.0.3,,\nA,,10.0.0.4,,")
        self.assertEqual(r.records, [])
        self.assertEqual(len(r.invalid), 4)


class TestPihole(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _tar(self, files):
        p = os.path.join(self.tmp, "b.tar.gz")
        with tarfile.open(p, "w:gz") as t:
            for name, text in files.items():
                data = text.encode()
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                t.addfile(ti, io.BytesIO(data))
        return p

    def test_v5(self):
        p = self._tar({"custom.list": "192.168.1.10 nas.lan\nfd00::1 nas.lan\n",
                       "dnsmasq.d/05-pihole-custom-cname.conf": "cname=a.lan,b.lan,nas.lan,600\n",
                       "dnsmasq.d/99.conf": "address=/ads/0.0.0.0\nhost-record=pi.lan,10.0.0.2\n"})
        r = uid.parse_pihole(p)
        uid.finalize_records(r)
        self.assertIn("v5", r.fmt)
        self.assertEqual(sorted(x[:4] for x in recs(r)), sorted([
            ("A", "nas.lan", "192.168.1.10", None), ("AAAA", "nas.lan", "fd00::1", None),
            ("CNAME", "a.lan", "nas.lan", 600), ("CNAME", "b.lan", "nas.lan", 600),
            ("A", "pi.lan", "10.0.0.2", None)]))
        self.assertEqual(len(r.unsupported), 1)

    def test_v6_zip_and_fallback_toml(self):
        toml = ('[dns]\n  hosts = [\n    "10.0.0.1 a.lan b.lan",\n    "fd00::2 c.lan"\n  ]\n'
                '  cnameRecords = ["d.lan,a.lan", "e.lan,a.lan,60"]\n[dhcp]\n  hosts = ["x,10.9.9.9,zz"]\n')
        p = os.path.join(self.tmp, "b.zip")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("etc/pihole/pihole.toml", toml)
        r = uid.parse_pihole(p)
        self.assertIn("v6", r.fmt)
        self.assertEqual(len(r.records), 5)
        # exercise the regex fallback used on Python < 3.11
        import builtins
        real = builtins.__import__
        builtins.__import__ = lambda n, *a, **k: (_ for _ in ()).throw(ImportError()) if n == "tomllib" else real(n, *a, **k)
        try:
            hosts, cnames = uid._toml_dns_arrays(toml)
        finally:
            builtins.__import__ = real
        self.assertEqual(hosts, ["10.0.0.1 a.lan b.lan", "fd00::2 c.lan"])
        self.assertEqual(cnames, ["d.lan,a.lan", "e.lan,a.lan,60"])

    def test_corrupt_and_wrong_archives(self):
        bad = os.path.join(self.tmp, "bad.zip")
        with open(bad, "wb") as f:
            f.write(b"PK\x03\x04garbage")
        with self.assertRaises(uid.InputError):
            uid.parse_pihole(bad)
        empty = os.path.join(self.tmp, "empty.zip")
        with zipfile.ZipFile(empty, "w") as z:
            z.writestr("readme.txt", "hi")
        with self.assertRaisesRegex(uid.InputError, "Teleporter"):
            uid.parse_pihole(empty)
        with self.assertRaisesRegex(uid.InputError, "not found"):
            uid.parse_pihole(os.path.join(self.tmp, "missing.zip"))


# ════════════════════════════════════════════════════════════════════════════
#  Settings
# ════════════════════════════════════════════════════════════════════════════

class TestSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old_env = dict(os.environ)
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp)
        for k in uid.CONFIG_KEYS:
            os.environ.pop(k, None)
        os.environ["XDG_CONFIG_HOME"] = os.path.join(self.tmp, "cfg")
        uid.NON_INTERACTIVE = True

    def tearDown(self):
        os.chdir(self.old_cwd)
        os.environ.clear()
        os.environ.update(self.old_env)
        uid.NON_INTERACTIVE = False
        shutil.rmtree(self.tmp)

    def args(self, *a):
        return uid.parse_args(["--non-interactive", *a])

    def test_precedence_flag_env_config(self):
        cfg = os.path.join(self.tmp, "c.env")
        uid.write_env_file(cfg, {"UNIFI_URL": "https://from-config", "UNIFI_API_KEY": "cfgkey",
                                 "UNIFI_SITE": "cfgsite", "UNIFI_INSECURE": "true"})
        self.assertEqual(oct(os.stat(cfg).st_mode & 0o777), "0o600")
        s = uid.resolve_settings(self.args("--config", cfg))
        self.assertEqual((s.url, s.api_key, s.site, s.insecure), ("https://from-config", "cfgkey", "cfgsite", True))
        os.environ["UNIFI_URL"] = "https://from-env"
        os.environ["UNIFI_API_KEY"] = "envkey"
        s = uid.resolve_settings(self.args("--config", cfg))
        self.assertEqual((s.url, s.api_key), ("https://from-env", "envkey"))
        self.assertEqual(s.sources["api_key"], "environment variable UNIFI_API_KEY")
        s = uid.resolve_settings(self.args("--config", cfg, "-u", "https://from-flag"))
        self.assertEqual(s.url, "https://from-flag")

    def test_api_key_file_and_dotenv_parsing(self):
        kf = os.path.join(self.tmp, "key")
        with open(kf, "w") as f:
            f.write("  filekey\n")
        with open(".env", "w") as f:
            f.write("# c\nexport UNIFI_URL='https://dotenv'  \nOTHER=x\nUNIFI_SITE=lab # comment\nbadline\n")
        s = uid.resolve_settings(self.args("--api-key-file", kf))
        self.assertEqual((s.url, s.api_key, s.site), ("https://dotenv", "filekey", "lab"))

    def test_missing_settings_error(self):
        with self.assertRaises(uid.ConfigError) as cm:
            uid.resolve_settings(self.args())
        self.assertIn("missing UniFi URL and API key", str(cm.exception))
        self.assertIn("--setup", cm.exception.hint)

    def test_bad_inputs(self):
        with self.assertRaisesRegex(uid.ConfigError, "config file not found"):
            uid.resolve_settings(self.args("--config", "nope.env"))
        with self.assertRaisesRegex(uid.ConfigError, "api-key-file"):
            uid.resolve_settings(self.args("--api-key-file", "nope"))
        with self.assertRaisesRegex(uid.ConfigError, "CA file not found"):
            uid.resolve_settings(self.args("-u", "x", "--api-key-file", __file__, "--ca-file", "nope.pem"))

    def test_mask_never_reveals_short_keys(self):
        self.assertEqual(uid.mask("short"), "••••••••")
        self.assertTrue(uid.mask("a" * 20 + "WXYZ").endswith("WXYZ"))

    def test_base_url(self):
        self.assertEqual(uid.build_base_url("192.168.1.1", None), "https://192.168.1.1/proxy/network/integration")
        self.assertEqual(uid.build_base_url("https://h/proxy/network/integration/v1/", None),
                         "https://h/proxy/network/integration")
        self.assertEqual(uid.build_base_url("https://h:8443", "/integration"), "https://h:8443/integration")


# ════════════════════════════════════════════════════════════════════════════
#  End-to-end against the mock API
# ════════════════════════════════════════════════════════════════════════════

class E2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.mock = MockUniFi()
        self.mock.add("A_RECORD", "nas.home.lan", ipv4Address="192.168.1.10", ttlSeconds=300)
        self.mock.add("A_RECORD", "printer.home.lan", ipv4Address="192.168.1.99", ttlSeconds=300)
        self.mock.add("A_RECORD", "plex.home.lan", enabled=False, ipv4Address="192.168.1.20", ttlSeconds=300)
        self.mock.add("A_RECORD", "grafana.home.lan", ipv4Address="10.0.0.5", ttlSeconds=300)
        self.mock.add("MX_RECORD", "home.lan", mailServerDomain="mail.home.lan", priority=10)
        for n in range(230):  # forces pagination (limit 200)
            self.mock.add("A_RECORD", f"filler{n}.bulk.lan", ipv4Address=f"10.9.0.{n % 250}", ttlSeconds=300)
        self.mock.serve()
        self.records = os.path.join(self.tmp, "records.txt")
        with open(self.records, "w") as f:
            f.write("192.168.1.10 nas.home.lan\n192.168.1.11 printer.home.lan\n192.168.1.20 plex.home.lan\n"
                    "grafana.home.lan CNAME nas.home.lan\nnew.home.lan,192.168.1.50\n"
                    "fd00::50 new.home.lan\nalias.example.com -> nas.home.lan\n")

    def tearDown(self):
        self.mock.stop()
        shutil.rmtree(self.tmp)

    def run_tool(self, *args, key=API_KEY, url=None, stdin=None, env_extra=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("UNIFI_") and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        env.update({"XDG_CONFIG_HOME": os.path.join(self.tmp, "cfg"), "NO_COLOR": "1",
                    "UNIFI_URL": url or self.mock.url})
        if key is not None:
            env["UNIFI_API_KEY"] = key
        env.update(env_extra or {})
        p = subprocess.run([sys.executable, SCRIPT, "--non-interactive", "--retries", "1", "--timeout", "3",
                            *args], input=stdin, capture_output=True, text=True, env=env, cwd=self.tmp,
                           timeout=60)
        return p.returncode, p.stdout + p.stderr

    def test_dry_run_changes_nothing(self):
        before = json.dumps(self.mock.store, sort_keys=True)
        code, out = self.run_tool("-i", self.records, "--dry-run", "--on-conflict", "overwrite")
        self.assertEqual(code, 0, out)
        self.assertEqual(before, json.dumps(self.mock.store, sort_keys=True))
        self.assertIn("235 DNS records on UniFi now", out)  # pagination
        self.assertIn("DRY RUN - nothing was changed", out)

    def test_overwrite_then_idempotent(self):
        rep = os.path.join(self.tmp, "r.json")
        code, out = self.run_tool("-i", self.records, "--on-conflict", "overwrite", "--yes",
                                  "--report-json", rep, "--report-csv", os.path.join(self.tmp, "r.csv"))
        self.assertEqual(code, 0, out)
        with open(rep) as fh:
            data = json.load(fh)
        self.assertEqual(data["outcomes"], {"unchanged": 1, "updated": 2, "replaced": 1, "created": 3})
        printer = self.mock.by_domain("printer.home.lan")
        self.assertEqual(printer[0]["ipv4Address"], "192.168.1.11")
        self.assertTrue(self.mock.by_domain("plex.home.lan")[0]["enabled"])
        self.assertEqual([p["type"] for p in self.mock.by_domain("grafana.home.lan")], ["CNAME_RECORD"])
        for section in ("RECORDS PER TOP-LEVEL DOMAIN", "RECORDS PER PARENT DOMAIN", "PER-RECORD DETAIL",
                        "TIMING & API STATISTICS", "Latency min / median / mean"):
            self.assertIn(section, out)
        self.assertNotIn(API_KEY, out)  # key never printed
        with open(rep) as fh:
            self.assertNotIn(API_KEY, fh.read())
        code, out = self.run_tool("-i", self.records, "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("7 unchanged", out)

    def test_default_ttl_is_auto_and_custom_ttl(self):
        code, out = self.run_tool("--yes", stdin="10.3.3.3 autottl.lan\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mock.by_domain("autottl.lan")[0]["ttlSeconds"], 0)
        self.assertIn("auto (UniFi decides; sent as 0)", out)
        code, out = self.run_tool("--yes", "--ttl", "900", stdin="10.3.3.4 fixedttl.lan\n")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mock.by_domain("fixedttl.lan")[0]["ttlSeconds"], 900)

    def test_backup_written_before_changes_and_restores(self):
        before = {p["domain"]: dict(p) for p in self.mock.store.values()}
        code, out = self.run_tool("-i", self.records, "--yes", "--on-conflict", "overwrite",
                                  "--backup-dir", "bk")
        self.assertEqual(code, 0, out)
        files = sorted(os.listdir(os.path.join(self.tmp, "bk")))
        self.assertEqual(len(files), 2)
        jpath = os.path.join(self.tmp, "bk", files[1])
        cpath = os.path.join(self.tmp, "bk", files[0])
        self.assertTrue(jpath.endswith(".json") and cpath.endswith(".csv"))
        with open(jpath) as fh:
            data = json.load(fh)
        self.assertEqual(data["count"], len(before))
        self.assertEqual({p["domain"]: p for p in data["policies"]}["printer.home.lan"]["ipv4Address"],
                         "192.168.1.99")  # the value *before* the overwrite
        self.assertNotIn(API_KEY, json.dumps(data))
        self.assertIn("Backup of the records that were on UniFi before this run", out)
        self.assertIn(cpath.split(os.sep)[-1], out)
        # the CSV backup is re-importable and puts the old values back
        code, out = self.run_tool("-i", cpath, "--yes", "--on-conflict", "overwrite", "--no-backup")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mock.by_domain("printer.home.lan")[0]["ipv4Address"], "192.168.1.99")
        self.assertEqual([p["type"] for p in self.mock.by_domain("grafana.home.lan")], ["A_RECORD"])
        self.assertFalse(self.mock.by_domain("plex.home.lan")[0]["enabled"])
        self.assertIn("record type MX_RECORD isn't imported", out)  # other types listed, not imported

    def test_backup_taken_even_when_writes_fail_and_on_dry_run(self):
        self.mock.fail_domains = {"new.home.lan"}
        code, out = self.run_tool("-i", self.records, "--yes")
        self.assertEqual(code, uid.EXIT_PARTIAL)
        self.assertIn("Backup of the records that were on UniFi before this run", out)
        code, out = self.run_tool("-i", self.records, "--dry-run", "--backup-dir", "dry")
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, "dry"))), 2)
        code, out = self.run_tool("-i", self.records, "--dry-run", "--no-backup", "--backup-dir", "none")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "none")))
        self.assertIn("not taken (--no-backup)", out)

    def test_unwritable_backup_dir_stops_before_changes(self):
        blocker = os.path.join(self.tmp, "file")
        open(blocker, "w").close()
        code, out = self.run_tool("-i", self.records, "--yes", "--backup-dir", os.path.join(blocker, "sub"))
        self.assertEqual(code, uid.EXIT_BACKUP)
        self.assertIn("Nothing has been changed", out)
        self.assertEqual(self.mock.writes, 0)

    def test_skip_is_default_without_terminal(self):
        code, out = self.run_tool("-i", self.records, "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("conflicts will be SKIPPED", out)
        self.assertEqual(self.mock.by_domain("printer.home.lan")[0]["ipv4Address"], "192.168.1.99")

    def test_add_alongside(self):
        code, out = self.run_tool("-i", self.records, "--yes", "--on-conflict", "add")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(p["ipv4Address"] for p in self.mock.by_domain("printer.home.lan")),
                         ["192.168.1.11", "192.168.1.99"])

    # ── DNS records set on client devices ──

    def add_clients(self):
        self.mock.add_client("Hypervisor", "proxmox.home.lan", "10.3.0.11")
        self.mock.add_client("Chat box", "chat.home.lan", "10.3.3.3")
        self.mock.add_client("No DNS record")
        self.mock.add_client("Switched off", "off.home.lan", "10.3.0.12", enabled=False)

    def test_client_records_are_counted(self):
        """2 standalone + 14 on clients: UniFi's own list shows 16, so must we."""
        self.mock.store.clear()
        self.mock.add("A_RECORD", "one.home.lan", ipv4Address="10.1.0.3", ttlSeconds=0)
        self.mock.add("A_RECORD", "two.home.lan", ipv4Address="10.3.0.10", ttlSeconds=0)
        for n in range(14):
            self.mock.add_client(f"client {n}", f"c{n}.home.lan", f"10.2.0.{n + 1}")
        code, out = self.run_tool("--dry-run", stdin="10.9.9.9 new.home.lan\n")
        self.assertEqual(code, 0, out)
        self.assertIn("16 DNS records on UniFi now: 16 A; 14 of them set on clients", out)
        self.assertRegex(out, r"Records set on clients +14 found")

    def test_client_records_are_never_written(self):
        self.add_clients()
        clients_before = json.dumps(self.mock.clients)
        text = ("10.3.0.11 proxmox.home.lan\n"          # same address: nothing to do
                "10.3.3.99 chat.home.lan\n"             # different address
                "10.3.0.99 off.home.lan\n"              # client's record is switched off: free to use
                "fd00::3 chat.home.lan\n")              # another record type doesn't clash
        for mode in ("overwrite", "add", "skip"):
            rep = os.path.join(self.tmp, mode + ".json")
            code, out = self.run_tool("--yes", "--on-conflict", mode, "--report-json", rep, stdin=text)
            self.assertEqual(code, 0, out)
            with open(rep) as fh:
                data = json.load(fh)
            got = {(r["domain"], r["type"]): r for r in data["records"]}
            self.assertEqual(got["proxmox.home.lan", "A"]["outcome"], "unchanged")
            self.assertEqual(got["chat.home.lan", "A"]["outcome"], "skipped")
            self.assertEqual(got["chat.home.lan", "A"]["conflict"], "client_managed")
            self.assertIn("client 'Chat box' (10.3.3.3)", got["chat.home.lan", "A"]["reason"])
            self.assertEqual(data["unifi_before_on_clients"], 2)
            self.assertIn("1 record(s) skipped because the name is set on a client device", out)
        self.assertEqual(self.mock.by_domain("proxmox.home.lan"), [])
        self.assertEqual([p["type"] for p in self.mock.by_domain("chat.home.lan")], ["AAAA_RECORD"])
        self.assertEqual(len(self.mock.by_domain("off.home.lan")), 1)
        self.assertEqual(clients_before, json.dumps(self.mock.clients))
        self.assertFalse([r for r in self.mock.requests if "rest/user" in r[1] and r[0] != "GET"])

    def test_cname_on_a_client_name_is_skipped(self):
        self.add_clients()
        code, out = self.run_tool("--yes", "--on-conflict", "overwrite", stdin="chat.home.lan CNAME nas.home.lan\n")
        self.assertEqual(code, 0, out)
        self.assertIn("1 skipped", out)
        self.assertNotIn("UniFi already has every imported record", out)
        self.assertEqual(self.mock.writes, 0)

    def test_client_records_in_backup_json_only(self):
        self.add_clients()
        code, out = self.run_tool("--dry-run", "--backup-dir", "bk", stdin="10.9.9.9 new.home.lan\n")
        self.assertEqual(code, 0, out)
        for name in os.listdir(os.path.join(self.tmp, "bk")):
            with open(os.path.join(self.tmp, "bk", name)) as fh:
                text = fh.read()
            if name.endswith(".csv"):  # re-importing it must not duplicate client records
                self.assertNotIn("chat.home.lan", text)
            else:
                data = json.loads(text)
                self.assertEqual(data["count"], len(data["policies"]))
                self.assertEqual([c["domain"] for c in data["client_records"]],
                                 ["proxmox.home.lan", "chat.home.lan"])

    def test_unreadable_client_list_warns_and_carries_on(self):
        self.add_clients()
        rep = os.path.join(self.tmp, "r.json")
        for status in (401, 403, 404, 500):
            self.mock.clients_status = status
            code, out = self.run_tool("--yes", "--report-json", rep, stdin=f"10.9.9.9 new{status}.home.lan\n")
            self.assertEqual(code, 0, out)
            self.assertIn("names already used by a client aren't detected", out)
            self.assertRegex(out, r"Records set on clients +NOT CHECKED")
            self.assertTrue(self.mock.by_domain(f"new{status}.home.lan"))
            with open(rep) as fh:
                self.assertIsNone(json.load(fh)["unifi_before_on_clients"])

    def test_client_record_address(self):
        def value(**c):
            e = uid.client_to_existing(dict({"local_dns_record": "X.lan", "local_dns_record_enabled": True}, **c))
            return e.domain, e.rtype, e.value, e.client
        self.assertEqual(value(name="n", use_fixedip=True, fixed_ip="10.0.0.1", last_ip="10.0.0.2"),
                         ("x.lan", "A", "10.0.0.1", "n"))
        self.assertEqual(value(hostname="h", use_fixedip=False, fixed_ip="10.0.0.1", last_ip="10.0.0.2"),
                         ("x.lan", "A", "10.0.0.2", "h"))
        self.assertEqual(value(mac="02:00"), ("x.lan", "A", "", "02:00"))
        self.assertIsNone(uid.client_to_existing({"name": "no record"}))

    def test_client_api_address(self):
        for base, want in (("https://h/proxy/network/integration", "https://h/proxy/network"),
                           ("https://h:8443/integration", "https://h:8443")):
            c, seen = uid.UniFiClient(base, "k"), {}
            c.request = lambda m, p, **kw: (seen.update(path=p, **kw), ({"data": []}, 0.0))[1]
            self.assertEqual(c.clients("a b"), [])
            self.assertEqual((seen["base"], seen["path"]), (want, "/api/s/a%20b/rest/user"))
        with self.assertRaises(uid.ApiError):
            uid.UniFiClient("https://h/custom", "k").clients("default")

    def test_refuses_to_write_without_confirmation(self):
        code, out = self.run_tool("-i", self.records)
        self.assertEqual(code, 0, out)
        self.assertIn("Add --yes", out)
        self.assertEqual(self.mock.writes, 0)

    def test_stdin_and_pihole_flag(self):
        code, out = self.run_tool("--yes", stdin="10.1.1.1 piped.lan\n")
        self.assertEqual(code, 0, out)
        self.assertTrue(self.mock.by_domain("piped.lan"))
        bk = os.path.join(self.tmp, "b.zip")
        with zipfile.ZipFile(bk, "w") as z:
            z.writestr("etc/pihole/pihole.toml", '[dns]\nhosts = ["10.2.2.2 fromph.lan"]\n')
        code, out = self.run_tool("--pihole", bk, "--yes")
        self.assertEqual(code, 0, out)
        self.assertTrue(self.mock.by_domain("fromph.lan"))

    def test_archive_passed_to_input_gets_hint(self):
        bk = os.path.join(self.tmp, "b.zip")
        with zipfile.ZipFile(bk, "w") as z:
            z.writestr("x", "y")
        code, out = self.run_tool("-i", bk)
        self.assertEqual(code, uid.EXIT_INPUT)
        self.assertIn("--pihole", out)

    def test_no_records(self):
        code, out = self.run_tool(stdin="# nothing here\n")
        self.assertEqual(code, uid.EXIT_NO_RECORDS)
        self.assertIn("--template", out)

    def test_missing_input_file(self):
        code, out = self.run_tool("-i", "nope.csv")
        self.assertEqual(code, uid.EXIT_INPUT)
        self.assertIn("input file not found", out)

    def test_missing_credentials(self):
        code, out = self.run_tool("-i", self.records, key=None)
        self.assertEqual(code, uid.EXIT_CONFIG)
        self.assertIn("missing API key", out)

    def test_bad_key(self):
        code, out = self.run_tool("-i", self.records, key="wrong")
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("HTTP 401", out)
        self.assertIn("Settings › Control Plane › Integrations", out)
        self.assertIn("environment variable UNIFI_API_KEY", out)

    def test_site_not_found_lists_sites(self):
        code, out = self.run_tool("-i", self.records, "--site", "nope")
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("site 'nope' not found", out)
        self.assertIn("Default", out)

    def test_old_network_without_dns_api(self):
        self.mock.no_dns = True
        code, out = self.run_tool("-i", self.records)
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("doesn't offer DNS policies", out)

    def test_wrong_path_html(self):
        self.mock.html = True
        code, out = self.run_tool("-i", self.records)
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("expected JSON", out)
        self.assertIn("text/html", out)

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        code, out = self.run_tool("-i", self.records, url=f"http://127.0.0.1:{port}")
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("connection refused", out)

    def test_unresolvable_host(self):
        code, out = self.run_tool("-i", self.records, url="https://no-such-host.invalid")
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("couldn't resolve host name", out)

    def test_timeout(self):
        self.mock.slow = 2
        code, out = self.run_tool("-i", self.records, "--timeout", "0.5", "--retries", "0")
        self.assertEqual(code, uid.EXIT_API)
        self.assertIn("no answer from", out)

    def test_retry_on_503(self):
        self.mock.flaky = 1
        code, out = self.run_tool("-i", self.records, "--dry-run")
        self.assertEqual(code, 0, out)

    def test_write_failure_is_partial(self):
        self.mock.fail_domains = {"new.home.lan"}
        code, out = self.run_tool("-i", self.records, "--yes")
        self.assertEqual(code, uid.EXIT_PARTIAL)
        self.assertIn("HTTP 400: 'domain' is invalid", out)
        self.assertTrue(self.mock.by_domain("alias.example.com"))  # others still written

    def test_aborts_after_repeated_connection_failures(self):
        self.mock.drop_writes_after = 0
        code, out = self.run_tool("-i", self.records, "--yes", "--retries", "0")
        self.assertEqual(code, uid.EXIT_PARTIAL)
        self.assertIn("failures in a row", out)
        self.assertIn("not attempted", out)

    def test_ctrl_c_during_writes_still_reports(self):
        import signal
        import time
        self.mock.slow = 0.3
        many = os.path.join(self.tmp, "many.txt")
        with open(many, "w") as f:
            f.write("\n".join(f"10.7.0.{i} host{i}.lan" for i in range(1, 15)))
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("UNIFI_") and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
        env.update(UNIFI_URL=self.mock.url, UNIFI_API_KEY=API_KEY, NO_COLOR="1",
                   XDG_CONFIG_HOME=os.path.join(self.tmp, "cfg"))
        p = subprocess.Popen([sys.executable, SCRIPT, "-i", many, "--yes", "--non-interactive"], env=env,
                             cwd=self.tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(2.2)
        p.send_signal(signal.SIGINT)
        out, _ = p.communicate(timeout=30)
        self.assertEqual(p.returncode, uid.EXIT_ABORT, out)
        self.assertIn("may also have been saved", out)
        self.assertIn("unifi-dns-backup_", out)
        self.assertIn("not attempted", out)
        self.assertIn("PER-RECORD DETAIL", out)

    def test_https_self_signed(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl not installed")
        cert, key = os.path.join(self.tmp, "c.pem"), os.path.join(self.tmp, "k.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=unifi.local", "-keyout", key, "-out", cert],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        tls = MockUniFi().serve(ssl_context=ctx)
        try:
            code, out = self.run_tool("-i", self.records, "--dry-run", url=tls.url)
            self.assertEqual(code, uid.EXIT_API)
            self.assertIn("TLS certificate check failed", out)
            self.assertIn("--insecure", out)
            code, out = self.run_tool("-i", self.records, "--dry-run", "--insecure", url=tls.url)
            self.assertEqual(code, 0, out)
            code, out = self.run_tool("-i", self.records, "--dry-run", "--ca-file", cert, url=tls.url)
            self.assertEqual(code, 0, out)
            code, out = self.run_tool("-i", self.records, "--dry-run", url=f"https://127.0.0.1:{self.mock.port}")
            self.assertEqual(code, uid.EXIT_API)
            self.assertIn("doesn't seem to speak HTTPS", out)
        finally:
            tls.stop()

    def test_cli_validation(self):
        for args, needle in ((["--ttl", "-1"], "--ttl"), (["--ttl", "soon"], "must be 'auto'"), (["--types", "MX"], "unsupported --types"),
                             (["--include", "("], "regular expression")):
            code, out = self.run_tool(*args)
            self.assertEqual(code, 2)
            self.assertIn(needle, out)

    def test_template(self):
        code, out = self.run_tool("--template")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("type,domain,value,ttl,enabled"))


if __name__ == "__main__":
    unittest.main()
