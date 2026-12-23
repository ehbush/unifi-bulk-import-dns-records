#!/usr/bin/env python3
"""
unifi_bulk_import_dns.py - Bulk-import local DNS records (A / AAAA / CNAME) into UniFi Network.

Records can come from:
  * a pasted list (default when run in a terminal with no input given),
  * a CSV or plain-text file          (--input FILE, or "-" / a pipe for stdin),
  * a Pi-hole Teleporter backup       (--pihole BACKUP; v6 .zip or v5 .tar.gz).

The script reads the DNS records already on the UniFi site, works out what is
new, identical or different, asks you what to do about differences, shows the
plan, writes it through the official UniFi Network Integration API, and ends
with a detailed report. Records set on client devices ("Local DNS Record") are
read too, to spot names already in use, but are never changed.

Credentials are looked up in this order (first match wins):
  1. command-line flags        --url, --site, --api-key-file (--api-key works but is discouraged)
  2. environment variables     UNIFI_URL, UNIFI_API_KEY, UNIFI_SITE, UNIFI_INSECURE, UNIFI_CA_FILE
  3. config file               --config FILE, else ./.env, else
                               ~/.config/unifi-bulk-import-dns-records/config.env
  4. interactive prompt        (API key typed hidden; offered to be saved afterwards)

Run "--setup" once to create the config file, "--help" for all options.
Requires only the Python 3.8+ standard library.

Project: https://github.com/ehbush/unifi-bulk-import-dns-records  (MIT License)
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import errno
import getpass
import http.client
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import statistics
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

__version__ = "1.2.0"
APP = "unifi-bulk-import-dns-records"
PROJECT_URL = "https://github.com/ehbush/unifi-bulk-import-dns-records"

RECORD_TYPES = ("A", "AAAA", "CNAME")
UNIFI_TYPE = {"A": "A_RECORD", "AAAA": "AAAA_RECORD", "CNAME": "CNAME_RECORD"}
UNIFI_TYPE_REV = {v: k for k, v in UNIFI_TYPE.items()}
VALUE_FIELD = {"A": "ipv4Address", "AAAA": "ipv6Address", "CNAME": "targetDomain"}
TYPE_WORDS = {"A": "A", "AAAA": "AAAA", "CNAME": "CNAME", "A_RECORD": "A",
              "AAAA_RECORD": "AAAA", "CNAME_RECORD": "CNAME"}
OTHER_TYPES = {"MX", "TXT", "SRV", "NS", "PTR", "SOA", "CAA", "MX_RECORD", "TXT_RECORD",
               "SRV_RECORD", "FORWARD_DOMAIN"}
MAX_DOMAIN_LEN = 127          # UniFi schema limit
MAX_TTL = 604800              # UniFi schema limit
TTL_AUTO = 0                  # UniFi shows ttlSeconds=0 as "Auto" (its UI default)
MAX_MEMBER_BYTES = 50 * 1024 * 1024
MAX_CONSECUTIVE_NET_FAILURES = 3
HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)(?!-)[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
                         r"(?:\.(?!-)[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)*$")

# Exit codes
EXIT_OK, EXIT_NO_RECORDS, EXIT_INPUT, EXIT_API, EXIT_PARTIAL, EXIT_CONFIG, EXIT_BACKUP, EXIT_ABORT = \
    0, 1, 2, 3, 4, 5, 6, 130
DEFAULT_BACKUP_DIR = "unifi-dns-backups"
CLIENTS_NOT_CHECKED = ("DNS records set on client devices couldn't be read, so names already used by a "
                       "client aren't detected. Compare with the DNS list in UniFi before importing.")

CONFIG_KEYS = ("UNIFI_URL", "UNIFI_API_KEY", "UNIFI_SITE", "UNIFI_INSECURE", "UNIFI_CA_FILE", "UNIFI_BASE_PATH")

EXAMPLE_CSV = """\
type,domain,value,ttl,enabled
A,nas.home.lan,192.168.1.10,300,true
A,printer.home.lan,192.168.1.11,auto,
AAAA,nas.home.lan,fd00::10,,
CNAME,media.home.lan,nas.home.lan,3600,
,router.home.lan,192.168.1.1,,
"""


# ════════════════════════════════════════════════════════════════════════════
#  Console helpers
# ════════════════════════════════════════════════════════════════════════════

class C:
    """ANSI colours; disabled when stdout isn't a terminal, NO_COLOR is set, or --no-color."""
    on = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

    @classmethod
    def w(cls, code: str, s: str) -> str:
        return f"\033[{code}m{s}\033[0m" if cls.on else s

    bold = classmethod(lambda c, s: c.w("1", s))
    dim = classmethod(lambda c, s: c.w("2", s))
    red = classmethod(lambda c, s: c.w("31", s))
    green = classmethod(lambda c, s: c.w("32", s))
    yellow = classmethod(lambda c, s: c.w("33", s))
    blue = classmethod(lambda c, s: c.w("34", s))
    magenta = classmethod(lambda c, s: c.w("35", s))
    cyan = classmethod(lambda c, s: c.w("36", s))


ANSI_RE = re.compile(r"\033\[[0-9;]*m")
VERBOSE = False
NON_INTERACTIVE = False
WRITES_DONE = 0  # successful writes so far, for an accurate message if the run is interrupted
BACKUP_FILES: List[str] = []  # backup of the site's records taken this run, shown even if the run fails


def vis_len(s: str) -> int:
    return len(ANSI_RE.sub("", s))


def log(msg: str = "") -> None:
    print(msg, flush=True)


def debug(msg: str) -> None:
    if VERBOSE:
        print(C.dim(f"  [debug] {msg}"), flush=True)


def warn(msg: str) -> None:
    print(C.yellow(f"  ! {msg}"), flush=True)


def err(msg: str, hint: str = "") -> None:
    print(C.red(f"  ✗ {msg}"), file=sys.stderr, flush=True)
    if hint:
        for line in hint.splitlines():
            print(C.yellow(f"    → {line}"), file=sys.stderr, flush=True)


def heading(title: str) -> None:
    log()
    log(C.bold(C.cyan(f"━━ {title} " + "━" * max(3, 74 - len(title)))))


def table(headers: List[str], rows: List[List], align: Optional[str] = None, indent: int = 2) -> None:
    """Print an aligned table. align: one 'l' or 'r' per column."""
    if not rows:
        log(" " * indent + C.dim("(none)"))
        return
    srows = [[str(c) for c in r] for r in rows]
    widths = [vis_len(h) for h in headers]
    for r in srows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], vis_len(c))
    align = align or "l" * len(headers)

    def fmt(cells: List[str], bold: bool = False) -> str:
        out = []
        for i, c in enumerate(cells):
            pad = widths[i] - vis_len(c)
            out.append((" " * pad + c) if align[i] == "r" else (c + " " * pad))
        line = (" " * indent + "  ".join(out)).rstrip()
        return C.bold(line) if bold else line

    log(fmt(headers, bold=True))
    log(" " * indent + "  ".join("─" * w for w in widths))
    for r in srows:
        log(fmt(r))


def fmt_dur(seconds: float) -> str:
    if seconds < 1:
        return f"{seconds * 1000:.1f} ms"
    if seconds < 60:
        return f"{seconds:.2f} s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{int(m)}m {s:.1f}s"
    h, m = divmod(m, 60)
    return f"{int(h)}h {int(m)}m {s:.0f}s"


def fmt_ttl(ttl: Optional[int]) -> str:
    """How a TTL is shown: UniFi's 'Auto' is ttlSeconds=0."""
    if ttl is None:
        return "-"
    return "auto" if ttl == TTL_AUTO else str(ttl)


def parse_ttl_arg(value: str) -> int:
    v = value.strip().lower()
    if v == "auto":
        return TTL_AUTO
    if not v.isdigit() or not 0 <= int(v) <= MAX_TTL:
        raise argparse.ArgumentTypeError(f"must be 'auto' or a number of seconds from 1 to {MAX_TTL}")
    return int(v)


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


# ── Terminal input that still works when stdin is a pipe ───────────────────

_TTY = None


def can_prompt() -> bool:
    if NON_INTERACTIVE:
        return False
    if sys.stdin.isatty():
        return True
    try:
        open("/dev/tty").close()
        return True
    except OSError:
        return False


def tty_input(prompt: str) -> str:
    """input() that falls back to /dev/tty when stdin is being used for piped records."""
    global _TTY
    if NON_INTERACTIVE:
        raise EOFError("non-interactive mode")
    if sys.stdin.isatty():
        return input(prompt)
    if _TTY is None:
        try:  # separate handles: a tty opened "r+" isn't seekable and fails on write
            _TTY = (open("/dev/tty", "r", encoding="utf-8"), open("/dev/tty", "w", encoding="utf-8"))
        except OSError:
            raise EOFError("no terminal available for prompts")
    _TTY[1].write(prompt)
    _TTY[1].flush()
    line = _TTY[0].readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        ans = tty_input(C.bold(prompt + suffix)).strip().lower()
    except EOFError:
        return default
    if not ans:
        return default
    return ans in ("y", "yes")


# ════════════════════════════════════════════════════════════════════════════
#  Data model
# ════════════════════════════════════════════════════════════════════════════

@dataclass
class Record:
    rtype: str                 # A | AAAA | CNAME
    domain: str                # normalised: lower-case, no trailing dot
    value: str                 # IP (normalised) or target hostname
    ttl: Optional[int] = None  # explicit TTL from the input (0 = auto), else None (-> --ttl)
    enabled: bool = True
    source: str = ""           # where it came from (file:line)

    @property
    def key(self) -> Tuple[str, str, str]:
        return (self.domain, self.rtype, self.value)


@dataclass
class Existing:
    id: str
    rtype: str                 # A | AAAA | CNAME | or raw UniFi type (MX_RECORD, ...)
    domain: str
    value: str
    ttl: Optional[int]
    enabled: bool
    raw: dict
    client: str = ""           # set if this is a client device's "Local DNS Record" (read-only here)

    def describe(self) -> str:
        en = "" if self.enabled else C.yellow(" [DISABLED]")
        ttl = f" ttl={fmt_ttl(self.ttl)}" if self.ttl is not None else ""
        return f"{self.rtype:<6} {self.domain} → {self.value}{ttl}{en}"


@dataclass
class Op:
    """A planned operation for one input record."""
    record: Record
    action: str                        # create | update | replace | unchanged | skip
    reason: str = ""
    target: Optional[Existing] = None  # existing policy to PUT (update)
    delete: List[Existing] = field(default_factory=list)  # policies to DELETE first (replace)
    conflict: str = ""                 # '', value_diff, attr_diff, type_clash, client_managed
    outcome: str = ""                  # created/updated/replaced/unchanged/skipped/failed/aborted/dry-run
    started_at: str = ""
    finished_at: str = ""
    api_ms: float = 0.0
    api_calls: int = 0
    new_id: str = ""
    error: str = ""


@dataclass
class ParseResult:
    fmt: str = "unknown"
    origin: str = ""
    files: List[str] = field(default_factory=list)
    records: List[Record] = field(default_factory=list)
    invalid: List[Tuple[str, str]] = field(default_factory=list)       # (source, reason)
    unsupported: List[Tuple[str, str]] = field(default_factory=list)   # (source, line)
    duplicates: int = 0
    lines_read: int = 0


class InputError(Exception):
    """Problem reading the input (file missing, unreadable archive...)."""


# ════════════════════════════════════════════════════════════════════════════
#  Record parsing (shared by every input type)
# ════════════════════════════════════════════════════════════════════════════

def norm_domain(d: str) -> str:
    return d.strip().strip("\"'").rstrip(".").lower()


