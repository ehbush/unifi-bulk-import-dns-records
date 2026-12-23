<div align="center">

# 🌐 unifi-bulk-import-dns-records

**Bulk-import local DNS records into UniFi Network: paste them, load a CSV, or migrate straight from Pi-hole.**

[![Tests](https://github.com/ehbush/unifi-bulk-import-dns-records/actions/workflows/tests.yml/badge.svg)](https://github.com/ehbush/unifi-bulk-import-dns-records/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

</div>

---

`unifi_bulk_import_dns.py` is a single-file tool that adds **A**, **AAAA** and **CNAME** records to a UniFi site's local DNS, using the official [UniFi Network API](https://developer.ui.com/network/). Use it to move a Pi-hole's local DNS, a spreadsheet of devices, or a hosts file into UniFi in one go.

- 🔍 **Checks first:** reads the records already on UniFi, including those set on client devices, and works out what's new, identical or different.
- 🤝 **Asks about differences:** for each conflict you choose skip, overwrite or add alongside. Nothing is deleted unless you choose to.
- 💾 **Backs up first:** saves the site's existing records before changing anything, so an import can be undone.
- 📊 **Reports everything:** per-record results, timings and totals per type and domain, with JSON/CSV export.
- 🧰 **Needs nothing extra:** pure Python standard library (3.8+).

## Contents

[Quick start](#quick-start) · [Connecting to UniFi](#connecting-to-unifi) · [Giving it records](#giving-it-records) · [Existing records](#when-a-record-already-exists) · [Backups & undo](#backups--undo) · [The report](#the-report) · [Options](#options) · [Troubleshooting](#troubleshooting) · [FAQ](#faq) · [Development](#development)

## How it works

```mermaid
flowchart LR
    A["📋 Records<br/>paste · CSV · stdin · Pi-hole"] --> B["Parse & validate"]
    B --> C["Read UniFi<br/>+ save a backup"]
    C --> D{"Compare"}
    D -->|identical| E["unchanged"]
    D -->|new| F["create"]
    D -->|different| G["❓ ask you"]
    F --> H["Confirm plan<br/>& write"]
    G --> H
    E --> I["Report"]
    H --> I
```

All questions are asked **before** the first write, so you can walk away once you've confirmed the plan.

## Quick start

You need Python 3.8+, a UniFi console whose Network application includes DNS policies in its API (built against UniFi Network 10.1), and a machine that can reach the console.

```bash
# Download the script (or git clone the repo for the examples and tests)
curl -LO https://raw.githubusercontent.com/ehbush/unifi-bulk-import-dns-records/main/unifi_bulk_import_dns.py
chmod +x unifi_bulk_import_dns.py

# 1. Save your console address and API key once (tests the connection, stores them privately)
./unifi_bulk_import_dns.py --setup

# 2. Import: paste records interactively…
./unifi_bulk_import_dns.py

#    …or from a file (preview first with --dry-run)…
./unifi_bulk_import_dns.py -i records.csv --dry-run
./unifi_bulk_import_dns.py -i records.csv

#    …or from a Pi-hole Teleporter backup
./unifi_bulk_import_dns.py --pihole pi-hole_backup.zip
```

On Windows, run it as `python unifi_bulk_import_dns.py …`. Running an import twice is safe: the second run reports everything as *unchanged*.

## Connecting to UniFi

**Create an API key** in UniFi Network under **Settings › Control Plane › Integrations** (older versions: *Settings › Integrations*). It's shown once; treat it like a password.

**Run `--setup` once.** It asks for the console URL, the API key (typed hidden), the site, and whether to skip certificate checks. Then it tests the connection and saves everything to `~/.config/unifi-bulk-import-dns-records/config.env` (Windows: `%APPDATA%\…`), readable only by you. Run it again any time to change settings or rotate the key.

**Or provide settings another way.** The first match wins:

1. Command-line flags: `--url`, `--site`, `--api-key-file FILE`
2. Environment variables: `UNIFI_URL`, `UNIFI_API_KEY`, `UNIFI_SITE`, `UNIFI_INSECURE`, `UNIFI_CA_FILE`
3. A config file with the same keys: `--config FILE`, else `./.env`, else the `--setup` file. See [`config.example.env`](config.example.env)
4. A prompt, if you're at a terminal. It offers to save what you type.

The key is never printed (only its last four characters) and never written to reports. The script warns if a config file holding it is readable by others. Avoid `--api-key KEY`: it still works, but it leaves the key in your shell history.

**Certificates.** Consoles use a self-signed certificate, so pass `--insecure` (or `UNIFI_INSECURE=true`). The connection is still encrypted; only the certificate check is skipped. Alternatively, pass `--ca-file` with the console's certificate to verify it.

**URL.** For UniFi OS consoles (UDM, UCG, UDR, UXG, Cloud Key Gen2+), use `https://<console-ip>`. For a self-hosted Network Application, use `https://host:8443`, adding `--base-path /integration` if that gives a 404. With several sites, pick one with `--site`.

## Giving it records

| How | Command |
|---|---|
| **Paste** (default) | `./unifi_bulk_import_dns.py`. Finish with two empty lines, a line with just `.`, or Ctrl-D |
| **File** | `-i records.csv` or `-i hosts.txt` |
| **Pipe** | `cat hosts.txt \| ./unifi_bulk_import_dns.py`. On Linux/macOS, questions still appear on your terminal |
| **Pi-hole** | `--pihole backup.zip` (see [below](#from-pi-hole)) |

Use `--parse-only` to check what will be read without connecting to UniFi.

### Formats

One record per line, in any mix of these styles. Blank lines and `#` comments are ignored.

```text
192.168.1.10  nas.home.lan nas            # hosts-file style: IP, then one or more names
printer.home.lan, 192.168.1.11, 600       # name, value[, TTL]; commas, spaces, tabs, ; | or ->
fd00::10 nas.home.lan                     # IPv6 → AAAA
media.home.lan CNAME nas.home.lan         # CNAME: alias, then target
A grafana.home.lan 192.168.1.30           # explicit type
old-cam.home.lan 192.168.1.60 disabled    # created disabled in UniFi
wiki.home.lan. 300 IN CNAME nas.home.lan.    # BIND zone-file lines work too
```

The record type comes from the value (IPv4 → A, IPv6 → AAAA). Two hostnames without an IP make a CNAME. For anything ambiguous, write the type explicitly. Invalid lines, wildcards, unsupported types (MX, TXT…) and contradictions within your input are skipped and listed in the report with the reason.

### CSV

Run `./unifi_bulk_import_dns.py --template > records.csv` for a starter file:

```csv
type,domain,value,ttl,enabled
A,nas.home.lan,192.168.1.10,300,true
A,printer.home.lan,192.168.1.11,auto,
AAAA,nas.home.lan,fd00::10,,
CNAME,media.home.lan,nas.home.lan,3600,
,router.home.lan,192.168.1.1,,
```

`domain` and `value` are required. `type` (detected if empty), `ttl` and `enabled` (default true) are optional. Common alternative headers like `hostname`, `ip` and `target` are recognised, column order doesn't matter, and extra columns are ignored. More samples: [`examples/`](examples).

**TTL.** By default, records get UniFi's **auto** TTL, the same as adding one by hand. Set a fixed TTL with `--ttl 300`, or per record.

### From Pi-hole

Export a backup in Pi-hole (**Settings › Teleporter › Export**), then run `./unifi_bulk_import_dns.py --pihole backup.zip --dry-run`.

- **What's imported:** local DNS and CNAME records from **v6** (`.zip`, `pihole.toml`) and **v5** (`.tar.gz`, `custom.list` and the CNAME `.conf`). An extracted folder or a single file also works.
- **What isn't imported:** dnsmasq wildcard and forwarding rules. They're listed in the report so you can recreate them in UniFi.
- **DHCP reservations** aren't DNS records, so they belong in UniFi's DHCP settings instead.

## When a record already exists

| Situation | What happens |
|---|---|
| Same name, type and value | **Unchanged.** Nothing is sent |
| Same name and type, **different value** | You choose: skip / overwrite / add alongside (two A records = round-robin) |
| Same value, but **disabled**, or a different TTL you specified | You choose: skip / overwrite |
| **CNAME vs A/AAAA** on one name | You choose: skip / overwrite (deletes the old record, then creates the new one) |
| Name is **set on a client device** | Same address: **unchanged**. Anything else: **skipped**, naming the client. See [below](#records-set-on-client-devices) |
| Records on UniFi that aren't in your input | Never touched |

At a question, answer `s`, `o` or `a` for this record. Upper-case (`S`/`O`/`A`) applies the answer to all remaining conflicts of that kind, `!s`/`!o`/`!a` applies it to every remaining conflict, and `q` quits; nothing has been written at that point. For unattended runs, set the answer up front with `--on-conflict skip|overwrite|add` and confirm with `--yes`.

### Records set on client devices

UniFi keeps local DNS records in two places. Its DNS list shows both, but the official API only returns the first:

| | Where you set it | This tool |
|---|---|---|
| **Standalone record** | UniFi's DNS records list, or the API | Reads and writes |
| **Client record** | A client's settings: *Fixed IP Address* › *Local DNS Record* | Reads only |

If your input has a name that's already set on a client, a second record would contradict it, so the import skips it whatever `--on-conflict` says. Change it in that client's settings, or switch off its *Local DNS Record* and import again. An AAAA record for a client's IPv4 name is fine and is created as usual.

Client records are read from an older UniFi API that Ubiquiti doesn't document, using the same API key. If that fails, you get a warning, the report says `NOT CHECKED`, and the import continues without this check.

## Backups & undo

Before anything is asked or written, the script saves the site's current records to `unifi-dns-backups/`:

- a **`.json`** file with exactly what the DNS API returned (every record type), plus a list of the records set on clients
- a **`.csv`** file in this tool's import format (standalone records only, since the import never changes client records)

A backup is taken on every run, including dry runs and runs that fail or are stopped. Its location is shown at the end, whatever the outcome. If it can't be saved, the script stops before changing anything. Use `--backup-dir` or `--no-backup` to change this.

**To undo an import**, re-import that CSV:

```bash
./unifi_bulk_import_dns.py -i unifi-dns-backups/unifi-dns-backup_default_20261209-143012.csv --on-conflict overwrite
```

This restores every record the import **changed**. Records it **added** stay; delete those in UniFi using the *created* rows of the report.

## The report

Every run ends with:

- a run summary (timings, mode, site, key source, backup files)
- what was read from the input
- results by outcome, by record type, per top-level domain and per parent domain
- a line for **every record** with its outcome, TTL, write time and API time
- API latency statistics, and any errors in full

Save it with `--report-json` and/or `--report-csv`.

<details>
<summary><b>Example output</b> (from the bundled test server, so timings are tiny; some sections trimmed)</summary>

```text
━━ 2/5  Reading existing UniFi DNS records ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  API:  http://127.0.0.1:8443/proxy/network/integration
  Key:  ••••••••7f3c  from environment variable UNIFI_API_KEY
  Site: Default (88f7af54-98f8-306a-a1c7-c9349722b1f6)
  Backup: 4 existing records saved to unifi-dns-backups/unifi-dns-backup_default_20261210-055626.json (+ .csv)
  4 DNS records on UniFi now: 4 A

━━ 4/5  Applying changes ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  [1/7] ✓ CREATE  AAAA  nas.home.lan → fd00::10  1 ms
  [2/7] ✓ UPDATE  A     printer.home.lan → 192.168.1.11  1 ms
  [3/7] ✓ CREATE  A     hass.home.lan → 192.168.1.21  1 ms
  [4/7] ✓ CREATE  CNAME ha.home.lan → hass.home.lan  1 ms
  [5/7] ✓ REPLACE CNAME media.home.lan → nas.home.lan  2 ms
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

━━ PER-RECORD DETAIL ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  #  Outcome    Type   Hostname          Value          TTL    On          Time  API ms  Notes
  ─  ─────────  ─────  ────────────────  ─────────────  ────  ───  ────────────  ──────  ───────────────────────────
  1  created    CNAME  ha.home.lan       hass.home.lan  3600  yes  05:56:26.023       1  new
  2  created    A      hass.home.lan     192.168.1.21   auto  yes  05:56:26.022       1  new
  3  created    AAAA   nas.home.lan      fd00::10       auto  yes  05:56:26.020       1  new
  4  created    A      old-cam.home.lan  192.168.1.60   auto   no  05:56:26.027       1  new
  5  created    A      router.home.lan   192.168.1.1    auto  yes  05:56:26.028       1  new
  6  updated    A      printer.home.lan  192.168.1.11   auto  yes  05:56:26.021       1  was 192.168.1.99
  7  replaced   CNAME  media.home.lan    nas.home.lan   auto  yes  05:56:26.026       2  replaces UniFi A
  8  unchanged  A      nas.home.lan      192.168.1.10   auto  yes             -       -  already on UniFi, identical

━━ DONE ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  8 records processed in 21.3 ms: 5 created, 1 updated, 1 replaced, 1 unchanged, 0 skipped, 0 failed
  Running the same import again should now report every record as unchanged.
  Backup of the records that were on UniFi before this run:
    • unifi-dns-backups/unifi-dns-backup_default_20261210-055626.json
    • unifi-dns-backups/unifi-dns-backup_default_20261210-055626.csv
```

</details>

## Options

The ones you'll use most:

| Option | |
|---|---|
| `-i FILE` / `--pihole BACKUP` | Read records from a file, or from a Pi-hole backup (default: paste) |
| `-n`, `--dry-run` | Show what would happen, change nothing |
| `--on-conflict MODE` | `prompt` (default), `skip`, `overwrite` or `add` |
| `-y`, `--yes` | Don't ask for the final confirmation |
| `--ttl auto\|SEC` | TTL for records that don't give one (default `auto`) |
| `--insecure` | Accept the console's self-signed certificate |

<details>
<summary><b>All options</b></summary>

| Option | |
|---|---|
| **Input** | |
| `-i`, `--input FILE` | CSV or text list; `-` for stdin |
| `--pihole BACKUP` | Pi-hole Teleporter backup (`.zip`/`.tar.gz`), extracted folder, or `custom.list` / `pihole.toml` / `.conf` |
| `--template` | Print an example CSV and exit |
| `--setup` | Save connection settings (tests the connection), then exit |
| **Connection** | |
| `-u`, `--url URL` | Console address (`UNIFI_URL`) |
| `-s`, `--site SITE` | Site name, reference or id; default `default` (`UNIFI_SITE`) |
| `--api-key-file FILE` | Read the API key from a file (or use `UNIFI_API_KEY`) |
| `--config FILE` / `--no-config` | Use this config file / ignore config files |
| `--insecure` / `--ca-file FILE` | Skip / pin TLS certificate verification (`UNIFI_INSECURE` / `UNIFI_CA_FILE`) |
| `--base-path PATH` | API path after the URL; default `/proxy/network/integration` (`UNIFI_BASE_PATH`) |
| `--timeout SEC` / `--retries N` / `--delay SEC` | HTTP timeout (20), retries with back-off (3), pause between calls (0) |
| **Import behaviour** | |
| `--ttl auto\|SEC` | TTL for records that don't give one: `auto` (default) or seconds up to 604800 |
| `--compare-ttl` | Also treat a TTL different from `--ttl` as a conflict |
| `--on-conflict MODE` | `prompt`, `skip`, `overwrite` or `add` |
| `--types LIST` | Only these types, e.g. `A,AAAA` |
| `--include REGEX` / `--exclude REGEX` | Only / never import matching hostnames |
| `-n`, `--dry-run` | Change nothing |
| `-y`, `--yes` | Skip the final confirmation |
| `--non-interactive` | Never prompt (cron/CI); conflicts follow `--on-conflict`, and `prompt` becomes `skip` |
| `--parse-only` | Only read and list the input |
| **Output** | |
| `--backup-dir DIR` / `--no-backup` | Backup folder (default `./unifi-dns-backups`) / skip the backup |
| `--report-json FILE` / `--report-csv FILE` | Save the report |
| `--no-color`, `-v`/`--verbose`, `--version` | Plain output (also `NO_COLOR`), show every API call, print the version |

**Exit codes:**

| Code | Meaning |
|---|---|
| `0` | OK |
| `1` | No usable records |
| `2` | Input or command-line problem |
| `3` | UniFi connection or API error |
| `4` | Some records failed or weren't attempted |
| `5` | Missing or unreadable settings |
| `6` | Backup couldn't be saved; nothing changed |
| `130` | Stopped by you |

</details>

## Troubleshooting

Every error is printed with a hint (`→ …`) explaining what to do. Add `-v` to see each API call.

<details>
<summary><b>Common errors</b></summary>

| Message | Fix |
|---|---|
| `TLS certificate check failed` | Self-signed certificate: use `--insecure` or `--ca-file` |
| `doesn't seem to speak HTTPS` | Wrong port, or the server is plain HTTP |
| `connection refused` | Wrong port: 443 for UniFi OS consoles, 8443 for a self-hosted Network Application |
| `couldn't resolve host name` | Typo in the URL; try the console's IP |
| `no answer from … within 20 s` | Firewall, VLAN or VPN in the way; check you can open the console from this machine |
| `HTTP 401` | Key wrong or revoked (the message says where it came from); create a new one and rerun `--setup` |
| `HTTP 403` | The key's account can't change this site; use an admin's key |
| `Integration API wasn't found` | Use just `https://<ip>`; self-hosted: try `--base-path /integration` |
| `doesn't offer DNS policies` | Update the UniFi Network application |
| `expected JSON … got text/html` | The URL reaches a web page (often a login page), not the API |
| `site 'x' not found` | Use one of the sites listed under the error |
| `missing UniFi URL and API key` | Run `--setup`, or set `UNIFI_URL` / `UNIFI_API_KEY` |
| `DNS records set on client devices couldn't be read` | The import still works, but can't spot names used by clients. Compare with UniFi's DNS list first; the reason is in the message |
| `skipped because the name is set on a client device` | Change it in that client's settings in UniFi ([why](#records-set-on-client-devices)) |
| `Couldn't save the backup` | Pick a writable `--backup-dir`, or use `--no-backup` |
| `HTTP 400: …` on one record | UniFi rejected that record (reason shown); the rest continue |
| `stopped after 3 … failures in a row` | The console went away; fix it and rerun, since finished records show as unchanged |

</details>

## FAQ

<details>
<summary><b>Why did an older version count fewer records than UniFi shows?</b></summary>

Before 1.2.0, records set on client devices weren't read, so they were missing from the count and the backup, and their names were treated as new. Update to 1.2.0 or later.
</details>

<details>
<summary><b>Will it change or delete records I didn't ask about?</b></summary>

No. Records not in your input are never touched. The only deletion is when you choose *overwrite* for a CNAME-vs-A clash on a name that *is* in your input. That's shown in the plan before you confirm, and covered by the backup.
</details>

<details>
<summary><b>Can I run it from cron or CI?</b></summary>

Yes. Settings come from environment variables or the config file; add `--non-interactive --yes --on-conflict overwrite` (or `skip`). Exit code `4` means some records failed.

```bash
15 3 * * * /opt/unifi-bulk-import-dns-records/unifi_bulk_import_dns.py -i /srv/dns/hosts.txt \
  --non-interactive --yes --on-conflict overwrite --report-json /var/log/unifi-dns.json
```
</details>

<details>
<summary><b>What if I press Ctrl-C halfway?</b></summary>

It stops cleanly and still prints the report. The report shows what was written, what wasn't attempted, and the one record that was in flight and may or may not have been saved. Rerun to finish.
</details>

<details>
<summary><b>MX, TXT, SRV, wildcard or forward-domain records?</b></summary>

Not yet; they're reported as unsupported. UniFi doesn't support wildcard records. Issues and pull requests are welcome.
</details>

<details>
<summary><b>Does any data leave my network?</b></summary>

No. The script talks only to the console URL you give it.
</details>

## Development

```bash
python3 -m unittest discover -s tests -v
```

The suite is standard library only and runs on every push on Python 3.8–3.13. It covers parsing, settings, backups and end-to-end runs against a mock UniFi API ([`tests/mock_unifi.py`](tests/mock_unifi.py)), including the error paths (bad keys, TLS, timeouts, dropped connections, Ctrl-C).

To try the script without a real console:

```bash
python3 tests/mock_unifi.py 8765 &
UNIFI_URL=http://127.0.0.1:8765 UNIFI_API_KEY=testkey-0123456789abcdef \
  ./unifi_bulk_import_dns.py -i examples/records.csv --no-config
```

See [`CHANGELOG.md`](CHANGELOG.md) for release notes.

## License

[MIT](LICENSE) © ehbush. Not affiliated with or endorsed by Ubiquiti Inc. or Pi-hole LLC. UniFi is a trademark of Ubiquiti Inc.
