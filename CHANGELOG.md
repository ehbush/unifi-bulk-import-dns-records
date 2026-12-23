# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [1.2.0] - 2026-12-23

### Fixed
- **Records set on client devices are no longer missed.** UniFi's DNS list also shows each client's "Local DNS Record", but the official API leaves those out. They were missing from the count and the backup, and importing one of their names was planned as a *new* record, even with a different address.
- "UniFi already has every imported record" is no longer shown when records were skipped.

### Added
- Names set on a client are compared with the import: the same address is *unchanged*, anything else is *skipped* and names the client. Client settings are never changed, whatever `--on-conflict` says.
- Client records are listed in the JSON backup (`client_records`) and counted in the report (`unifi_before_on_clients`).
- If client records can't be read (they come from an older, undocumented UniFi API), the script warns, marks them `NOT CHECKED` and carries on.

## [1.1.0] - 2026-12-09

### Added
- **Automatic backup before every import.** The site's existing DNS records are saved, exactly as the API returned them, to `unifi-dns-backups/` as a complete JSON file and a re-importable CSV before any question is asked or anything is written. The backup is taken on dry runs and failed runs too, and its location is shown at the end of every run (also after Ctrl-C). Re-importing the CSV with `--on-conflict overwrite` undoes an import's changes. New options: `--backup-dir`, `--no-backup`. New exit code `6` when the backup can't be written (nothing is changed in that case).
- `ttl` values in CSV files and `--ttl` accept `auto`.
- Release workflow: pushing a `v*` tag publishes a GitHub release with notes from this changelog and the script attached.

### Changed
- **Default TTL is now "auto"** (sent to UniFi as `0`), matching UniFi's own default for records added by hand. Use `--ttl 300` (or any number of seconds) for a fixed TTL. TTLs of `0` are shown as `auto`.
- **Renamed** the script to `unifi_bulk_import_dns.py` and the user config folder to `~/.config/unifi-bulk-import-dns-records/`, matching the repository name.
- Shorter README: reference material (all options, exit codes, error list, sample output) moved into collapsible sections.

## [1.0.0] - 2026-12-09

Initial version (not tagged as a release).

### Added
- Bulk import of A, AAAA and CNAME records into UniFi Network through the official Integration API (DNS policies).
- Input from a pasted list (default), a CSV or text file (`--input`), standard input, or a Pi-hole v5/v6 Teleporter backup (`--pihole`).
- Format detection: hosts-file lines, name/value pairs with any common separator, explicit record types, BIND-style lines, and CSV with or without a header row (column aliases, any order, BOM-safe). `--template` prints a starter CSV.
- Validation with clear reasons, de-duplication, and detection of contradictory entries within the input.
- Comparison with the records already on UniFi before anything is written: identical records are left alone; differences (value, enabled state, TTL, CNAME vs A clash) prompt to skip, overwrite or add, with "apply to all" answers. `--on-conflict` sets the answer for unattended runs.
- A confirmation step, `--dry-run`, and `--parse-only`.
- Credential lookup from flags, environment variables, a private config file (`--setup` wizard; mode 600 and a permissions warning) or a hidden prompt. The key is never printed or written to reports.
- TLS options for self-signed consoles: `--insecure` or `--ca-file`.
- Detailed end-of-run report (timings, per-record results, totals per record type, TLD and parent domain, API latency statistics) with JSON and CSV export.
- Error messages with hints for connection, DNS, TLS, timeout, authentication, missing endpoints, wrong URLs and per-record API errors; retries with back-off; a clean stop after repeated connection failures or Ctrl-C, still printing the report.
- Test suite (standard library only) with a mock UniFi API, run in CI on Python 3.8–3.13.