def valid_domain(d: str) -> Optional[str]:
    """Return an error string, or None if the hostname is acceptable to UniFi."""
    if not d:
        return "empty hostname"
    if len(d) > MAX_DOMAIN_LEN:
        return f"hostname longer than {MAX_DOMAIN_LEN} characters (UniFi limit)"
    if "*" in d:
        return "wildcard hostnames aren't supported by UniFi DNS records"
    if not HOSTNAME_RE.match(d):
        return "not a valid hostname"
    return None


def as_ip(token: str) -> Optional[ipaddress._BaseAddress]:
    try:
        return ipaddress.ip_address(token.strip().strip("[]\"'").split("%")[0])
    except ValueError:
        return None


TOKEN_SPLIT = re.compile(r"\s*(?:->|=>|→|,|;|\t|\|)\s*|\s+")


def tokenize(line: str) -> List[str]:
    return [t.strip("\"'") for t in TOKEN_SPLIT.split(line.strip()) if t and t.strip("\"'")]


def records_from_tokens(toks: List[str], src: str, res: ParseResult, enabled: bool = True) -> None:
    """
    Turn one line's tokens into records. Order-tolerant:
      IP host [host...]            host IP           host,IP[,ttl]
      A host IP [ttl]              host A IP          host 300 IN A IP
      alias CNAME target           CNAME alias target  alias target   (two names, no IP => CNAME)
    """
    rtype: Optional[str] = None
    ttl: Optional[int] = None
    ips, names = [], []
    raw = " ".join(toks)
    for t in toks:
        u = t.upper()
        if u == "IN":
            continue
        if u in TYPE_WORDS:
            if rtype and rtype != TYPE_WORDS[u]:
                res.invalid.append((src, f"more than one record type in {raw!r}"))
                return
            rtype = TYPE_WORDS[u]
            continue
        if u in OTHER_TYPES:
            res.unsupported.append((src, f"{raw}  (record type {u} isn't imported)"))
            return
        if u in ("DISABLED", "OFF", "FALSE"):
            enabled = False
            continue
        if u in ("ENABLED", "ON", "TRUE"):
            continue
        if t.isdigit():
            if ttl is not None:
                res.invalid.append((src, f"more than one TTL in {raw!r}"))
                return
            ttl = int(t)
            continue
        ip = as_ip(t)
        if ip is not None:
            ips.append(ip)
        elif re.fullmatch(r"\d+(\.\d+){1,4}", t) or (":" in t and re.fullmatch(r"[0-9a-fA-F:.%]+", t)):
            res.invalid.append((src, f"{t!r} looks like an IP address but isn't a valid one"))
            return
        else:
            names.append(t)

    if ttl is not None and ttl > MAX_TTL:
        res.invalid.append((src, f"TTL {ttl} is above UniFi's maximum of {MAX_TTL} seconds"))
        return

    def add(rt: str, name: str, value: str) -> None:
        d = norm_domain(name)
        e = valid_domain(d)
        if e:
            res.invalid.append((src, f"{name}: {e}"))
            return
        if rt == "CNAME":
            v = norm_domain(value)
            ve = valid_domain(v)
            if ve:
                res.invalid.append((src, f"CNAME target {value}: {ve}"))
                return
            if v == d:
                res.invalid.append((src, f"{name}: a CNAME can't point to itself"))
                return
            value = v
        res.records.append(Record(rt, d, value, ttl, enabled, src))

    if ips:
        if rtype == "CNAME":
            res.invalid.append((src, f"a CNAME must point to a hostname, not an IP address: {raw!r}"))
            return
        if not names:
            res.invalid.append((src, f"no hostname found in {raw!r}"))
            return
        for ip in ips:
            rt = "A" if ip.version == 4 else "AAAA"
            if rtype and rtype != rt:
                res.invalid.append((src, f"{ip} is an IPv{ip.version} address but the type says {rtype}"))
                continue
            for n in names:
                add(rt, n, str(ip))
        return
    if rtype in ("A", "AAAA"):
        res.invalid.append((src, f"{rtype} record without a valid IP address: {raw!r}"))
        return
    implicit_ok = len(names) == 2 and any("." in n for n in names)
    if len(names) < 2 or (rtype is None and not implicit_ok):
        res.invalid.append((src, f"couldn't understand {raw!r} - expected 'hostname IP' or 'alias CNAME target'"))
        return
    target = names[-1]
    for alias in names[:-1]:
        add("CNAME", alias, target)


HEADER_ALIASES = {
    "type": {"type", "record_type", "rtype", "kind", "record"},
    "domain": {"domain", "name", "host", "hostname", "fqdn", "alias", "record_name"},
    "value": {"value", "ip", "ip_address", "ipaddress", "address", "ipv4", "ipv6", "ipv4address",
              "ipv6address", "target", "targetdomain", "target_domain", "content", "data", "answer",
              "points_to", "destination"},
    "ttl": {"ttl", "ttl_seconds", "ttlseconds"},
    "enabled": {"enabled", "active", "status", "state"},
}
IGNORED_COLUMNS = {"comment", "comments", "note", "notes", "description", "id"}


def _norm_header(h: str) -> str:
    return re.sub(r"[\s\-]+", "_", h.strip().strip("﻿").strip("\"'").lower())


def _detect_header(row: List[str]) -> Optional[Dict[str, int]]:
    cols = [_norm_header(c) for c in row]
    mapping: Dict[str, int] = {}
    for i, c in enumerate(cols):
        for key, names in HEADER_ALIASES.items():
            if c in names and key not in mapping:
                mapping[key] = i
    if "domain" in mapping and "value" in mapping:
        return mapping
    return None


def parse_records_text(text: str, origin: str, res: ParseResult) -> None:
    """Parse CSV (with or without a header row) or a free-form list of records."""
    lines: List[Tuple[int, str]] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip().lstrip("﻿")
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        line = re.sub(r"\s+#.*$", "", line)
        lines.append((n, line))
    if not lines:
        return
    sample = "\n".join(l for _, l in lines[:50])
    delim = next((d for d in (",", ";", "\t") if d in sample), None)

    header: Optional[Dict[str, int]] = None
    if delim:
        first = next(csv.reader([lines[0][1]], delimiter=delim))
        header = _detect_header(first)
        if header:
            extra = [c for i, c in enumerate(first) if i not in header.values()
                     and _norm_header(c) not in IGNORED_COLUMNS and c.strip()]
            if extra:
                warn(f"{origin}: ignoring unknown column(s): {', '.join(extra)}")
            lines = lines[1:]
            res.fmt = "CSV with header"
        else:
            res.fmt = "list (no header row)"
    else:
        res.fmt = "plain list"

    for n, line in lines:
        src = f"{origin}:{n}"
        res.lines_read += 1
        if header and delim:
            row = next(csv.reader([line], delimiter=delim))
            cell = lambda k: row[header[k]].strip() if k in header and header[k] < len(row) else ""
            domain, value = cell("domain"), cell("value")
            if not domain or not value:
                res.invalid.append((src, f"missing {'domain' if not domain else 'value'} column: {line!r}"))
                continue
            enabled = True
            en = cell("enabled").lower()
            if en in ("false", "no", "0", "disabled", "off", "n"):
                enabled = False
            elif en not in ("", "true", "yes", "1", "enabled", "on", "y"):
                res.invalid.append((src, f"enabled column must be true/false, got {cell('enabled')!r}"))
                continue
            ttl = cell("ttl")
            if ttl.lower() == "auto":
                ttl = str(TTL_AUTO)
            if ttl and not ttl.isdigit():
                res.invalid.append((src, f"TTL must be 'auto' or a whole number of seconds, got {ttl!r}"))
                continue
            rtype = cell("type").upper()
            if rtype and rtype not in TYPE_WORDS and rtype not in OTHER_TYPES:
                res.invalid.append((src, f"unknown record type {cell('type')!r} (use A, AAAA or CNAME)"))
                continue
            toks = [t for t in (rtype, domain, value, ttl) if t]
            # with a header the column order is authoritative: domain first, value last
            records_from_tokens(toks, src, res, enabled)
        else:
            if delim:
                row = next(csv.reader([line], delimiter=delim))
                toks = [t for c in row for t in tokenize(c)]
            else:
                toks = tokenize(line)
            records_from_tokens(toks, src, res)


def read_paste() -> str:
    log(C.bold("  Paste your DNS records below, one per line. Any of these formats work:"))
    examples = [
        ("192.168.1.10 nas.home.lan nas", "hosts-file style - several names allowed"),
        ("nas.home.lan,192.168.1.10,300", "CSV: name,value[,ttl]"),
        ("A,nas.home.lan,192.168.1.10", "explicit type"),
        ("media.home.lan CNAME nas.home.lan", "CNAME (alias → target)"),
        ("type,domain,value,ttl,enabled", "a CSV header row is understood too"),
    ]
    for ex, why in examples:
        log(f"    {C.cyan(ex):<48} {C.dim(why)}")
    log(C.dim("  Finish with two empty lines, a line containing only '.', or Ctrl-D "
              "(Ctrl-Z then Enter on Windows)."))
    log()
    out, blanks = [], 0
    while True:
        try:
            line = tty_input("")
        except EOFError:
            break
        except KeyboardInterrupt:
            raise
        if line.strip() == ".":
            break
        if not line.strip():
            blanks += 1
            if blanks >= 2 and out:
                break
            continue
        blanks = 0
        out.append(line)
    return "\n".join(out)


# ════════════════════════════════════════════════════════════════════════════
#  Pi-hole backup parsing (--pihole)
# ════════════════════════════════════════════════════════════════════════════

def load_pihole_sources(path: str) -> Tuple[str, Dict[str, str]]:
    """Return (format, {member: text}). Archives are read in memory, never extracted."""
    wanted = lambda name: (os.path.basename(name) in ("custom.list", "pihole.toml")
                           or name.endswith(".conf"))
    out: Dict[str, str] = OrderedDict()
    decode = lambda b: b.decode("utf-8", errors="replace")
    if not os.path.exists(path):
        raise InputError(f"Pi-hole backup not found: {path}")
    try:
        if os.path.isdir(path):
            for root, _dirs, files in os.walk(path):
                for f in sorted(files):
                    full = os.path.join(root, f)
                    rel = os.path.relpath(full, path)
                    if wanted(rel) and os.path.getsize(full) <= MAX_MEMBER_BYTES:
                        with open(full, "rb") as fh:
                            out[rel] = decode(fh.read())
            fmt = "Pi-hole backup directory"
        elif zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    if not info.is_dir() and wanted(info.filename) and info.file_size <= MAX_MEMBER_BYTES:
                        out[info.filename] = decode(z.read(info))
            fmt = "Pi-hole v6 Teleporter (.zip)"
        elif tarfile.is_tarfile(path):
            with tarfile.open(path, "r:*") as t:
                for m in t.getmembers():
                    if m.isfile() and wanted(m.name) and m.size <= MAX_MEMBER_BYTES:
                        fh = t.extractfile(m)
                        if fh:
                            out[m.name] = decode(fh.read())
            fmt = "Pi-hole v5 Teleporter (.tar.gz)"
        else:
            with open(path, "rb") as fh:
                data = fh.read()
            if path.endswith((".zip", ".tar.gz", ".tgz", ".tar")):
                raise InputError(f"{path} looks like an archive but couldn't be opened - "
                                 f"is the download complete / the file corrupted?")
            out[os.path.basename(path)] = decode(data)
            fmt = "Pi-hole file"
    except PermissionError:
        raise InputError(f"permission denied reading {path}")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as e:
        raise InputError(f"couldn't read Pi-hole backup {path}: {e}")
    if not out:
        raise InputError(f"{path} doesn't contain custom.list, pihole.toml or any dnsmasq .conf file - "
                         f"is this a Pi-hole Teleporter backup?")
    return fmt, out


