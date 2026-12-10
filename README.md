<div align="center">

# 🌐 unifi-bulk-import-dns-records

**Bulk-import local DNS records into UniFi Network: paste them, load a CSV, or migrate straight from Pi-hole.**

[![Tests](https://github.com/ehbush/unifi-bulk-import-dns-records/actions/workflows/tests.yml/badge.svg)](https://github.com/ehbush/unifi-bulk-import-dns-records/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

---

`unifi_import_dns.py` is a single-file command-line tool that adds **A**, **AAAA** and **CNAME** records to a UniFi site's local DNS, using the official [UniFi Network Integration API](https://developer.ui.com/network/).

It's made for the moment you have a pile of hostnames to move: a Pi-hole you're retiring, a spreadsheet of devices, or a hosts file. It doesn't fire them blindly at the API. Instead it:

- 🔍 **Checks first.** It reads every DNS record already on the site and works out what's new, identical, or different.
- 🤝 **Asks about differences.** For a different IP, a disabled record, or a CNAME clashing with an A record, it shows both sides and lets you skip, overwrite, or add alongside. It never deletes anything unless you choose to.
- 👀 **Shows the plan.** You confirm the full list of changes before anything is written, or use `--dry-run` to just look.
- 📊 **Reports everything.** Timings, a result for every record, totals per record type, per top-level domain and per parent domain, API latency, and every error with a suggested fix. The report can also be saved as JSON or CSV.
- 🔐 **Keeps your API key out of Git.** Environment variables, a private config file, or a hidden prompt; never a hard-coded value.
- 🧰 **Needs nothing extra.** Pure Python standard library, so it runs on any machine with Python 3.8+, including a Raspberry Pi.

## Contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Connecting to UniFi (API key & credentials)](#connecting-to-unifi-api-key--credentials)
- [Giving it records](#giving-it-records)
  - [Accepted formats](#accepted-formats)
  - [CSV files](#csv-files)
  - [Importing from Pi-hole](#importing-from-pi-hole)
- [When a record already exists](#when-a-record-already-exists)
- [The report](#the-report)
- [Command reference](#command-reference)
- [Exit codes](#exit-codes)
- [Troubleshooting](#troubleshooting)
- [Automation](#automation)
- [FAQ](#faq)
- [Development](#development)
- [License](#license)

## How it works

```mermaid
flowchart LR
    A["📋 Records<br/>paste · CSV · stdin · Pi-hole"] --> B["1 · Parse & validate<br/>dedupe, catch conflicts"]
    B --> C["2 · Read UniFi<br/>all existing DNS records"]
    C --> D{"3 · Compare"}
    D -->|identical| E["unchanged"]
    D -->|new| F["create"]
    D -->|different| G["❓ ask you<br/>skip · overwrite · add"]
    F --> H["4 · Confirm plan<br/>& write"]
    G --> H
    E --> I["5 · Report<br/>screen · JSON · CSV"]
    H --> I
```

All questions are asked **before** the first write, so you can walk away once you've confirmed the plan.

## Requirements

| | |
|---|---|
| **UniFi** | A UniFi console running a Network version whose Integration API includes **DNS Policies** (`/v1/sites/{siteId}/dns/policies`). Built against the API as documented for UniFi Network 10.1. If you get *"doesn't offer DNS policies"*, update the Network application. |
| **API key** | Created in UniFi Network under **Settings › Control Plane › Integrations** (older versions: *Settings › Integrations*). |
| **Python** | 3.8 or newer. No packages to install. 3.11+ reads Pi-hole v6 backups with the built-in TOML parser; older versions use a small built-in fallback. |
| **Network** | The machine running the script must reach the console's address (usually `https://192.168.1.1`). |

## Installation

Download the one file:

```bash
curl -LO https://raw.githubusercontent.com/ehbush/unifi-bulk-import-dns-records/main/unifi_import_dns.py
chmod +x unifi_import_dns.py
```

…or clone the repository to get the examples and tests too:

```bash
git clone https://github.com/ehbush/unifi-bulk-import-dns-records.git
cd unifi-bulk-import-dns-records
```

On Windows, run it as `python unifi_import_dns.py …`.

## Quick start

```bash
# 1. Save your console address and API key once (tests the connection, stores them privately)
./unifi_import_dns.py --setup

# 2. Paste your records, look at the plan, and confirm
./unifi_import_dns.py

# …or use a file, previewing first
./unifi_import_dns.py -i examples/records.csv --dry-run
./unifi_import_dns.py -i examples/records.csv

# …or migrate a Pi-hole Teleporter backup
./unifi_import_dns.py --pihole pi-hole_backup.zip
```

Running it a second time is safe: every record that's already there shows as **unchanged**.

## Connecting to UniFi (API key & credentials)

### Creating an API key

1. Open UniFi Network → **Settings › Control Plane › Integrations**.
2. Create a new API key, give it a name such as `dns-import`, and copy it. It's shown only once.
3. Treat it like a password: it can change your network configuration.

### Where the script looks for settings

Each setting is taken from the **first** place it's found:

| Priority | Source | URL | API key | Site | TLS |
|:---:|---|---|---|---|---|
| 1 | **Command-line flags** | `--url` | `--api-key-file FILE` | `--site` | `--insecure`, `--ca-file` |
| 2 | **Environment variables** | `UNIFI_URL` | `UNIFI_API_KEY` | `UNIFI_SITE` | `UNIFI_INSECURE`, `UNIFI_CA_FILE` |
| 3 | **Config file** | `UNIFI_URL=` | `UNIFI_API_KEY=` | `UNIFI_SITE=` | `UNIFI_INSECURE=`, `UNIFI_CA_FILE=` |
| 4 | **Prompt** (if in a terminal) | asked | asked, **input hidden** | `default` | – |

The config file is the first of these that exists:

1. the file given with `--config FILE`
2. `.env` in the current directory
3. `~/.config/unifi-bulk-import-dns-records/config.env` (Windows: `%APPDATA%\unifi-bulk-import-dns-records\config.env`)

Use `--no-config` to ignore 2 and 3.

### Recommended: `--setup`

```bash
./unifi_import_dns.py --setup
```

This asks for the URL, the API key (typed hidden), the site, and whether to skip certificate checks. It **tests the connection** and then writes the config file with permissions `600` (readable only by you). Press Enter at any question to keep the saved value. You can run it again at any time to change settings or rotate the key.

If you didn't run `--setup` and the script has to prompt you, it offers to save what you typed once the connection works.

### Other ways

```bash
# Environment variables (good for cron, CI, containers)
export UNIFI_URL="https://192.168.1.1"
export UNIFI_API_KEY="…"          # tip: load it from a password manager rather than typing it
./unifi_import_dns.py -i records.csv

# Key in a file (works with Docker/Kubernetes secrets and password-manager CLIs)
./unifi_import_dns.py -u https://192.168.1.1 --api-key-file ~/.secrets/unifi-key -i records.csv
```

A template is in [`config.example.env`](config.example.env).

> [!WARNING]
> `--api-key KEY` still works for compatibility, but the key then ends up in your shell history and is visible to other users in the process list. The script warns when you use it. Prefer any of the options above.

### How the key is protected

- It's **never printed**. Output shows only the last four characters (`••••••••7f3c`) and where the key came from.
- It's **never written to the JSON/CSV reports**.
- Config files are created with mode `600`, and the script **warns if a config file holding a key can be read by others**.
- `.gitignore` excludes `.env`, `config.env` and `*.env` files (except the example), so a key can't be committed by accident.

### TLS certificates

UniFi consoles use a **self-signed certificate** out of the box, so a plain run will stop with *"TLS certificate check failed"*. Choose one:

| Option | When |
|---|---|
| `--insecure` / `UNIFI_INSECURE=true` | Simplest. The connection is still encrypted, but the certificate isn't checked. Fine on a trusted LAN. |
| `--ca-file console.pem` / `UNIFI_CA_FILE` | Verify against the console's own certificate (export it from your browser). The hostname check is relaxed because consoles are usually reached by IP. |
| *(neither)* | Your console has a certificate from a public CA (e.g. a custom domain with Let's Encrypt). |

### Console types

| Setup | `--url` |
|---|---|
| UniFi OS console (UDM, UDM Pro/SE, UCG, UDR, UXG, Cloud Key Gen2+) | `https://192.168.1.1` (its IP) |
| Self-hosted UniFi Network Application | `https://HOST:8443`. If that 404s, try adding `--base-path /integration` |
| Already have the full API base URL | Paste it as-is, e.g. `https://192.168.1.1/proxy/network/integration/v1` |

With several sites, pick one with `--site` (name, internal reference or id). If the name is wrong, the error lists every site on the console.

## Giving it records

| How | Command | Notes |
|---|---|---|
| **Paste** (default) | `./unifi_import_dns.py` | Shows the accepted formats, then reads until **two empty lines**, a line with just **`.`**, or **Ctrl-D** (Windows: Ctrl-Z, Enter). |
| **File** | `-i records.csv` or `-i hosts.txt` | CSV or plain text; the format is detected. |
| **Pipe** | `cat hosts.txt \| ./unifi_import_dns.py` or `-i -` | On Linux and macOS, questions and confirmations still appear on your terminal. On Windows, piped runs need `--on-conflict` and `--yes`. |
| **Pi-hole backup** | `--pihole pi-hole_backup.zip` | See [Importing from Pi-hole](#importing-from-pi-hole). |

Check what will be read without connecting to UniFi:

```bash
./unifi_import_dns.py -i records.csv --parse-only
```

### Accepted formats

Every line is one entry. Mix formats freely. Blank lines and comments (`#` or `//`) are ignored.

| Style | Example | Result |
|---|---|---|
| hosts file | `192.168.1.10 nas.home.lan nas` | A records for **both** names |
| name, value | `nas.home.lan 192.168.1.10` | A |
| comma / semicolon / tab / `\|` / `->` separated | `printer.home.lan, 192.168.1.11` | A |
| IPv6 | `fd00::10 nas.home.lan` | AAAA |
| with TTL (seconds) | `nas.home.lan,192.168.1.10,600` | A, TTL 600 |
| explicit type | `A grafana.home.lan 192.168.1.30` | A |
| CNAME | `media.home.lan CNAME nas.home.lan` | CNAME media → nas |
| CNAME, several aliases | `CNAME a.home.lan b.home.lan nas.home.lan` | two CNAMEs → nas |
| two hostnames | `wiki.home.lan -> nas.home.lan` | CNAME (see the rule below) |
| BIND zone line | `media.home.lan. 300 IN CNAME nas.home.lan.` | CNAME, TTL 300 |
| disabled | `old-cam.home.lan 192.168.1.60 disabled` | created **disabled** in UniFi |

**How the type is worked out:**

- An **IPv4** address makes an **A** record; an **IPv6** address makes an **AAAA** record.
- **Two hostnames and no IP** make a **CNAME**, alias first and target second, but only when there are exactly two and at least one contains a dot. Otherwise the line is rejected rather than guessed; write `alias CNAME target` to be explicit.
- An explicit `A`, `AAAA` or `CNAME` always wins. If it doesn't match the value (e.g. `A x.lan fd00::1`), the line is rejected.

Hostnames are lower-cased and trailing dots removed. Records without a TTL get `--ttl` (default **300 s**).

**Rejected, and listed in the report:**

- malformed IPs (`999.1.1.1`)
- invalid hostnames
- wildcards (`*.example.com`)
- names longer than 127 characters (UniFi's limit)
- TTLs above 604,800 s
- a CNAME pointing at an IP or at itself
- MX/TXT/SRV and other unsupported types
- contradictions **within your own input**: two different CNAME targets for one name, or a CNAME and an A record for the same name. The first one wins.

Exact duplicates are imported once.

### CSV files

A header row makes the columns explicit. Get a starter file with:

```bash
./unifi_import_dns.py --template > records.csv
```

```csv
type,domain,value,ttl,enabled
A,nas.home.lan,192.168.1.10,300,true
A,printer.home.lan,192.168.1.11,,
AAAA,nas.home.lan,fd00::10,,
CNAME,media.home.lan,nas.home.lan,3600,
,router.home.lan,192.168.1.1,,
```

| Column | Required | Also recognised as | Meaning |
|---|:---:|---|---|
| `domain` | ✅ | `name`, `host`, `hostname`, `fqdn`, `alias` | The name to create |
| `value` | ✅ | `ip`, `ip_address`, `address`, `ipv4`, `ipv6`, `target`, `content`, `data` | IP address, or the CNAME target |
| `type` | | `record_type`, `kind` | `A`, `AAAA` or `CNAME`. Leave empty to detect from the value |
| `ttl` | | `ttl_seconds` | Seconds, 0–604800. Empty = `--ttl` |
| `enabled` | | `active`, `status` | `true`/`false`, `yes`/`no`, `1`/`0`. Empty = enabled |
| `comment` | | `note`, `description`, `id` | Ignored |

Column order doesn't matter, headers are case-insensitive, and Excel's UTF-8 BOM is handled. Commas, semicolons and tabs all work as delimiters. Unknown columns are ignored with a warning. CSVs **without** a header row are read like the free-form lines above.

More samples: [`examples/records.csv`](examples/records.csv) and [`examples/records.txt`](examples/records.txt).

### Importing from Pi-hole

Export a backup in Pi-hole under **Settings › Teleporter › Export**, then:

```bash
./unifi_import_dns.py --pihole pi-hole_backup.zip --dry-run
```

| Pi-hole | File in the backup | What's imported |
|---|---|---|
| **v6** (`.zip`) | `etc/pihole/pihole.toml` | `dns.hosts` (local DNS records) and `dns.cnameRecords` (local CNAMEs, including their TTL) |
| **v5** (`.tar.gz`) | `custom.list` | Local DNS records |
| **v5** | `dnsmasq.d/05-pihole-custom-cname.conf` | Local CNAME records (`cname=alias[,alias…],target[,ttl]`) |
| either | any other `*.conf` | `host-record=` and `cname=` lines |

`--pihole` also accepts an **extracted** backup folder or a single `custom.list` / `pihole.toml` / `.conf` file. Archives are read in memory; nothing is extracted to disk.

**Not imported:**

- dnsmasq `address=/…/` wildcard rules, `server=` and `local=` forwarding rules. These are listed in the report so you can recreate them by hand; UniFi has a *Forward Domain* DNS policy for the forwarding ones.
- Pi-hole DHCP reservations (`dhcp.hosts`). Those belong in UniFi's own DHCP settings.

## When a record already exists

Before writing, the script compares every input record with what's on the site:

| Situation | Example | What happens |
|---|---|---|
| Same name, type and value | `nas → 192.168.1.10` on both | **unchanged**: nothing is sent |
| Name not on UniFi | | **create** |
| Same name, **another value** on UniFi | you: `printer → .11`, UniFi: `printer → .99` | ❓ skip / **overwrite** (update in place) / **add** alongside (two A records = round-robin) |
| Same value, but **disabled** on UniFi, or enabled there but disabled in your input | | ❓ skip / overwrite |
| Same value, **TTL differs** (only if you gave a TTL, or with `--compare-ttl`) | | ❓ skip / overwrite |
| **CNAME vs A/AAAA** on the same name (DNS allows only one) | you: `media CNAME nas`, UniFi: `media A .10` | ❓ skip / overwrite = **delete** the old record, then create the new one |
| Extra values on UniFi you didn't mention | UniFi has two IPs, you give one | Left alone, with a warning. Never deleted |

**Answering a question:**

| Key | Meaning |
|---|---|
| `s` / `o` / `a` | skip / overwrite / add, for this record |
| `S` / `O` / `A` | the same answer for **every remaining conflict of this kind** |
| `!s` / `!o` / `!a` | the same answer for **every remaining conflict of any kind** |
| `q` | quit. Nothing has been written yet at this stage |

For unattended runs choose a policy up front with `--on-conflict skip|overwrite|add`. When there's no terminal to ask on, conflicts are **skipped**, and writing requires `--yes`.

## The report

Every run ends with:

| Section | Contents |
|---|---|
| **Run summary** | Start/end time, total duration and time per phase, live vs dry run, conflict policy, API address, site, masked key and its source, TLS mode |
| **Input** | Source and detected format, entries read, valid records by type, disabled records, records with their own TTL, duplicates, every invalid or unsupported entry with its file and line |
| **UniFi before import** | Existing records on the site by type |
| **Results by outcome** | created / updated / replaced / unchanged / skipped / failed / not attempted, with percentages, and what happened to each kind of conflict |
| **Results by record type** | The same, split into A / AAAA / CNAME |
| **Per top-level domain** | e.g. `lan`, `arpa`, `com`: totals, types, written / unchanged / skipped / failed |
| **Per parent domain** | e.g. `home.lan`, `example.com`: same columns |
| **Per-record detail** | Every record: outcome, type, name, value, TTL, enabled, the time it was written (to the millisecond), API time in ms, and notes such as `was 192.168.1.99` or the API's error message |
| **Timing & API statistics** | Calls by method and HTTP status, time waiting on the API, latency min/median/mean/p95/max, per-record write times, throughput, the five slowest records |
| **Errors** | Every failure in full |

Save it with `--report-json report.json` (everything, machine-readable) and/or `--report-csv report.csv` (one row per record, opens in Excel).

<details>
<summary><b>Example output</b> (click to expand; recorded against the bundled test server, so timings are tiny)</summary>

```text
unifi-bulk-import-dns-records 1.0.0  •  2026-12-10T05:26:15.201+00:00

━━ 1/5  Reading records ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Format: CSV with header (file examples/records.csv)
  • file examples/records.csv  (8 records)
  8 records to import (5 A, 1 AAAA, 2 CNAME)

━━ 2/5  Reading existing UniFi DNS records ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  API:  http://127.0.0.1:8443/proxy/network/integration
  Key:  ••••••••7f3c  from environment variable UNIFI_API_KEY
  Site: Default (88f7af54-98f8-306a-a1c7-c9349722b1f6)
  4 DNS records on UniFi now: 4 A

━━ 3/5  Comparing with UniFi ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Planned action                               Records
  ───────────────────────────────────────────  ───────
  create (new)                                       5
  update (overwrite existing)                        1
  replace (delete clashing type, then create)        1
  unchanged (already identical)                      1
  skip                                               0

━━ 4/5  Applying changes ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  [1/7] ✓ CREATE  AAAA  nas.home.lan → fd00::10  1 ms
  [2/7] ✓ UPDATE  A     printer.home.lan → 192.168.1.11  1 ms
  [3/7] ✓ CREATE  A     hass.home.lan → 192.168.1.21  1 ms
  [4/7] ✓ CREATE  CNAME ha.home.lan → hass.home.lan  1 ms
  [5/7] ✓ REPLACE CNAME media.home.lan → nas.home.lan  1 ms
  [6/7] ✓ CREATE  A     old-cam.home.lan → 192.168.1.60  1 ms
  [7/7] ✓ CREATE  A     router.home.lan → 192.168.1.1  1 ms

━━ RESULTS BY OUTCOME ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Outcome    Records  Share
  ─────────  ───────  ─────
  created          5  62.5%
  updated          1  12.5%
  replaced         1  12.5%
  unchanged        1  12.5%
  TOTAL            8   100%

  Conflicts found:
    • different IP / target: 1  →  updated 1
    • CNAME vs A/AAAA on the same name: 1  →  replaced 1

━━ RECORDS PER PARENT DOMAIN (last two labels) ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Name      Total  A  AAAA  CNAME  Written  Unchanged  Skipped  Failed
  ────────  ─────  ─  ────  ─────  ───────  ─────────  ───────  ──────
  home.lan      8  5     1      2        7          1        0       0

━━ PER-RECORD DETAIL ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  #  Outcome    Type   Hostname          Value          TTL    On          Time  API ms  Notes
  ─  ─────────  ─────  ────────────────  ─────────────  ────  ───  ────────────  ──────  ───────────────────────────
  1  created    CNAME  ha.home.lan       hass.home.lan  3600  yes  05:26:15.214       1  new
  2  created    A      hass.home.lan     192.168.1.21   300   yes  05:26:15.213       1  new
  3  created    AAAA   nas.home.lan      fd00::10       300   yes  05:26:15.212       1  new
  4  created    A      old-cam.home.lan  192.168.1.60   300    no  05:26:15.216       1  new
  5  created    A      router.home.lan   192.168.1.1    300   yes  05:26:15.217       1  new
  6  updated    A      printer.home.lan  192.168.1.11   300   yes  05:26:15.213       1  was 192.168.1.99
  7  replaced   CNAME  media.home.lan    nas.home.lan   300   yes  05:26:15.215       1  replaces UniFi A
  8  unchanged  A      nas.home.lan      192.168.1.10   300   yes             -       -  already on UniFi, identical

━━ TIMING & API STATISTICS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Metric                             Value
  ─────────────────────────────────  ──────────────────────────────
  API calls made                     10
    by method                        GET 2, POST 6, PUT 1, DELETE 1
    by HTTP status                   200 ×4, 201 ×6
  Latency min / median / mean        1 / 1 / 1 ms
  Write attempts                     7
  Write throughput                   1144.86 records/s

━━ DONE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  8 records processed in 15.6 ms: 5 created, 1 updated, 1 replaced, 1 unchanged, 0 skipped, 0 failed
  Running the same import again should now report every record as unchanged.
```

Some sections are trimmed here; a real run prints all of them.

</details>

## Command reference

```text
unifi_import_dns.py [input] [connection] [behaviour] [output]
```

**Input** (choose one; default = paste, or stdin when piped)

| Option | |
|---|---|
| `-i`, `--input FILE` | CSV or text list of records; `-` reads stdin |
| `--pihole BACKUP` | Pi-hole Teleporter backup (`.zip`/`.tar.gz`), extracted folder, or `custom.list` / `pihole.toml` / `.conf` |
| `--template` | Print an example CSV and exit |
| `--setup` | Save URL, API key and site to the config file (tests the connection), then exit |

**UniFi connection**

| Option | Env / config key | |
|---|---|---|
| `-u`, `--url URL` | `UNIFI_URL` | Console address, e.g. `https://192.168.1.1` |
| `-s`, `--site SITE` | `UNIFI_SITE` | Site name, internal reference or id (default `default`) |
| `--api-key-file FILE` | `UNIFI_API_KEY` | Read the API key from a file (env/config hold the key itself) |
| `--config FILE` | | Use this config file |
| `--no-config` | | Don't read `./.env` or the user config file |
| `--insecure` | `UNIFI_INSECURE` | Don't verify the TLS certificate |
| `--ca-file FILE` | `UNIFI_CA_FILE` | Verify TLS against this certificate |
| `--base-path PATH` | `UNIFI_BASE_PATH` | API path after the URL (default `/proxy/network/integration`) |
| `--timeout SEC` | | HTTP timeout (default 20) |
| `--retries N` | | Retries for timeouts, dropped connections, HTTP 429 and 5xx, with back-off (default 3) |
| `--delay SEC` | | Pause after each API call (default 0) |

**Import behaviour**

| Option | |
|---|---|
| `--ttl SEC` | TTL for records that don't give one (default 300, max 604800) |
| `--compare-ttl` | Also treat a TTL different from `--ttl` as a conflict |
| `--on-conflict MODE` | `prompt` (default), `skip`, `overwrite` or `add` |
| `--types LIST` | Only these types, e.g. `A,AAAA` (default `A,AAAA,CNAME`) |
| `--include REGEX` / `--exclude REGEX` | Only / never import hostnames matching (case-insensitive) |
| `-n`, `--dry-run` | Do everything except write |
| `-y`, `--yes` | Don't ask for the final confirmation |
| `--non-interactive` | Never prompt (cron/CI). Conflicts follow `--on-conflict`; `prompt` becomes `skip` |
| `--parse-only` | Only read and list the input. Doesn't connect to UniFi |

**Output**

| Option | |
|---|---|
| `--report-json FILE` | Save the full report as JSON |
| `--report-csv FILE` | Save per-record results as CSV |
| `--no-color` | Plain output (also honours the `NO_COLOR` environment variable, and turns off automatically when not on a terminal) |
| `-v`, `--verbose` | Show every API call with status and time |
| `--version` | Print the version |

## Exit codes

| Code | Meaning |
|:---:|---|
| `0` | Success, including dry runs and runs where nothing needed changing |
| `1` | No usable records in the input |
| `2` | Input problem (file missing or unreadable, bad archive) or invalid command-line option |
| `3` | UniFi problem: can't connect, TLS, key rejected, site or endpoint not found |
| `4` | Finished, but some records failed or weren't attempted. See the *Errors* section |
| `5` | Configuration problem: missing URL/key, unreadable config or key file |
| `130` | Stopped by you (`q` at a question, or Ctrl-C) |

## Troubleshooting

Every error comes with a hint (`→ …`) under it. The common ones:

| Message | Cause | Fix |
|---|---|---|
| `TLS certificate check failed` | The console's certificate is self-signed | `--insecure`, or `--ca-file` with the console's certificate |
| `doesn't seem to speak HTTPS` | `https://` sent to a plain-HTTP port | Check the port; use `http://` only if the server really is HTTP |
| `connection refused by …` | Nothing listening on that address/port | UniFi OS consoles: port 443. Self-hosted Network Application: 8443 |
| `couldn't resolve host name` | Typo, or DNS can't find the console | Use the console's IP address |
| `no answer from … within 20 s` | Firewall, VLAN or VPN in the way, or console busy | Check you can open the console in a browser from this machine; raise `--timeout` |
| `HTTP 401` | Key wrong, revoked or from another console. The message names where the key came from | Create a new key; run `--setup` again |
| `HTTP 403` | The key's account can't change this site | Use a key from an admin account |
| `Integration API wasn't found` (404) | Wrong URL or base path | Use just `https://IP`; for self-hosted try `--base-path /integration` |
| `doesn't offer DNS policies` (404) | Network application too old | Update UniFi Network |
| `expected JSON … got text/html` | The URL reaches a web page (often a login page), not the API | Fix `--url` / `--base-path` |
| `site 'x' not found` | Site name doesn't match | Use one of the sites listed under the error |
| `missing UniFi URL and API key` | Nothing configured and no terminal to ask on | `--setup`, or set `UNIFI_URL` / `UNIFI_API_KEY` |
| `… is readable by other users` | Config file permissions too open | `chmod 600` the file named in the warning |
| `is an archive … use --pihole` | Backup passed to `-i` | Use `--pihole FILE` |
| `HTTP 400: …` on one record | UniFi rejected that record; its reason is shown | Fix that entry; the rest of the import continues |
| `stopped after 3 connection/server failures in a row` | The console went away mid-import | Fix connectivity and run again; finished records show as unchanged |

Add `-v` to see every request and response code.

## Automation

The script never prompts when you pass `--non-interactive` (or when there's no terminal), so it works in cron, CI, or a Home Assistant `shell_command`:

```bash
# /etc/cron.d/unifi-dns: sync a hosts file every night at 03:15
# Settings come from the root user's ~/.config/unifi-bulk-import-dns-records/config.env
15 3 * * * root /opt/unifi-bulk-import-dns-records/unifi_import_dns.py \
  -i /srv/dns/hosts.txt --non-interactive --yes --on-conflict overwrite \
  --report-json /var/log/unifi-dns-last.json > /var/log/unifi-dns.log 2>&1
```

Use the [exit code](#exit-codes) to alert on problems: `4` means some records failed.

## FAQ

<details>
<summary><b>Will it delete or change records I didn't ask about?</b></summary>

No. Records that aren't in your input are never touched. The only deletion is when you choose **overwrite** for a CNAME-vs-A clash on a name that *is* in your input, and that's shown in the plan before you confirm.
</details>

<details>
<summary><b>Is it safe to run more than once?</b></summary>

Yes. Identical records are detected and skipped, so a second run reports everything as *unchanged*. This also makes it easy to finish an interrupted import: just run it again.
</details>

<details>
<summary><b>What if I press Ctrl-C halfway?</b></summary>

The script stops cleanly and still prints the report. It shows what was written, what wasn't attempted, and the one record that was in flight and may or may not have been saved. Run it again to finish.
</details>

<details>
<summary><b>Can it import MX, TXT, SRV or forward-domain records?</b></summary>

Not at the moment; it focuses on the host records people actually migrate. Such entries are listed in the report as unsupported. The UniFi API supports them, so they'd be a reasonable addition. Issues and pull requests are welcome.
</details>

<details>
<summary><b>Does it support wildcard records?</b></summary>

No. UniFi DNS records are for exact names, so wildcards (`*.example.com`, or dnsmasq `address=/example.com/…`) are reported and skipped.
</details>

<details>
<summary><b>Multiple sites?</b></summary>

One site per run. Use `--site`, or a separate config file per site with `--config`.
</details>

<details>
<summary><b>Does my data leave my network?</b></summary>

No. The script only talks to the console URL you give it, and the API key stays on your machine.
</details>

## Development

```bash
python3 -m unittest discover -s tests -v
```

The suite uses only the standard library and runs on every push via GitHub Actions on Python 3.8–3.13. It covers:

- every input format, CSV headers and Pi-hole v5/v6 parsing (including the pre-3.11 TOML fallback)
- credential precedence and config file handling
- end-to-end runs against a mock UniFi API ([`tests/mock_unifi.py`](tests/mock_unifi.py)): pagination, each conflict choice, repeat runs, piped input
- the error paths: bad key, unknown site, old firmware, HTML pages, refused connections, unresolvable hosts, timeouts, retries on 503, per-record API errors, connections dropped mid-import, Ctrl-C mid-import, self-signed / `--insecure` / `--ca-file` TLS, and plain HTTP on an HTTPS URL

To try the script by hand without a real console:

```bash
python3 tests/mock_unifi.py 8765 &          # prints the test API key
UNIFI_URL=http://127.0.0.1:8765 UNIFI_API_KEY=testkey-0123456789abcdef \
  ./unifi_import_dns.py -i examples/records.csv --no-config
```

## License

[MIT](LICENSE) © ehbush

*Not affiliated with or endorsed by Ubiquiti Inc. or Pi-hole LLC. UniFi is a trademark of Ubiquiti Inc.*