def _toml_dns_arrays(text: str) -> Tuple[List[str], List[str]]:
    """dns.hosts and dns.cnameRecords from pihole.toml (tomllib on 3.11+, regex fallback)."""
    try:
        import tomllib  # Python 3.11+
        dns = tomllib.loads(text).get("dns", {}) or {}
        return list(dns.get("hosts", []) or []), list(dns.get("cnameRecords", []) or [])
    except ImportError:
        pass
    except Exception as e:
        debug(f"tomllib failed ({e}); using fallback parser")
    m = re.search(r"^\[dns\]\s*$(.*?)(?=^\[[^\]]+\]\s*$|\Z)", text, re.M | re.S)
    section = m.group(1) if m else ""

    def arr(name: str) -> List[str]:
        am = re.search(rf"^\s*{name}\s*=\s*\[(.*?)\]", section, re.M | re.S)
        if not am:
            return []
        body = re.sub(r"#[^\n]*", "", am.group(1))
        return [a or b for a, b in re.findall(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'', body)]
    return arr("hosts"), arr("cnameRecords")


def _pihole_cname(spec: str, src: str, res: ParseResult) -> None:
    """dnsmasq 'alias[,alias...],target[,ttl]'"""
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    toks = ["CNAME"]
    if len(parts) >= 3 and parts[-1].isdigit():
        toks.append(parts.pop())
    records_from_tokens(toks + parts, src, res)


def parse_pihole(path: str) -> ParseResult:
    res = ParseResult(origin=path)
    res.fmt, files = load_pihole_sources(path)
    for name, text in files.items():
        base = os.path.basename(name)
        before = len(res.records)
        if base == "pihole.toml":
            hosts, cnames = _toml_dns_arrays(text)
            for i, h in enumerate(hosts):
                res.lines_read += 1
                records_from_tokens(h.split(), f"{name}:dns.hosts[{i}]", res)
            for i, c in enumerate(cnames):
                res.lines_read += 1
                _pihole_cname(c, f"{name}:dns.cnameRecords[{i}]", res)
        else:
            is_conf = base.endswith(".conf")
            for ln, raw in enumerate(text.splitlines(), 1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                src = f"{name}:{ln}"
                if not is_conf:  # custom.list: "IP host [host...]"
                    res.lines_read += 1
                    records_from_tokens(line.split("#")[0].split(), src, res)
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key == "cname":
                    res.lines_read += 1
                    _pihole_cname(val, src, res)
                elif key == "host-record":
                    res.lines_read += 1
                    toks = [t.strip() for t in val.split(",") if t.strip()]
                    records_from_tokens([t for t in toks if not t.isdigit()], src, res)
                elif key in ("address", "server", "local"):
                    res.lines_read += 1
                    res.unsupported.append((src, f"{line}  (wildcard/forwarding rule)"))
        if len(res.records) > before or base in ("custom.list", "pihole.toml"):
            res.files.append(f"{name}  ({len(res.records) - before} records)")
    return res


# ════════════════════════════════════════════════════════════════════════════
#  Input loading + in-input sanity checks
# ════════════════════════════════════════════════════════════════════════════

def finalize_records(res: ParseResult) -> None:
    """De-duplicate, and reject combinations DNS doesn't allow within the input itself."""
    seen, uniq = set(), []
    for r in res.records:
        if r.key in seen:
            res.duplicates += 1
            debug(f"duplicate ignored: {r.rtype} {r.domain} -> {r.value} ({r.source})")
            continue
        seen.add(r.key)
        uniq.append(r)
    kept: List[Record] = []
    first_cname: Dict[str, Record] = {}
    other_types: Dict[str, Record] = {}
    for r in uniq:
        if r.rtype == "CNAME":
            if r.domain in first_cname:
                f = first_cname[r.domain]
                res.invalid.append((r.source, f"{r.domain}: second CNAME target {r.value} "
                                              f"(already → {f.value} at {f.source}); a name can have only one CNAME"))
                continue
            if r.domain in other_types:
                o = other_types[r.domain]
                res.invalid.append((r.source, f"{r.domain}: CNAME conflicts with the {o.rtype} record at {o.source}"))
                continue
            first_cname[r.domain] = r
        else:
            if r.domain in first_cname:
                f = first_cname[r.domain]
                res.invalid.append((r.source, f"{r.domain}: {r.rtype} conflicts with the CNAME at {f.source}"))
                continue
            other_types.setdefault(r.domain, r)
        kept.append(r)
    res.records = kept


def load_input(args) -> ParseResult:
    if args.pihole:
        res = parse_pihole(args.pihole)
    else:
        res = ParseResult()
        if args.input and args.input != "-":
            if not os.path.exists(args.input):
                raise InputError(f"input file not found: {args.input}")
            if os.path.isdir(args.input):
                raise InputError(f"{args.input} is a directory - pass a CSV or text file "
                                 f"(use --pihole for a Pi-hole backup folder)")
            try:
                with open(args.input, "rb") as fh:
                    data = fh.read()
            except PermissionError:
                raise InputError(f"permission denied reading {args.input}")
            except OSError as e:
                raise InputError(f"couldn't read {args.input}: {e}")
            if data[:2] == b"PK" or data[:3] == b"\x1f\x8b\x08":
                raise InputError(f"{args.input} is an archive. For a Pi-hole Teleporter backup use "
                                 f"--pihole {args.input}")
            text = data.decode("utf-8-sig", errors="replace")
            res.origin = os.path.basename(args.input)
            src_label = f"file {args.input}"
        elif args.input == "-" or not sys.stdin.isatty():
            text = sys.stdin.read()
            res.origin = "stdin"
            src_label = "standard input"
        else:
            if NON_INTERACTIVE:
                raise InputError("no input given. Use --input FILE, pipe records on stdin, or --pihole BACKUP.")
            text = read_paste()
            res.origin = "paste"
            src_label = "pasted list"
        parse_records_text(text, res.origin, res)
        res.files.append(f"{src_label}  ({len(res.records)} records)")
        res.fmt = f"{res.fmt} ({src_label})"
    finalize_records(res)
    return res


# ════════════════════════════════════════════════════════════════════════════
#  Settings / credentials
# ════════════════════════════════════════════════════════════════════════════

class ConfigError(Exception):
    def __init__(self, msg: str, hint: str = ""):
        super().__init__(msg)
        self.hint = hint


@dataclass
class Settings:
    url: str = ""
    api_key: str = ""
    site: str = "default"
    insecure: bool = False
    ca_file: Optional[str] = None
    base_path: Optional[str] = None
    sources: Dict[str, str] = field(default_factory=dict)
    config_path: Optional[str] = None
    prompted: bool = False


def user_config_path() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, APP, "config.env")


def read_env_file(path: str) -> Dict[str, str]:
    """Parse a dotenv-style file. Only UNIFI_* keys are used."""
    out: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for n, raw in enumerate(fh, 1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].lstrip()
                if "=" not in line:
                    warn(f"{path}:{n}: ignoring line without '=': {line[:40]!r}")
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                else:
                    v = re.sub(r"\s+#.*$", "", v)
                if k in CONFIG_KEYS:
                    out[k] = v
    except PermissionError:
        raise ConfigError(f"permission denied reading config file {path}")
    except UnicodeDecodeError:
        raise ConfigError(f"config file {path} isn't valid UTF-8 text")
    return out


def check_config_permissions(path: str, has_key: bool) -> None:
    if os.name != "posix" or not has_key:
        return
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        warn(f"{path} contains your API key and is readable by other users "
             f"(mode {stat.filemode(mode)}). Fix with: chmod 600 {path}")


def write_env_file(path: str, values: Dict[str, str]) -> None:
    existing: Dict[str, str] = {}
    if os.path.exists(path):
        existing = read_env_file(path)
    existing.update({k: v for k, v in values.items() if v not in (None, "")})
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, mode=0o700, exist_ok=True)
    lines = [f"# {APP} settings - written {now_iso()}",
             "# Contains your UniFi API key: keep this file private (chmod 600) and never commit it.", ""]
    for k in CONFIG_KEYS:
        if k in existing:
            v = existing[k]
            lines.append(f'{k}="{v}"' if re.search(r"[\s#\"']", v) is None else f"{k}='{v}'")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    if os.name == "posix":
        os.chmod(path, 0o600)


def truthy(v: Optional[str]) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on", "y")


def mask(key: str) -> str:
    if not key:
        return "(none)"
    return ("•" * 8 + key[-4:]) if len(key) >= 16 else "•" * 8


def resolve_settings(args, allow_prompt: bool = True) -> Settings:
    s = Settings()
    cfg: Dict[str, str] = {}
    if args.config:
        if not os.path.isfile(args.config):
            raise ConfigError(f"config file not found: {args.config}")
        s.config_path = args.config
    elif not args.no_config:
        for p in (os.path.join(os.getcwd(), ".env"), user_config_path()):
            if os.path.isfile(p):
                s.config_path = p
                break
    if s.config_path:
        cfg = read_env_file(s.config_path)
        debug(f"loaded config {s.config_path}: keys {sorted(cfg)}")
        check_config_permissions(s.config_path, "UNIFI_API_KEY" in cfg)

    def pick(key: str, flag_val, flag_label: str):
        if flag_val not in (None, ""):
            return flag_val, f"command-line {flag_label}"
        if os.environ.get(key):
            return os.environ[key], f"environment variable {key}"
        if cfg.get(key):
            return cfg[key], f"config file {s.config_path}"
        return None, None

    for attr, key, flag, label in (("url", "UNIFI_URL", args.url, "--url"),
                                   ("site", "UNIFI_SITE", args.site, "--site"),
                                   ("ca_file", "UNIFI_CA_FILE", args.ca_file, "--ca-file"),
                                   ("base_path", "UNIFI_BASE_PATH", args.base_path, "--base-path")):
        v, src = pick(key, flag, label)
        if v is not None:
            setattr(s, attr, v)
            s.sources[attr] = src
    if not s.site:
        s.site = "default"
    s.sources.setdefault("site", "default")

    v, src = pick("UNIFI_INSECURE", True if args.insecure else None, "--insecure")
    s.insecure = v is True or truthy(v)
    if s.insecure:
        s.sources["insecure"] = src

    # API key: --api-key-file > --api-key > env > config
    if args.api_key_file:
        try:
            with open(os.path.expanduser(args.api_key_file), encoding="utf-8") as fh:
                s.api_key = fh.read().strip()
        except OSError as e:
            raise ConfigError(f"couldn't read --api-key-file {args.api_key_file}: {e.strerror or e}")
        if not s.api_key:
            raise ConfigError(f"--api-key-file {args.api_key_file} is empty")
        s.sources["api_key"] = f"file {args.api_key_file}"
    else:
        v, src = pick("UNIFI_API_KEY", args.api_key, "--api-key")
        if v:
            s.api_key, s.sources["api_key"] = v.strip(), src
            if args.api_key:
                warn("--api-key puts the key in your shell history and the process list. "
                     "Prefer UNIFI_API_KEY, --api-key-file or a config file (see --setup).")

    if s.ca_file and not os.path.isfile(os.path.expanduser(s.ca_file)):
        raise ConfigError(f"CA file not found: {s.ca_file} (from {s.sources.get('ca_file')})")

    missing = [n for n, v in (("UniFi URL", s.url), ("API key", s.api_key)) if not v]
    if missing:
        if not (allow_prompt and can_prompt()):
            raise ConfigError(
                f"missing {' and '.join(missing)}.",
                "Set UNIFI_URL and UNIFI_API_KEY in the environment, or\n"
                "run with --setup once to create a config file, or\n"
                "pass --url and --api-key-file FILE.")
        log(C.bold("  UniFi connection details") + C.dim("  (run --setup to store these permanently)"))
        try:
            if not s.url:
                s.url = tty_input("  Console URL (e.g. https://192.168.1.1): ").strip()
                s.sources["url"] = "prompt"
            if not s.api_key:
                s.api_key = getpass.getpass("  API key (input hidden): ").strip()
                s.sources["api_key"] = "prompt"
        except (EOFError, KeyboardInterrupt):
            raise ConfigError("no connection details entered.")
        s.prompted = True
        if not s.url or not s.api_key:
            raise ConfigError("the URL and API key can't be empty.")
    return s


# ════════════════════════════════════════════════════════════════════════════
#  UniFi Network Integration API client
# ════════════════════════════════════════════════════════════════════════════

class ApiError(Exception):
    def __init__(self, status: int, msg: str, hint: str = "", transient: bool = False):
        super().__init__(f"HTTP {status}: {msg}" if status else msg)
        self.status = status
        self.msg = msg
        self.hint = hint
        self.transient = transient


def explain_network_error(exc: BaseException, url: str, timeout: float) -> ApiError:
    reason = getattr(exc, "reason", exc)
    p = urllib.parse.urlparse(url)
    host = p.hostname or url
    port = p.port or (443 if p.scheme == "https" else 80)
    hp = f"{host}:{port}"
    text = str(reason)
    if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in text:
        detail = getattr(reason, "verify_message", "") or text
        return ApiError(0, f"TLS certificate check failed for {hp} ({detail})",
                        "UniFi consoles use a self-signed certificate out of the box.\n"
                        "Use --insecure (or UNIFI_INSECURE=true) to skip the check, or\n"
                        "--ca-file CERT.pem to trust the console's certificate.")
    if isinstance(reason, ssl.SSLError):
        hint = "Check the port, and whether the console uses https:// or http://."
        if "WRONG_VERSION_NUMBER" in text or "UNEXPECTED_EOF" in text or "record layer" in text.lower():
            hint = (f"{hp} doesn't seem to speak HTTPS. Is the port right? "
                    f"UniFi OS consoles use 443; a self-hosted Network Application uses 8443.")
        return ApiError(0, f"TLS handshake with {hp} failed: {text}", hint)
    if isinstance(reason, socket.gaierror):
        return ApiError(0, f"couldn't resolve host name '{host}'",
                        "Check the spelling of --url / UNIFI_URL, or use the console's IP address.")
    if isinstance(reason, ConnectionRefusedError):
        return ApiError(0, f"connection refused by {hp}",
                        "Nothing is listening on that port. UniFi OS consoles (UDM, UCG, UDR, Cloud Key Gen2+)\n"
                        "use https://IP (port 443); a self-hosted Network Application uses port 8443.")
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in text.lower():
        return ApiError(0, f"no answer from {hp} within {timeout:g} s",
                        "Is the console reachable from this machine (VPN, firewall, VLAN)? "
                        "You can raise --timeout.", transient=True)
    if isinstance(reason, (ConnectionResetError, http.client.RemoteDisconnected, BrokenPipeError,
                           ConnectionAbortedError, http.client.IncompleteRead)):
        return ApiError(0, f"connection to {hp} was dropped ({type(reason).__name__})",
                        "The console closed the connection; this is usually temporary.", transient=True)
    if isinstance(reason, OSError) and reason.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return ApiError(0, f"{hp} is unreachable ({reason.strerror})",
                        "Check your network route to the console.")
    return ApiError(0, f"couldn't connect to {hp}: {text}", transient=isinstance(reason, OSError))


def http_hint(status: int, phase: str) -> str:
    if status == 401:
        return ("The API key was rejected (wrong, revoked, or created on a different console).\n"
                "Create a key in UniFi Network: Settings › Control Plane › Integrations.")
    if status == 403:
        return ("The console refused this request. Check the API key belongs to an admin\n"
                "with permission to manage this site's network settings.")
    if status == 404 and phase == "sites":
        return ("The Integration API wasn't found at this address. Check --url (just the console\n"
                "address, e.g. https://192.168.1.1) and --base-path. For a self-hosted Network\n"
                "Application try https://HOST:8443.")
    if status == 404 and phase == "dns":
        return ("This UniFi Network version doesn't offer DNS policies through the API.\n"
                "Update the Network application, then try again.")
    if status == 429:
        return "The console is rate-limiting requests; use --delay 0.5 to slow down."
    if status >= 500:
        return "The console reported an internal error; check it's healthy and try again."
    return ""


class UniFiClient:
    def __init__(self, base_url: str, api_key: str, verify: bool = True, ca_file: Optional[str] = None,
                 timeout: float = 20, retries: int = 3, delay: float = 0.0):
        self.base = base_url.rstrip("/")
        self.key = api_key
        self.timeout = timeout
        self.retries = retries
        self.delay = delay
        if ca_file:
            try:
                self.ctx = ssl.create_default_context(cafile=os.path.expanduser(ca_file))
            except (ssl.SSLError, OSError) as e:
                raise ConfigError(f"couldn't load CA file {ca_file}: {e}")
            # consoles are usually addressed by IP, which won't match the cert's name
            self.ctx.check_hostname = False
        elif verify:
            self.ctx = ssl.create_default_context()
        else:
            self.ctx = ssl._create_unverified_context()
        self.calls: List[Tuple[str, str, int, float]] = []  # (method, path, status, seconds)

    def request(self, method: str, path: str, body: Optional[dict] = None,
                query: Optional[dict] = None, phase: str = "",
                base: Optional[str] = None) -> Tuple[Optional[object], float]:
        url = (self.base if base is None else base) + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-API-KEY": self.key, "Accept": "application/json",
                   "User-Agent": f"{APP}/{__version__}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        attempt, total = 0, 0.0
        while True:
            attempt += 1
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            t0 = time.perf_counter()
            status, text, ctype = 0, "", ""
            try:
                with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                    status = resp.status
                    ctype = resp.headers.get("Content-Type", "")
                    text = resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                status = e.code
                ctype = e.headers.get("Content-Type", "") if e.headers else ""
                try:
                    text = e.read().decode("utf-8", errors="replace")
                except Exception:
                    text = ""
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError,
                    http.client.HTTPException) as e:
                el = time.perf_counter() - t0
                total += el
                self.calls.append((method, path, 0, el))
                api_err = explain_network_error(e, url, self.timeout)
                if api_err.transient and attempt <= self.retries:
                    debug(f"{method} {path}: {api_err.msg}; retry {attempt}/{self.retries}")
                    time.sleep(min(2 ** attempt, 10))
                    continue
                raise api_err
            el = time.perf_counter() - t0
            total += el
            self.calls.append((method, path, status, el))
            debug(f"{method} {path} -> {status} in {el * 1000:.0f} ms")
            if status in (429, 500, 502, 503, 504) and attempt <= self.retries:
                wait = min(2 ** attempt, 10)
                debug(f"HTTP {status}, retrying in {wait}s ({attempt}/{self.retries})")
                time.sleep(wait)
                continue
            payload = None
            if text.strip():
                try:
                    payload = json.loads(text)
                except ValueError:
                    if status < 400:
                        kind = ctype.split(";")[0] or "non-JSON data"
                        raise ApiError(status, f"expected JSON from {path} but got {kind}",
                                       "This doesn't look like the UniFi Network API - check --url and "
                                       "--base-path (an HTML login page means the path is wrong).")
            if status >= 400:
                msg = text.strip()[:300] or "(empty response)"
                if isinstance(payload, dict):
                    msg = payload.get("message") or payload.get("error") or payload.get("statusName") or msg
                    details = payload.get("errors") or payload.get("details")
                    if details:
                        msg += f" {json.dumps(details)[:300]}"
                elif ctype.startswith("text/html"):
                    msg = f"{http.client.responses.get(status, 'error')} (HTML page returned)"
                raise ApiError(status, msg, http_hint(status, phase), transient=status >= 500)
            if self.delay:
                time.sleep(self.delay)
            return payload, total

    def paged(self, path: str, phase: str, limit: int = 200) -> List[dict]:
        items, offset = [], 0
        while True:
            page, _ = self.request("GET", path, query={"offset": offset, "limit": limit}, phase=phase)
            if isinstance(page, list):
                return page
            if not isinstance(page, dict) or "data" not in page:
                raise ApiError(200, f"unexpected response shape from {path}",
                               "The API answered, but not in the documented format. "
                               "Please report this with your UniFi Network version.")
            data = page.get("data") or []
            items.extend(data)
            total = page.get("totalCount", len(items))
            offset += len(data)
            if not data or offset >= total:
                return items

    def sites(self) -> List[dict]:
        return self.paged("/v1/sites", "sites")

    def dns_policies(self, site_id: str) -> List[dict]:
        return self.paged(f"/v1/sites/{site_id}/dns/policies", "dns")

    def clients(self, site_ref: str) -> List[dict]:
        """
        Every client device known to the site, from the older (undocumented) Network API. Only used
        to read "Local DNS Record" settings, which the official API's DNS policies leave out.
        """
        root, found, _ = self.base.rstrip("/").rpartition("/integration")
        if not found:
            raise ApiError(0, "can't work out the client API's address from this --base-path")
        path = f"/api/s/{urllib.parse.quote(site_ref, safe='')}/rest/user"
        page, _ = self.request("GET", path, phase="clients", base=root)
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise ApiError(200, f"unexpected response shape from {path}")
        return page["data"]

    def create(self, site_id: str, body: dict):
        return self.request("POST", f"/v1/sites/{site_id}/dns/policies", body, phase="write")

    def update(self, site_id: str, pid: str, body: dict):
        return self.request("PUT", f"/v1/sites/{site_id}/dns/policies/{pid}", body, phase="write")

    def delete(self, site_id: str, pid: str):
        return self.request("DELETE", f"/v1/sites/{site_id}/dns/policies/{pid}", phase="write")


def build_base_url(url: str, base_path: Optional[str]) -> str:
    url = url.strip().rstrip("/")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    p = urllib.parse.urlparse(url)
    if not p.hostname:
        raise ConfigError(f"'{url}' isn't a valid URL", "Use something like https://192.168.1.1")
    if "/integration" in p.path:
        return re.sub(r"/v1$", "", url)
    return url + (base_path if base_path is not None else "/proxy/network/integration")


def to_existing(p: dict) -> Existing:
    utype = p.get("type", "")
    rtype = UNIFI_TYPE_REV.get(utype, utype)
    if rtype in VALUE_FIELD:
        value = p.get(VALUE_FIELD[rtype], "") or ""
        if rtype == "CNAME":
            value = norm_domain(value)
        else:
            ip = as_ip(value)
            value = str(ip) if ip else value
    else:
        value = (p.get("ipAddress") or p.get("mailServerDomain") or p.get("text")
                 or p.get("serverDomain") or "")
    return Existing(id=str(p.get("id", "")), rtype=rtype, domain=norm_domain(p.get("domain", "") or ""),
                    value=value, ttl=p.get("ttlSeconds"), enabled=bool(p.get("enabled", True)), raw=p)


def client_to_existing(c: dict) -> Optional[Existing]:
    """A client device's "Local DNS Record" as an Existing, or None if it has none switched on."""
    domain = norm_domain(c.get("local_dns_record") or "")
    if not domain or not c.get("local_dns_record_enabled"):
        return None
    ips = [c.get("fixed_ip"), c.get("last_ip")]
    if not c.get("use_fixedip"):
        ips.reverse()
    ip = as_ip(next((i for i in ips if i), ""))
    name = str(c.get("name") or c.get("hostname") or c.get("mac") or "unnamed client")
    return Existing(id="", rtype="AAAA" if ip and ip.version == 6 else "A", domain=domain,
                    value=str(ip) if ip else "", ttl=None, enabled=True, raw=c, client=name)


def read_client_records(client: "UniFiClient", site: dict) -> Tuple[List[Existing], str]:
    """
    DNS records set on client devices. Returns (records, problem). The import can go on without
    them, so a failure is described in `problem` instead of being raised.
    """
    try:
        found = client.clients(str(site.get("internalReference") or "default"))
    except ApiError as e:
        return [], str(e)
    return [e for e in (client_to_existing(c) for c in found if isinstance(c, dict)) if e], ""


def policy_body(r: Record, default_ttl: int) -> dict:
    return {"type": UNIFI_TYPE[r.rtype], "enabled": r.enabled, "domain": r.domain,
            VALUE_FIELD[r.rtype]: r.value,
            "ttlSeconds": r.ttl if r.ttl is not None else default_ttl}


def pick_site(sites: List[dict], wanted: str) -> dict:
    w = (wanted or "default").lower()
    for s in sites:
        if w in (str(s.get("id", "")).lower(), str(s.get("internalReference", "")).lower(),
                 str(s.get("name", "")).lower()):
            return s
    if len(sites) == 1 and w == "default":
        return sites[0]
    names = "\n".join(f"  {s.get('name')}  (reference: {s.get('internalReference')}, id: {s.get('id')})"
                      for s in sites)
    raise ApiError(404, f"site '{wanted}' not found on this console",
                   "Use --site with one of these names, references or ids:\n" + (names or "(no sites returned)"))


# ════════════════════════════════════════════════════════════════════════════
#  Planning / conflict resolution
# ════════════════════════════════════════════════════════════════════════════

class Resolver:
    """Decides what to do with conflicts: --on-conflict policy, prompt, or 'apply to all'."""

    CHOICES = {"s": "skip", "o": "overwrite", "a": "add"}

    def __init__(self, policy: str):
        self.policy = policy
        self.sticky: Dict[str, str] = {}
        self.prompts = 0
        if policy == "prompt" and not can_prompt():
            warn("No terminal to ask questions on: conflicts will be SKIPPED "
                 "(choose another default with --on-conflict).")
            self.policy = "skip"

    def decide(self, kind: str, title: str, mine: List[str], unifi: List[str], allow_add: bool) -> str:
        if self.policy != "prompt":
            return "skip" if self.policy == "add" and not allow_add else self.policy
        for k in ("*", kind):
            if k in self.sticky:
                d = self.sticky[k]
                return "skip" if d == "add" and not allow_add else d
        self.prompts += 1
        log()
        log(C.yellow(C.bold(f"  ⚠  Conflict: {title}")))
        for line in mine:
            log(f"     {C.green('Import ')} : {line}")
        for line in unifi:
            log(f"     {C.blue('UniFi  ')} : {line}")
        opts = ["[s]kip", "[o]verwrite UniFi with the imported record"]
        if allow_add:
            opts.append("[a]dd alongside the existing one")
        log("     " + ", ".join(opts))
        log(C.dim("     Upper-case (S/O" + ("/A" if allow_add else "") +
                  ") = same answer for the rest of this kind of conflict; "
                  "!s / !o / !a = for every conflict; [q]uit"))
        valid = "so" + ("a" if allow_add else "")
        while True:
            try:
                ans = tty_input(C.bold("     Choice: ")).strip()
            except EOFError:
                log(C.dim("     (no answer - skipping)"))
                return "skip"
            if ans in ("q", "Q"):
                raise KeyboardInterrupt("quit at conflict prompt")
            if len(ans) == 2 and ans[0] == "!" and ans[1].lower() in "soa":
                d = self.CHOICES[ans[1].lower()]
                self.sticky["*"] = d
                return "skip" if d == "add" and not allow_add else d
            if len(ans) == 1 and ans.lower() in valid:
                d = self.CHOICES[ans.lower()]
                if ans.isupper():
                    self.sticky[kind] = d
                return d
            log(C.red(f"     Please type one of: {', '.join(valid)} (upper-case for all), !s/!o/!a, or q"))


def build_plan(records: List[Record], existing: List[Existing], resolver: Resolver,
               default_ttl: int, compare_ttl: bool) -> List[Op]:
    by_domain: Dict[str, List[Existing]] = defaultdict(list)
    for e in existing:
        by_domain[e.domain].append(e)
    groups: "OrderedDict[Tuple[str, str], List[Record]]" = OrderedDict()
    for r in records:
        groups.setdefault((r.domain, r.rtype), []).append(r)

    ops: List[Op] = []
    for (domain, rtype), recs in groups.items():
        on_unifi = [e for e in by_domain.get(domain, []) if not e.client]

        # Names set on a client device can't be changed through the DNS API, and a second record
        # for the name would contradict the client's. So these are reported, never written.
        managed = [e for e in by_domain.get(domain, [])
                   if e.client and (e.rtype == rtype or rtype == "CNAME")]
        if managed:
            standalone = {e.value for e in on_unifi if e.rtype == rtype}
            where = ", ".join(f"client '{e.client}' ({e.value or 'IP unknown'})" for e in managed)
            rest = []
            for r in recs:
                if r.value in standalone:
                    rest.append(r)
                elif r.enabled and any(e.rtype == rtype and e.value == r.value for e in managed):
                    ops.append(Op(r, "unchanged", reason=f"already on UniFi, set on {where}"))
                else:
                    ops.append(Op(r, "skip", conflict="client_managed",
                                  reason=f"set on {where}; change it in that client's settings"))
            recs = rest
            if not recs:
                continue

        same = [e for e in on_unifi if e.rtype == rtype]
        clash = [e for e in on_unifi
                 if e.rtype != rtype and e.rtype in RECORD_TYPES and (rtype == "CNAME" or e.rtype == "CNAME")]

        if clash:
            kinds = "/".join(sorted({e.rtype for e in clash}))
            title = f"{domain}: importing {rtype}, but UniFi already has {kinds} (a CNAME can't share a name)"
            d = resolver.decide("type_clash", title, [f"{r.rtype:<6} {r.domain} → {r.value}" for r in recs],
                                [e.describe() for e in clash], allow_add=False)
            for i, r in enumerate(recs):
                if d == "overwrite":
                    ops.append(Op(r, "replace" if i == 0 else "create", conflict="type_clash",
                                  delete=clash if i == 0 else [], reason=f"replaces UniFi {kinds}"))
                else:
                    ops.append(Op(r, "skip", conflict="type_clash",
                                  reason=f"UniFi has a {kinds} record for this name (skipped)"))
            continue

        exact = {e.value: e for e in same}
        unmatched_r = [r for r in recs if r.value not in exact]
        wanted_vals = {r.value for r in recs}
        unmatched_e = [e for e in same if e.value not in wanted_vals]

        for r in recs:
            e = exact.get(r.value)
            if not e:
                continue
            diffs = []
            if e.enabled != r.enabled:
                diffs.append("disabled on UniFi" if not e.enabled else "enabled on UniFi, disabled in import")
            want_ttl = r.ttl if r.ttl is not None else (default_ttl if compare_ttl else None)
            if want_ttl is not None and e.ttl is not None and e.ttl != want_ttl:
                diffs.append(f"TTL {fmt_ttl(e.ttl)} on UniFi vs {fmt_ttl(want_ttl)} in import")
            if not diffs:
                ops.append(Op(r, "unchanged", target=e, reason="already on UniFi, identical"))
                continue
            shown_ttl = fmt_ttl(want_ttl) if want_ttl is not None else f"{fmt_ttl(default_ttl)} (default)"
            d = resolver.decide("attr_diff", f"{domain} ({rtype}) exists but differs: " + "; ".join(diffs),
                                [f"{r.rtype:<6} {r.domain} → {r.value} ttl={shown_ttl}"
                                 + ("" if r.enabled else " [DISABLED]")],
                                [e.describe()], allow_add=False)
            if d == "overwrite":
                ops.append(Op(r, "update", target=e, conflict="attr_diff", reason="; ".join(diffs)))
            else:
                ops.append(Op(r, "skip", target=e, conflict="attr_diff",
                              reason="exists but differs: " + "; ".join(diffs) + " (skipped)"))

        if not unmatched_r:
            continue
        if not unmatched_e:
            for r in unmatched_r:
                ops.append(Op(r, "create", reason="new" if not same else f"extra {rtype} value for this name"))
            continue

        what = "target" if rtype == "CNAME" else "address"
        d = resolver.decide("value_diff", f"{domain} ({rtype}) exists on UniFi with a different {what}",
                            [f"{r.rtype:<6} {r.domain} → {r.value}" for r in unmatched_r],
                            [e.describe() for e in unmatched_e], allow_add=(rtype != "CNAME"))
        if d == "overwrite":
            pool = list(unmatched_e)
            for r in unmatched_r:
                if pool:
                    e = pool.pop(0)
                    ops.append(Op(r, "update", target=e, conflict="value_diff", reason=f"was {e.value}"))
                else:
                    ops.append(Op(r, "create", conflict="value_diff", reason="extra value"))
            for e in pool:
                warn(f"{domain} {rtype}: UniFi value {e.value} isn't in the import; left as it is")
        elif d == "add":
            for r in unmatched_r:
                ops.append(Op(r, "create", conflict="value_diff",
                              reason="added alongside " + ", ".join(e.value for e in unmatched_e)))
        else:
            for r in unmatched_r:
                ops.append(Op(r, "skip", conflict="value_diff",
                              reason="UniFi has " + ", ".join(e.value for e in unmatched_e) + " (skipped)"))
    return ops


# ════════════════════════════════════════════════════════════════════════════
#  Execution
# ════════════════════════════════════════════════════════════════════════════

def execute(ops: List[Op], client: Optional[UniFiClient], site_id: str, default_ttl: int,
            dry_run: bool) -> Optional[str]:
    """Apply the plan. Returns a reason string if the run was aborted early (Ctrl-C included)."""
    global WRITES_DONE
    for o in ops:
        if o.action == "unchanged":
            o.outcome = "unchanged"
        elif o.action == "skip":
            o.outcome = "skipped"
    todo = [o for o in ops if o.action in ("create", "update", "replace")]
    deleted_ids = set()
    width = len(str(len(todo)))
    net_failures = 0
    abort_reason: Optional[str] = None
    for i, o in enumerate(todo, 1):
        r = o.record
        tag = C.dim(f"[{i:>{width}}/{len(todo)}]")
        label = f"{o.action.upper():<7} {r.rtype:<5} {r.domain} → {r.value}"
        if abort_reason:
            o.outcome = "aborted"
            o.error = abort_reason
            continue
        o.started_at = now_iso()
        if dry_run:
            o.outcome = "dry-run"
            o.finished_at = o.started_at
            log(f"  {tag} {C.magenta('DRY-RUN')} {label}")
            continue
        body = policy_body(r, default_ttl)
        t0 = time.perf_counter()
        try:
            resp = None
            if o.action == "replace":
                for e in o.delete:
                    if e.id not in deleted_ids:
                        client.delete(site_id, e.id)
                        o.api_calls += 1
                        deleted_ids.add(e.id)
                resp, _ = client.create(site_id, body)
                o.outcome = "replaced"
            elif o.action == "update":
                resp, _ = client.update(site_id, o.target.id, body)
                o.outcome = "updated"
            else:
                resp, _ = client.create(site_id, body)
                o.outcome = "created"
            o.api_calls += 1
            if isinstance(resp, dict):
                o.new_id = str(resp.get("id", "") or (o.target.id if o.target else ""))
            o.api_ms = (time.perf_counter() - t0) * 1000
            o.finished_at = now_iso()
            net_failures = 0
            WRITES_DONE += 1
            log(f"  {tag} {C.green('✓')} {label}  {C.dim(f'{o.api_ms:.0f} ms')}")
        except KeyboardInterrupt:
            o.outcome, o.finished_at = "aborted", now_iso()
            o.error = "interrupted while being sent - may or may not have been saved; re-run to check"
            abort_reason = "stopped by user (Ctrl-C)"
            log(C.yellow(f"\n  Stopped by user - {WRITES_DONE} record(s) confirmed written. {r.domain} was being "
                         f"sent and may also have been saved; the rest were not attempted."))
            if o.action == "replace" and any(d.id in deleted_ids for d in o.delete):
                warn(f"{r.domain}: interrupted between deleting the old record and creating the new one - "
                     f"check this name in UniFi")
            continue
        except ApiError as e:
            o.api_ms = (time.perf_counter() - t0) * 1000
            o.finished_at = now_iso()
            o.outcome = "failed"
            o.error = str(e)
            log(f"  {tag} {C.red('✗')} {label}  {C.red(str(e))}")
            if o.action == "replace" and o.delete and any(d.id in deleted_ids for d in o.delete):
                warn(f"{r.domain}: the old record was deleted but the new one couldn't be created - "
                     f"re-run the import or add it by hand")
            if e.status in (401, 403):
                abort_reason = f"stopped: API key no longer accepted ({e})"
            elif e.status == 0 or e.status >= 500:
                net_failures += 1
                if net_failures >= MAX_CONSECUTIVE_NET_FAILURES:
                    abort_reason = f"stopped after {net_failures} connection/server failures in a row"
            else:
                net_failures = 0
            if abort_reason:
                err(abort_reason.capitalize() + "; the remaining records were not attempted.",
                    e.hint or "Fix the problem and run the import again - finished records will show as unchanged.")
    return abort_reason


# ════════════════════════════════════════════════════════════════════════════
#  Backup of the site's existing records
# ════════════════════════════════════════════════════════════════════════════

def write_backup(directory: str, raw: List[dict], site: dict, api_base: str,
                 client_records: Optional[List[Existing]] = None) -> List[str]:
    """
    Save the DNS policies exactly as the API returned them, before anything is changed:
      *.json - the raw API objects plus run metadata (complete; every record type)
      *.csv  - the same records in this tool's import format, so they can be re-imported
    Records set on client devices go in the .json only, for reference: this tool never changes
    them, and re-importing them would turn them into separate records. client_records is None if
    they couldn't be read.
    Returns the paths written. Raises OSError if they can't be written.
    """
    os.makedirs(directory, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    site_slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(site.get("internalReference") or site.get("name") or "site")).strip("-")
    base = os.path.join(directory, f"unifi-dns-backup_{site_slug or 'site'}_{stamp}")
    n = 1
    while os.path.exists(base + ".json") or os.path.exists(base + ".csv"):
        n += 1
        base = os.path.join(directory, f"unifi-dns-backup_{site_slug}_{stamp}-{n}")
    json_path, csv_path = base + ".json", base + ".csv"

    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump({"tool": APP, "version": __version__, "created_at": now_iso(), "api_base": api_base,
                   "site": {k: site.get(k) for k in ("id", "name", "internalReference")},
                   "count": len(raw), "policies": raw,
                   "client_records": None if client_records is None else [
                       {"client": e.client, "mac": e.raw.get("mac"), "domain": e.domain, "value": e.value}
                       for e in client_records]}, fh, indent=2)

    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        fh.write(f"# {APP} backup of site '{site.get('name')}' taken {now_iso()} ({len(raw)} records).\n"
                 f"# Re-import with: unifi_bulk_import_dns.py -i {os.path.basename(csv_path)} --on-conflict overwrite\n"
                 f"# Only A, AAAA and CNAME rows are imported; other types are kept here (and in full in the .json) for reference.\n")
        w = csv.writer(fh)
        w.writerow(["type", "domain", "value", "ttl", "enabled", "id"])
        for p in raw:
            if not isinstance(p, dict):
                continue
            e = to_existing(p)
            w.writerow([e.rtype, e.domain, e.value,
                        "" if e.ttl is None else fmt_ttl(e.ttl), "true" if e.enabled else "false", e.id])
    return [json_path, csv_path]


def show_backup() -> None:
    if not BACKUP_FILES:
        return
    log(C.bold("  Backup of the records that were on UniFi before this run:"))
    for f in BACKUP_FILES:
        log(f"    • {f}")
    csv_file = next((f for f in BACKUP_FILES if f.endswith(".csv")), None)
    if csv_file:
        log(C.dim(f"    To put changed records back: unifi_bulk_import_dns.py -i {csv_file} --on-conflict overwrite"))


# ════════════════════════════════════════════════════════════════════════════
#  Reporting
# ════════════════════════════════════════════════════════════════════════════

def tld_of(domain: str) -> str:
    return domain.rsplit(".", 1)[-1] if "." in domain else "(single-label)"


def zone_of(domain: str) -> str:
    parts = domain.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else "(single-label)"


OUTCOMES = ["created", "updated", "replaced", "unchanged", "skipped", "failed", "aborted", "dry-run"]
OUTCOME_COLOR = {"created": C.green, "updated": C.cyan, "replaced": C.magenta, "unchanged": C.dim,
                 "skipped": C.yellow, "failed": C.red, "aborted": C.red, "dry-run": C.magenta}


def report(args, settings: Settings, parse: ParseResult, existing_all: List[Existing], ops: List[Op],
           client: UniFiClient, site: dict, phases: Dict[str, float], t_start: float,
           started_at: str, resolver: Resolver, abort_reason: Optional[str],
           client_problem: str = "") -> dict:
    total = time.perf_counter() - t_start
    ended_at = now_iso()
    outc = Counter(o.outcome for o in ops)
    on_clients = sum(1 for e in existing_all if e.client)

    heading("RUN SUMMARY")
    rows = [["Started", started_at], ["Finished", ended_at], ["Total duration", fmt_dur(total)]]
    for k, v in phases.items():
        rows.append([f"  {k}", f"{fmt_dur(v)}  ({v / total * 100 if total else 0:.1f}%)"])
    rows += [["Mode", "DRY RUN - nothing was changed" if args.dry_run else "LIVE"],
             ["Conflict handling", args.on_conflict +
              (f"  ({resolver.prompts} question(s) answered)" if resolver.prompts else "")],
             ["Default TTL", "auto (UniFi decides; sent as 0)" if args.ttl == TTL_AUTO else f"{args.ttl} s"],
             ["UniFi API", client.base],
             ["UniFi site", f"{site.get('name', '?')}  ({site.get('id', '?')})"],
             ["API key", f"{mask(settings.api_key)}  (from {settings.sources.get('api_key', '?')})"],
             ["TLS", "not used (plain http://)" if client.base.lower().startswith("http://") else
              "verification OFF (--insecure)" if settings.insecure else
              (f"verified with {settings.ca_file}" if settings.ca_file else "verified")]]
    rows.append(["Records set on clients", C.yellow(f"NOT CHECKED ({client_problem})") if client_problem
                 else f"{on_clients} found"])
    rows.append(["Backup", ", ".join(BACKUP_FILES) if BACKUP_FILES else "not taken (--no-backup)"])
    if abort_reason:
        rows.append(["Aborted", C.red(abort_reason)])
    table(["Item", "Value"], rows)

    heading("INPUT")
    by_type = Counter(r.rtype for r in parse.records)
    table(["Item", "Value"], [
        ["Source", parse.origin or "-"], ["Format", parse.fmt],
        ["Lines / entries read", parse.lines_read],
        ["Valid unique records", len(parse.records)],
        ["  A (IPv4)", by_type.get("A", 0)], ["  AAAA (IPv6)", by_type.get("AAAA", 0)],
        ["  CNAME", by_type.get("CNAME", 0)],
        ["  marked disabled", sum(1 for r in parse.records if not r.enabled)],
        ["  with their own TTL", sum(1 for r in parse.records if r.ttl is not None)],
        ["Duplicates (ignored)", parse.duplicates],
        ["Invalid entries (ignored)", len(parse.invalid)],
        ["Unsupported entries (ignored)", len(parse.unsupported)],
        ["Unique hostnames", len({r.domain for r in parse.records})],
        ["Unique values (IPs / targets)", len({r.value for r in parse.records})],
    ], align="lr")
    if parse.files:
        log(C.bold("\n  Read from:"))
        for f in parse.files:
            log(f"    • {f}")
    if parse.invalid:
        log(C.bold("\n  Invalid entries:"))
        for s, why in parse.invalid:
            log(f"    • {C.yellow(why)}  {C.dim(s)}")
    if parse.unsupported:
        log(C.bold("\n  Unsupported entries (add these in UniFi by hand if you need them):"))
        for s, line in parse.unsupported:
            log(f"    • {line}  {C.dim(s)}")

    heading("UNIFI BEFORE IMPORT")
    ex_type = Counter(e.rtype for e in existing_all)
    table(["Record type", "Count"], [[t, n] for t, n in sorted(ex_type.items())] + [["TOTAL", len(existing_all)]]
          + ([["  of which set on clients", on_clients]] if on_clients else []), "lr")

    heading("RESULTS BY OUTCOME")
    rows = [[OUTCOME_COLOR[k](k), outc[k], f"{outc[k] / len(ops) * 100:.1f}%"] for k in OUTCOMES if outc.get(k)]
    rows.append([C.bold("TOTAL"), len(ops), "100%"])
    table(["Outcome", "Records", "Share"], rows, "lrr")
    conf = Counter(o.conflict for o in ops if o.conflict)
    if conf:
        log(C.bold("\n  Conflicts found:"))
        names = {"value_diff": "different IP / target", "attr_diff": "same value, enabled state or TTL differs",
                 "type_clash": "CNAME vs A/AAAA on the same name",
                 "client_managed": "name is set on a client device"}
        for k, n in conf.items():
            res = Counter(o.outcome for o in ops if o.conflict == k)
            log(f"    • {names.get(k, k)}: {n}  →  " + ", ".join(f"{a} {b}" for a, b in res.items()))

    heading("RESULTS BY RECORD TYPE")
    used = [k for k in OUTCOMES if outc.get(k)]
    rows = []
    for t in RECORD_TYPES:
        sub = [o for o in ops if o.record.rtype == t]
        if sub:
            c = Counter(o.outcome for o in sub)
            rows.append([t, len(sub)] + [c.get(k, 0) for k in used])
    table(["Type", "Total"] + used, rows, "l" + "r" * (len(used) + 1))

    def breakdown(title: str, keyfn) -> List[dict]:
        heading(title)
        g: Dict[str, List[Op]] = defaultdict(list)
        for o in ops:
            g[keyfn(o.record.domain)].append(o)
        rows, out = [], []
        for k in sorted(g, key=lambda x: (-len(g[x]), x)):
            sub = g[k]
            t = Counter(o.record.rtype for o in sub)
            c = Counter(o.outcome for o in sub)
            row = [k, len(sub), t.get("A", 0), t.get("AAAA", 0), t.get("CNAME", 0),
                   c["created"] + c["updated"] + c["replaced"] + c["dry-run"],
                   c["unchanged"], c["skipped"], c["failed"] + c["aborted"]]
            rows.append(row)
            out.append(dict(zip(["name", "total", "A", "AAAA", "CNAME", "written", "unchanged",
                                 "skipped", "failed"], row)))
        table(["Name", "Total", "A", "AAAA", "CNAME", "Written", "Unchanged", "Skipped", "Failed"],
              rows, "lrrrrrrrr")
        log(C.dim(f"  {len(g)} unique • Written = created + updated + replaced"
                  + (" (+ dry-run)" if args.dry_run else "")))
        return out

    tld_stats = breakdown("RECORDS PER TOP-LEVEL DOMAIN", tld_of)
    zone_stats = breakdown("RECORDS PER PARENT DOMAIN (last two labels)", zone_of)

    heading("PER-RECORD DETAIL")
    rows = []
    for i, o in enumerate(sorted(ops, key=lambda o: (OUTCOMES.index(o.outcome) if o.outcome in OUTCOMES else 99,
                                                     o.record.domain, o.record.rtype)), 1):
        r = o.record
        ttl = r.ttl if r.ttl is not None else args.ttl
        ts = o.finished_at[11:23] if o.finished_at and o.outcome not in ("unchanged", "skipped", "aborted") else "-"
        rows.append([i, OUTCOME_COLOR.get(o.outcome, str)(o.outcome), r.rtype, r.domain, r.value, fmt_ttl(ttl),
                     "yes" if r.enabled else "no", ts, f"{o.api_ms:.0f}" if o.api_ms else "-",
                     o.error or o.reason])
    table(["#", "Outcome", "Type", "Hostname", "Value", "TTL", "On", "Time", "API ms", "Notes"],
          rows, "rlllllrrrl")

    heading("TIMING & API STATISTICS")
    timed = [o.api_ms for o in ops if o.api_ms and o.outcome in ("created", "updated", "replaced", "failed")]
    calls = client.calls
    lat = [c[3] * 1000 for c in calls]
    rows = [["API calls made", len(calls)],
            ["  by method", ", ".join(f"{m} {n}" for m, n in Counter(c[0] for c in calls).items()) or "-"],
            ["  by HTTP status", ", ".join(f"{s or 'no-response'} ×{n}" for s, n in
                                           sorted(Counter(c[2] for c in calls).items())) or "-"],
            ["Time spent waiting on the API", fmt_dur(sum(lat) / 1000)]]
    if lat:
        q = sorted(lat)
        rows += [["Latency min / median / mean", f"{q[0]:.0f} / {statistics.median(q):.0f} / {statistics.mean(q):.0f} ms"],
                 ["Latency p95 / max", f"{q[min(len(q) - 1, int(len(q) * .95))]:.0f} / {q[-1]:.0f} ms"]]
    if timed:
        wt = phases.get("apply changes", 0)
        rows += [["Write attempts", len(timed)],
                 ["Per-record write min / mean / max", f"{min(timed):.0f} / {statistics.mean(timed):.0f} / {max(timed):.0f} ms"],
                 ["Write throughput", f"{len(timed) / wt:.2f} records/s" if wt else "-"]]
        slow = sorted((o for o in ops if o.api_ms and o.outcome != "dry-run"), key=lambda o: -o.api_ms)[:5]
        rows.append(["Slowest records", ", ".join(f"{o.record.domain} ({o.api_ms:.0f} ms)" for o in slow)])
    table(["Metric", "Value"], rows)

    bad = [o for o in ops if o.outcome in ("failed", "aborted")]
    if bad:
        heading("ERRORS")
        for o in bad:
            log(f"  {C.red('✗')} {o.record.rtype} {o.record.domain} → {o.record.value}: {o.error}")

    heading("DONE")
    msg = (f"{len(ops)} records processed in {fmt_dur(total)}: "
           f"{outc['created']} created, {outc['updated']} updated, {outc['replaced']} replaced, "
           f"{outc['unchanged']} unchanged, {outc['skipped']} skipped, {outc['failed']} failed")
    if outc["aborted"]:
        msg += f", {outc['aborted']} not attempted"
    if args.dry_run:
        msg += f", {outc['dry-run']} would be written (dry run)"
    log("  " + (C.red(msg) if bad else C.green(msg)))
    if not args.dry_run and (outc["created"] + outc["updated"] + outc["replaced"]):
        log(C.dim("  Running the same import again should now report every record as unchanged."))
    if client_problem:
        warn(CLIENTS_NOT_CHECKED)
    show_backup()

    return {
        "tool": APP, "version": __version__, "started_at": started_at, "finished_at": ended_at,
        "duration_seconds": round(total, 3), "phases_seconds": {k: round(v, 3) for k, v in phases.items()},
        "dry_run": args.dry_run, "aborted": abort_reason, "site": site, "api_base": client.base,
        "backup_files": list(BACKUP_FILES), "default_ttl": args.ttl,
        "input": {"source": parse.origin, "format": parse.fmt, "records": len(parse.records),
                  "by_type": dict(by_type), "duplicates": parse.duplicates,
                  "invalid": [{"source": s, "reason": w} for s, w in parse.invalid],
                  "unsupported": [{"source": s, "line": l} for s, l in parse.unsupported]},
        "unifi_before": dict(ex_type),
        "unifi_before_on_clients": None if client_problem else on_clients,
        "client_records_problem": client_problem, "outcomes": {k: v for k, v in outc.items()},
        "per_tld": tld_stats, "per_parent_domain": zone_stats,
        "api": {"calls": len(calls), "total_ms": round(sum(lat), 1),
                "median_ms": round(statistics.median(lat), 1) if lat else None},
        "records": [{"outcome": o.outcome, "action": o.action, "type": o.record.rtype,
                     "domain": o.record.domain, "value": o.record.value,
                     "ttl": o.record.ttl if o.record.ttl is not None else args.ttl,
                     "enabled": o.record.enabled, "tld": tld_of(o.record.domain),
                     "parent_domain": zone_of(o.record.domain), "conflict": o.conflict,
                     "reason": o.reason, "error": o.error, "started_at": o.started_at,
                     "finished_at": o.finished_at, "api_ms": round(o.api_ms, 1), "api_calls": o.api_calls,
                     "unifi_id": o.new_id or (o.target.id if o.target else ""),
                     "source": o.record.source} for o in ops],
    }


# ════════════════════════════════════════════════════════════════════════════
#  Setup wizard
# ════════════════════════════════════════════════════════════════════════════

def connect(settings: Settings, args) -> Tuple[UniFiClient, dict]:
    base = build_base_url(settings.url, settings.base_path)
    client = UniFiClient(base, settings.api_key, verify=not settings.insecure, ca_file=settings.ca_file,
                         timeout=args.timeout, retries=args.retries, delay=args.delay)
    site = pick_site(client.sites(), settings.site)
    return client, site


def run_setup(args) -> int:
    if not can_prompt():
        err("--setup needs an interactive terminal.")
        return EXIT_CONFIG
    path = args.config or user_config_path()
    current: Dict[str, str] = read_env_file(path) if os.path.isfile(path) else {}
    log(C.bold(f"{APP} setup") + C.dim(f"  •  settings will be saved to {path}"))
    log(C.dim("  Press Enter to keep the value in [brackets]. Create an API key in UniFi Network under\n"
              "  Settings › Control Plane › Integrations."))
    log()
    try:
        def ask(label: str, key: str, default: str = "") -> str:
            cur = current.get(key) or default
            ans = tty_input(f"  {label}" + (f" [{cur}]" if cur else "") + ": ").strip()
            return ans or cur
        url = ask("Console URL (e.g. https://192.168.1.1)", "UNIFI_URL")
        have_key = bool(current.get("UNIFI_API_KEY"))
        key = getpass.getpass("  API key (input hidden" + (", Enter to keep the saved key" if have_key else "")
                              + "): ").strip() or current.get("UNIFI_API_KEY", "")
        site = ask("Site name", "UNIFI_SITE", "default")
        insecure_default = truthy(current.get("UNIFI_INSECURE", "true"))
        insecure = ask_yes_no("  Skip TLS certificate checks? (needed for the default self-signed cert)",
                              default=insecure_default)
    except (EOFError, KeyboardInterrupt):
        log("\n  Setup cancelled - nothing saved.")
        return EXIT_ABORT
    if not url or not key:
        err("The URL and API key are both required.")
        return EXIT_CONFIG
    s = Settings(url=url, api_key=key, site=site, insecure=insecure,
                 ca_file=current.get("UNIFI_CA_FILE"), base_path=current.get("UNIFI_BASE_PATH"))
    log()
    log("  Testing the connection…")
    try:
        client, site_obj = connect(s, args)
        policies = client.dns_policies(site_obj["id"])
        on_clients, problem = read_client_records(client, site_obj)
    except (ApiError, ConfigError) as e:
        err(f"Connection test failed: {e}", getattr(e, "hint", ""))
        if not ask_yes_no("  Save these settings anyway?", default=False):
            return EXIT_API
    else:
        log(C.green(f"  ✓ Connected to site '{site_obj.get('name')}' - "
                    f"{len(policies) + len(on_clients)} DNS records there now"
                    + (f" ({len(on_clients)} set on clients)." if on_clients else ".")))
        if problem:
            warn(f"{CLIENTS_NOT_CHECKED} ({problem})")
    write_env_file(path, {"UNIFI_URL": url, "UNIFI_API_KEY": key, "UNIFI_SITE": site,
                          "UNIFI_INSECURE": "true" if insecure else "false"})
    log(C.green(f"  ✓ Saved to {path} (readable only by you)."))
    log(C.dim("  You can now run the import without any connection flags."))
    return EXIT_OK


# ════════════════════════════════════════════════════════════════════════════
#  Command line
# ════════════════════════════════════════════════════════════════════════════

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="unifi_bulk_import_dns.py",
        description="Bulk-import local DNS records (A, AAAA, CNAME) into UniFi Network, "
                    "from a pasted list, a CSV/text file, or a Pi-hole backup.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""\
examples:
  %(prog)s --setup                          save console URL + API key once
  %(prog)s                                  paste records interactively
  %(prog)s -i records.csv --dry-run         preview a CSV import
  cat hosts.txt | %(prog)s --yes            import a piped list
  %(prog)s --pihole pi-hole_backup.zip      import from a Pi-hole Teleporter backup
  %(prog)s --template > records.csv         start from an example CSV

credentials (first match wins): command-line flags, environment variables
(UNIFI_URL, UNIFI_API_KEY, UNIFI_SITE, UNIFI_INSECURE, UNIFI_CA_FILE), a config
file (--config, ./.env, or {user_config_path()}), then a prompt.

docs: {PROJECT_URL}""")

    src = p.add_argument_group("input (default: paste records interactively, or read stdin if piped)")
    g = src.add_mutually_exclusive_group()
    g.add_argument("-i", "--input", metavar="FILE",
                   help="CSV or plain-text list of records ('-' for stdin)")
    g.add_argument("--pihole", metavar="BACKUP",
                   help="Pi-hole Teleporter backup (.zip v6 / .tar.gz v5), extracted folder, "
                        "or a custom.list / pihole.toml / .conf file")
    g.add_argument("--template", action="store_true", help="print an example CSV and exit")
    g.add_argument("--setup", action="store_true",
                   help="interactively save the console URL, API key and site to a config file, then exit")

    con = p.add_argument_group("UniFi connection")
    con.add_argument("-u", "--url", help="console URL, e.g. https://192.168.1.1   [UNIFI_URL]")
    con.add_argument("-s", "--site", help="site name, reference or id (default: default)   [UNIFI_SITE]")
    con.add_argument("--api-key-file", metavar="FILE", help="read the API key from this file")
    con.add_argument("-k", "--api-key", help=argparse.SUPPRESS)  # supported, but discouraged
    con.add_argument("--config", metavar="FILE", help="config file to use (dotenv format)")
    con.add_argument("--no-config", action="store_true", help="don't read ./.env or the user config file")
    con.add_argument("--insecure", action="store_true",
                     help="skip TLS certificate verification (self-signed console cert)   [UNIFI_INSECURE]")
    con.add_argument("--ca-file", metavar="FILE", help="verify TLS against this CA/certificate   [UNIFI_CA_FILE]")
    con.add_argument("--base-path", help="API path after the URL (default /proxy/network/integration)")
    con.add_argument("--timeout", type=float, default=20, help="HTTP timeout in seconds (default 20)")
    con.add_argument("--retries", type=int, default=3, help="retries for timeouts, 429 and 5xx (default 3)")
    con.add_argument("--delay", type=float, default=0.0, help="pause between API calls, seconds (default 0)")

    beh = p.add_argument_group("import behaviour")
    beh.add_argument("--ttl", type=parse_ttl_arg, default=TTL_AUTO, metavar="auto|SECONDS",
                     help=f"TTL for records that don't specify one: 'auto' (UniFi's default, the default "
                          f"here) or seconds up to {MAX_TTL}")
    beh.add_argument("--compare-ttl", action="store_true",
                     help="treat a TTL different from --ttl as a conflict (default: only explicit TTLs)")
    beh.add_argument("--on-conflict", choices=["prompt", "skip", "overwrite", "add"], default="prompt",
                     help="what to do when a record exists with different data (default: prompt)")
    beh.add_argument("--types", default="A,AAAA,CNAME", help="record types to import (default A,AAAA,CNAME)")
    beh.add_argument("--include", metavar="REGEX", help="only import hostnames matching this regex")
    beh.add_argument("--exclude", metavar="REGEX", help="skip hostnames matching this regex")
    beh.add_argument("-n", "--dry-run", action="store_true", help="show what would happen, change nothing")
    beh.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation before writing")
    beh.add_argument("--non-interactive", action="store_true",
                     help="never prompt (for cron/CI); conflicts follow --on-conflict, prompt→skip")
    beh.add_argument("--parse-only", action="store_true",
                     help="just parse the input and list the records (no UniFi connection)")

    out = p.add_argument_group("output")
    out.add_argument("--backup-dir", metavar="DIR", default=DEFAULT_BACKUP_DIR,
                     help=f"where to save the backup of UniFi's existing records (default ./{DEFAULT_BACKUP_DIR})")
    out.add_argument("--no-backup", action="store_true",
                     help="don't save a backup of the existing records before importing")
    out.add_argument("--report-json", metavar="FILE", help="save the full report as JSON")
    out.add_argument("--report-csv", metavar="FILE", help="save per-record results as CSV")
    out.add_argument("--no-color", action="store_true", help="disable coloured output")
    out.add_argument("-v", "--verbose", action="store_true", help="show every API call")
    out.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    a = p.parse_args(argv)
    if a.timeout <= 0:
        p.error("--timeout must be greater than 0")
    if a.retries < 0 or a.delay < 0:
        p.error("--retries and --delay can't be negative")
    a.types = {t.strip().upper() for t in a.types.split(",") if t.strip()}
    bad = a.types - set(RECORD_TYPES)
    if bad:
        p.error(f"unsupported --types {', '.join(sorted(bad))} (choose from A, AAAA, CNAME)")
    for opt in ("include", "exclude"):
        if getattr(a, opt):
            try:
                setattr(a, opt + "_re", re.compile(getattr(a, opt), re.I))
            except re.error as e:
                p.error(f"--{opt} isn't a valid regular expression: {e}")
    return a


def main(argv=None) -> int:
    global VERBOSE, NON_INTERACTIVE
    args = parse_args(argv)
    VERBOSE = args.verbose
    NON_INTERACTIVE = args.non_interactive
    if args.no_color:
        C.on = False
    if args.template:
        sys.stdout.write(EXAMPLE_CSV)
        return EXIT_OK
    if args.setup:
        return run_setup(args)

    BACKUP_FILES.clear()
    t_start = time.perf_counter()
    started_at = now_iso()
    phases: Dict[str, float] = OrderedDict()
    log(C.bold(f"{APP} {__version__}") + C.dim(f"  •  {started_at}"))

    # ── 1. Input ──────────────────────────────────────────────────────────
    heading("1/5  Reading records")
    t = time.perf_counter()
    try:
        parse = load_input(args)
    except InputError as e:
        err(str(e))
        return EXIT_INPUT
    total_parsed = len(parse.records)
    parse.records = [r for r in parse.records if r.rtype in args.types]
    if args.include:
        parse.records = [r for r in parse.records if args.include_re.search(r.domain)]
    if args.exclude:
        parse.records = [r for r in parse.records if not args.exclude_re.search(r.domain)]
    phases["read input"] = time.perf_counter() - t
    log(f"  Format: {parse.fmt}")
    for f in parse.files:
        log(f"  • {f}")
    tc = Counter(r.rtype for r in parse.records)
    log(f"  {C.bold(str(len(parse.records)))} records to import"
        + (" (" + ", ".join(f"{tc[t]} {t}" for t in RECORD_TYPES if tc[t]) + ")" if tc else "")
        + (f"; {total_parsed - len(parse.records)} filtered out by --types/--include/--exclude"
           if total_parsed != len(parse.records) else ""))
    if parse.duplicates:
        log(C.dim(f"  {parse.duplicates} duplicate entries ignored"))
    if parse.invalid:
        warn(f"{len(parse.invalid)} entries couldn't be used:")
        for s, why in parse.invalid[:10]:
            log(f"      {C.yellow(why)}  {C.dim(s)}")
        if len(parse.invalid) > 10:
            log(C.dim(f"      … and {len(parse.invalid) - 10} more (all listed in the report)"))
    if parse.unsupported:
        warn(f"{len(parse.unsupported)} unsupported entries ignored (listed in the report)")
    if args.parse_only:
        table(["Type", "Hostname", "Value", "TTL", "Enabled", "Source"],
              [[r.rtype, r.domain, r.value, fmt_ttl(r.ttl),
                "yes" if r.enabled else "no", r.source] for r in parse.records])
        return EXIT_OK if parse.records else EXIT_NO_RECORDS
    if not parse.records:
        err("No usable DNS records found - nothing to import.",
            "Run with --template to see the CSV format, or --parse-only to check your input.")
        return EXIT_NO_RECORDS

    # ── 2. Connect & read UniFi ───────────────────────────────────────────
    heading("2/5  Reading existing UniFi DNS records")
    t = time.perf_counter()
    settings: Optional[Settings] = None
    try:
        settings = resolve_settings(args)
        client, site = connect(settings, args)
        if settings.insecure:
            warn(f"TLS certificate verification is off (from {settings.sources.get('insecure', '?')})")
        log(f"  API:  {client.base}")
        log(f"  Key:  {mask(settings.api_key)}  {C.dim('from ' + settings.sources.get('api_key', '?'))}")
        log(f"  Site: {C.bold(str(site.get('name', '?')))} ({site.get('id')})")
        raw = client.dns_policies(site["id"])
    except ConfigError as e:
        err(f"Configuration problem: {e}", e.hint)
        return EXIT_CONFIG
    except ApiError as e:
        src = settings.sources.get("api_key") if settings else None
        hint = e.hint
        if e.status == 401 and src:
            hint = f"The key came from {src}.\n" + hint
        err(f"UniFi API error: {e}", hint)
        return EXIT_API
    on_clients, client_problem = read_client_records(client, site)
    if client_problem:
        warn(f"{CLIENTS_NOT_CHECKED} ({client_problem})")
    existing_all = [to_existing(p) for p in raw if isinstance(p, dict)] + on_clients
    existing = [e for e in existing_all if e.domain]
    if not args.no_backup:
        try:
            BACKUP_FILES.extend(write_backup(args.backup_dir, raw, site, client.base,
                                             None if client_problem else on_clients))
        except OSError as e:
            err(f"Couldn't save the backup of the existing records to {args.backup_dir}: {e.strerror or e}",
                "Nothing has been changed. Choose a writable folder with --backup-dir DIR,\n"
                "or skip the backup with --no-backup.")
            return EXIT_BACKUP
        log(f"  Backup: {len(raw)} existing records saved to {BACKUP_FILES[0]} (+ .csv)")
    phases["read UniFi"] = time.perf_counter() - t
    log(f"  {len(existing_all)} DNS records on UniFi now"
        + (": " + ", ".join(f"{v} {k}" for k, v in sorted(Counter(e.rtype for e in existing_all).items()))
           if existing_all else "")
        + (f"; {len(on_clients)} of them set on clients" if on_clients else ""))

    if settings.prompted and can_prompt():
        path = args.config or user_config_path()
        if ask_yes_no(f"  Save these connection details to {path} (readable only by you)?", default=False):
            write_env_file(path, {"UNIFI_URL": settings.url, "UNIFI_API_KEY": settings.api_key,
                                  "UNIFI_SITE": settings.site,
                                  "UNIFI_INSECURE": "true" if settings.insecure else ""})
            log(C.green(f"  ✓ Saved to {path}"))

    # ── 3. Compare ────────────────────────────────────────────────────────
    heading("3/5  Comparing with UniFi")
    t = time.perf_counter()
    resolver = Resolver(args.on_conflict)
    ops = build_plan(parse.records, existing, resolver, args.ttl, args.compare_ttl)
    phases["compare & decide"] = time.perf_counter() - t
    pc = Counter(o.action for o in ops)
    table(["Planned action", "Records"],
          [[C.green("create (new)"), pc["create"]], [C.cyan("update (overwrite existing)"), pc["update"]],
           [C.magenta("replace (delete clashing type, then create)"), pc["replace"]],
           [C.dim("unchanged (already identical)"), pc["unchanged"]],
           [C.yellow("skip"), pc["skip"]]], "lr")
    writes = pc["create"] + pc["update"] + pc["replace"]
    held = [o for o in ops if o.conflict == "client_managed"]
    if held:
        warn(f"{len(held)} record(s) skipped because the name is set on a client device in UniFi:")
        for o in held[:10]:
            log(f"      {o.record.rtype:<5} {o.record.domain} → {o.record.value}  {C.dim(o.reason)}")
        if len(held) > 10:
            log(C.dim(f"      … and {len(held) - 10} more (all listed in the report)"))

    # ── 4. Apply ──────────────────────────────────────────────────────────
    heading("4/5  Applying changes" + (" (DRY RUN)" if args.dry_run else ""))
    if writes and not args.dry_run and not args.yes:
        if can_prompt():
            for o in ops:
                if o.action in ("create", "update", "replace"):
                    log(f"    {o.action:<7} {o.record.rtype:<5} {o.record.domain} → {o.record.value}"
                        + (C.dim(f"  ({o.reason})") if o.reason and o.reason != "new" else ""))
            log()
            if not ask_yes_no(f"  Write {writes} change(s) to UniFi site '{site.get('name')}'?"):
                log("  Cancelled - nothing was written. The report below shows the plan.")
                args.dry_run = True
        else:
            err("Not writing: there's no terminal to confirm on.", "Add --yes to write without confirmation.")
            args.dry_run = True
    if not writes:
        log("  Nothing to write - " + ("the records that differ were skipped." if pc["skip"]
                                       else "UniFi already has every imported record."))
    t = time.perf_counter()
    abort_reason = execute(ops, client, site["id"], args.ttl, args.dry_run)
    phases["apply changes"] = time.perf_counter() - t

    # ── 5. Report ─────────────────────────────────────────────────────────
    heading("5/5  Report")
    data = report(args, settings, parse, existing_all, ops, client, site, phases, t_start, started_at,
                  resolver, abort_reason, client_problem)
    for path, kind in ((args.report_json, "json"), (args.report_csv, "csv")):
        if not path:
            continue
        try:
            with open(path, "w", newline="" if kind == "csv" else None, encoding="utf-8") as fh:
                if kind == "json":
                    json.dump(data, fh, indent=2)
                else:
                    w = csv.DictWriter(fh, fieldnames=list(data["records"][0].keys()))
                    w.writeheader()
                    w.writerows(data["records"])
            log(f"  {kind.upper()} report saved to {path}")
        except OSError as e:
            err(f"Couldn't write the {kind.upper()} report to {path}: {e.strerror or e}")
    if abort_reason and abort_reason.startswith("stopped by user"):
        return EXIT_ABORT
    return EXIT_PARTIAL if any(o.outcome in ("failed", "aborted") for o in ops) else EXIT_OK


def entrypoint() -> None:
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        if WRITES_DONE:
            msg = (f"\n  Stopped by user after {WRITES_DONE} record(s) were written; those stay on UniFi. "
                   f"Run the import again to finish - written records will show as unchanged.")
        else:
            msg = "\n  Stopped by user - nothing was changed on UniFi."
        print(C.yellow(msg), file=sys.stderr)
        if BACKUP_FILES:
            print(C.yellow("  Backup of the records as they were before this run: " + ", ".join(BACKUP_FILES)),
                  file=sys.stderr)
        sys.exit(EXIT_ABORT)
    except BrokenPipeError:
        sys.exit(EXIT_OK)


if __name__ == "__main__":
    entrypoint()
